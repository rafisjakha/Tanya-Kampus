"""Konversi berbagai sumber ke markdown (format tengah untuk seluruh pipeline).

- File PDF/DOCX/PPTX/XLSX/HTML/CSV : markitdown (Microsoft, open source)
- File MD/TXT                      : dibaca apa adanya
- URL                              : trafilatura (ekstrak konten utama halaman ke markdown)

- PDF hasil scan dan gambar (PNG/JPG/TIFF/BMP): OCR Tesseract (lihat ocr.py)

PDF campuran (sebagian halaman teks, sebagian scan): halaman tanpa teks di-OCR dan ditambahkan di akhir
sebagai bagian "Halaman N (hasil OCR)". Bila OCR tidak tersedia, hasil teks tetap dipakai dan catatan
peringatan dibuat supaya admin tahu ada halaman yang tidak terbaca.
"""
from __future__ import annotations

import html
import ipaddress
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from ..config import get_settings
from . import ocr, schedule

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}
SUPPORTED_EXTENSIONS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".html", ".htm", ".csv", ".md", ".markdown", ".txt",
} | IMAGE_EXTENSIONS
MIN_TEXT_CHARS = 20
SCANNED_RATIO = 0.5  # bila >= separuh halaman PDF tanpa teks, seluruh PDF di-OCR


@dataclass
class ConversionResult:
    markdown: str
    note: str | None = None


class ConversionError(ValueError):
    """Pesan dalam Bahasa Indonesia, aman ditampilkan ke admin."""


_markitdown = None


def _get_markitdown():
    global _markitdown
    if _markitdown is None:
        try:
            from markitdown import MarkItDown
        except ImportError as exc:  # pragma: no cover
            raise ConversionError("markitdown belum terpasang. Jalankan: pip install -r requirements.txt") from exc
        _markitdown = MarkItDown()
    return _markitdown


def normalize_markdown(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = text.replace(" ", " ")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _markitdown_text(path: Path) -> str:
    try:
        return normalize_markdown(_get_markitdown().convert(str(path)).text_content or "")
    except ConversionError:
        raise
    except Exception as exc:  # noqa: BLE001 - parser pihak ketiga melempar beragam error
        raise ConversionError(f"Gagal membaca file: {exc}") from exc


def _enough(text: str) -> bool:
    return len(text.strip()) >= MIN_TEXT_CHARS


def _convert_schedule(path: Path) -> ConversionResult | None:
    """PDF jadwal berbentuk grid dibaca per sel (lihat schedule.py); None bila bukan jadwal grid."""
    try:
        res = schedule.convert_schedule_pdf(path)
    except Exception:  # noqa: BLE001 - parser eksperimental: jangan gagalkan konversi biasa
        return None
    if not res or not _enough(res[0]):
        return None
    return ConversionResult(normalize_markdown(res[0]), res[1] or "Jadwal dibaca per sel (hari, jam, ruangan, dosen).")


def _convert_pdf(path: Path) -> ConversionResult:
    settings = get_settings()
    grid = _convert_schedule(path)
    if grid:
        return grid
    try:
        text = _markitdown_text(path)
    except ConversionError:
        text = ""  # PDF rusak atau tanpa teks: biarkan OCR mencoba
    stats = ocr.pdf_page_stats(path) if settings.ocr_enabled else None
    total, sparse = stats if stats else (0, [])
    mostly_scanned = (not _enough(text)) or (total > 0 and len(sparse) / total >= SCANNED_RATIO)

    if mostly_scanned:
        try:
            res = ocr.ocr_pdf(path, settings)
        except ocr.OCRError as exc:
            if _enough(text):  # teks ada walau sedikit: pakai itu, tapi beri peringatan
                return ConversionResult(
                    text, f"Banyak halaman tampak hasil scan tetapi OCR tidak tersedia: {exc} Isi mungkin tidak lengkap."
                )
            raise ConversionError(
                f"PDF ini tampak hasil scan (tidak ada teks) dan OCR tidak tersedia. {exc}"
            ) from exc
        md = normalize_markdown(ocr.pages_to_markdown(res.pages))
        if not _enough(md):
            raise ConversionError("OCR tidak menemukan teks yang terbaca di dokumen ini.")
        return ConversionResult(md, res.note)

    if sparse:  # campuran: OCR halaman tanpa teks dan tambahkan di akhir
        try:
            res = ocr.ocr_pdf(path, settings, pages=sparse)
        except ocr.OCRError as exc:
            nums = ", ".join(map(str, sparse[:15])) + (" dan lainnya" if len(sparse) > 15 else "")
            return ConversionResult(
                text, f"Halaman {nums} tidak punya teks (kemungkinan gambar/scan) dan tidak terbaca: {exc}"
            )
        extra = ocr.pages_to_markdown(res.pages, suffix=" (hasil OCR)")
        if extra:
            text = normalize_markdown(text + "\n\n" + extra)
            return ConversionResult(text, res.note + " Bagian OCR ditambahkan di akhir dokumen.")
    return ConversionResult(text)


def _convert_image(path: Path) -> ConversionResult:
    settings = get_settings()
    try:
        res = ocr.ocr_image_file(path, settings)
    except ocr.OCRError as exc:
        raise ConversionError(f"File gambar membutuhkan OCR. {exc}") from exc
    md = normalize_markdown(res.pages.get(1, ""))
    if not _enough(md):
        raise ConversionError("OCR tidak menemukan teks yang terbaca di gambar ini.")
    return ConversionResult(md, res.note)


def convert_file(path: Path) -> ConversionResult:
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ConversionError(
            f"Format {ext or '(tanpa ekstensi)'} belum didukung. Didukung: "
            + ", ".join(sorted(SUPPORTED_EXTENSIONS))
        )
    try:
        if ext == ".pdf":
            return _convert_pdf(path)
        if ext in IMAGE_EXTENSIONS:
            return _convert_image(path)
        if ext in {".md", ".markdown", ".txt"}:
            text = normalize_markdown(_read_text(path))
        else:
            text = _markitdown_text(path)
    except ConversionError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ConversionError(f"Gagal membaca file: {exc}") from exc
    if not _enough(text):
        raise ConversionError("Tidak ada teks yang terbaca di file ini.")
    return ConversionResult(text)


def file_to_markdown(path: Path) -> str:
    """Versi sederhana: hanya markdown, catatan konversi dibuang."""
    return convert_file(path).markdown


# --- URL ----------------------------------------------------------------------------------------

def assert_public_url(url: str) -> None:
    """Tolak URL ke jaringan internal (SSRF dasar). Hanya http/https."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ConversionError("URL harus diawali http:// atau https://")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise ConversionError(f"Domain tidak ditemukan: {parsed.hostname}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ConversionError("URL ke alamat internal/lokal tidak diizinkan.")


_CFEMAIL_RE = re.compile(
    r'<(a|span)\b[^>]*?data-cfemail="([0-9a-fA-F]+)"[^>]*>.*?</\1>', re.S | re.I)
_CF_HREF_RE = re.compile(r'href="[^"]*/cdn-cgi/l/email-protection#([0-9a-fA-F]+)"', re.I)


def _cf_decode(hexstr: str) -> str:
    try:
        key = int(hexstr[:2], 16)
        return "".join(chr(int(hexstr[i:i + 2], 16) ^ key) for i in range(2, len(hexstr), 2))
    except ValueError:
        return ""


def decode_cloudflare_emails(page: str) -> str:
    """Cloudflare menyembunyikan email sebagai "[email protected]"; kembalikan alamat aslinya."""
    page = _CFEMAIL_RE.sub(lambda m: html.escape(_cf_decode(m.group(2))), page)
    return _CF_HREF_RE.sub(lambda m: f'href="mailto:{html.escape(_cf_decode(m.group(1)))}"', page)


class PageParser(HTMLParser):
    """Kumpulkan tautan (href, teks), gambar (atribut), dan judul dari HTML."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.images: list[dict] = []
        self.title = ""
        self._href: str | None = None
        self._text: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []
        elif tag == "img":
            self.images.append({k: v or "" for k, v in attrs})
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.links.append((self._href, " ".join("".join(self._text).split())))
            self._href = None
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)
        if self._in_title:
            self.title += data


# Bila hampir semua teks hasil ekstraksi adalah teks tautan (menu/footer), halaman itu tidak punya isi
# teks sendiri: biasanya isinya gambar (bagan, tabel hasil screenshot) atau memang kosong.
NAV_ONLY_RATIO = 0.6
MAX_PAGE_IMAGES = 6
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MIN_IMAGE_WIDTH = 250
OCR_TARGET_SIDE = 1600  # gambar web kecil diperbesar dulu supaya Tesseract lebih akurat
_SKIP_IMG_RE = re.compile(r"logo|icon|avatar|favicon|sprite|emoji|badge|flag", re.I)


def nav_ratio(text: str, parser: PageParser) -> float:
    anchors = {" ".join(t.split()).lower() for _, t in parser.links if t.strip()}
    lines = [line.strip(" #*-|") for line in text.splitlines() if line.strip(" #*-|")]
    total = sum(len(line) for line in lines)
    if not total:
        return 1.0
    return sum(len(line) for line in lines if " ".join(line.split()).lower() in anchors) / total


def content_images(parser: PageParser, base_url: str) -> list[tuple[str, str]]:
    """(url, label) gambar isi halaman; logo/ikon/gambar kecil dilewati."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for a in parser.images:
        src = a.get("data-src") or a.get("src") or ""
        if not src or src.startswith("data:"):
            continue
        url = urljoin(base_url, src)
        if urlparse(url).scheme not in ("http", "https"):
            continue
        if _SKIP_IMG_RE.search(" ".join((url, a.get("alt", ""), a.get("class", ""), a.get("title", "")))):
            continue
        width = a.get("width", "")
        if width.isdigit() and int(width) < MIN_IMAGE_WIDTH:
            continue
        key = urlparse(url).path
        if key in seen:
            continue
        seen.add(key)
        label = " ".join((a.get("title") or a.get("alt") or "").split())
        out.append((url, label))
    return out[:MAX_PAGE_IMAGES]


def _ocr_web_images(images: list[tuple[str, str]]) -> tuple[str, str]:
    """OCR gambar-gambar isi halaman. Kembalikan (markdown, catatan); markdown kosong bila tak terbaca."""
    import io

    import httpx

    lang, status = ocr.require_ready(get_settings())  # OCRError bila OCR belum siap
    from PIL import Image

    sections: list[str] = []
    confs: list[float] = []
    with httpx.Client(timeout=30.0, follow_redirects=True,
                      headers={"User-Agent": "Mozilla/5.0 (compatible; TanyaKampusBot/1.0)"}) as client:
        for i, (url, label) in enumerate(images, 1):
            try:
                assert_public_url(url)
                r = client.get(url)
            except (ConversionError, httpx.HTTPError):
                continue
            if r.status_code != 200 or len(r.content) > MAX_IMAGE_BYTES:
                continue
            try:
                with Image.open(io.BytesIO(r.content)) as im:
                    img = im.convert("RGB")
            except Exception:  # noqa: BLE001
                continue
            side = max(img.size)
            if side < OCR_TARGET_SIDE:
                scale = OCR_TARGET_SIDE / side
                img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
            text, conf = ocr.ocr_image(img, lang)
            if len(text.strip()) < MIN_TEXT_CHARS:
                continue
            sections.append(f"## {label or f'Gambar {i}'} (hasil OCR)\n\n{text.strip()}")
            if conf is not None:
                confs.append(conf)
    if not sections:
        return "", ""
    mean = sum(confs) / len(confs) if confs else None
    note = (f"Isi halaman ini berupa gambar; teksnya dibaca dengan OCR ({lang}) dari {len(sections)} gambar. "
            "Gambar web biasanya beresolusi rendah, jadi periksa dan rapikan hasilnya sebelum di-index."
            + ocr._quality_note(mean))
    if "belum terpasang" in status:
        note += f" Catatan: {status}."
    return "\n\n".join(sections), note


def url_to_markdown(url: str) -> tuple[str, str | None, str | None]:
    """Kembalikan (markdown, judul_halaman, catatan_konversi)."""
    assert_public_url(url)
    try:
        import trafilatura
    except ImportError as exc:  # pragma: no cover
        raise ConversionError("trafilatura belum terpasang. Jalankan: pip install -r requirements.txt") from exc

    downloaded = trafilatura.fetch_url(url)
    if not downloaded:
        raise ConversionError("Halaman tidak bisa diunduh (diblokir, timeout, atau URL salah).")
    downloaded = decode_cloudflare_emails(downloaded)
    text = trafilatura.extract(
        downloaded,
        output_format="markdown",
        include_tables=True,
        include_links=False,
        include_comments=False,
        favor_recall=True,
    ) or ""
    parser = PageParser()
    parser.feed(downloaded)
    note = None
    if len(text.strip()) < MIN_TEXT_CHARS or nav_ratio(text, parser) >= NAV_ONLY_RATIO:
        images = content_images(parser, url)
        if not images:
            raise ConversionError(
                "Halaman ini tidak punya teks isi (yang terbaca hanya menu situs). Bisa jadi halamannya "
                "kosong atau dirender JavaScript; salin isinya lewat menu 'Tulis manual' bila penting."
            )
        try:
            text, note = _ocr_web_images(images)
        except ocr.OCRError as exc:
            raise ConversionError(
                f"Isi halaman ini berupa gambar, tetapi OCR belum aktif ({exc}). "
                "Salin isinya lewat menu 'Tulis manual'."
            ) from exc
        if not text:
            raise ConversionError(
                "Isi halaman ini hanya gambar tanpa teks yang bisa dibaca (mis. foto). "
                "Salin isinya lewat menu 'Tulis manual' bila penting."
            )
    title = None
    try:
        meta = trafilatura.extract_metadata(downloaded)
        title = meta.title if meta and meta.title else None
    except Exception:  # noqa: BLE001
        pass
    if not title and parser.title.strip():
        title = " ".join(parser.title.split())
    return normalize_markdown(text), title, note
