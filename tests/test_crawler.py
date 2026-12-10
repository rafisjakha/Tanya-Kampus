"""Ambil seluruh situs: penemuan halaman, email Cloudflare, dan halaman yang isinya hanya menu/gambar."""
import json

import httpx
import pytest

from app.ingestion import converter, crawler
from app.ingestion.converter import ConversionError, PageParser

SITE = "https://prodi.example.ac.id"

MENU = """
<header><a href="/">Beranda</a> <a href="/kurikulum/">Kurikulum</a> <a href="/dosen">Profil Dosen</a>
<a href="/organisasi/">Organisasi</a> <a href="/rahasia-login">Masuk</a></header>
"""
HOME = f"""<html><head><title>Prodi TI</title></head><body>{MENU}
<a href="/kurikulum/#smt1">Semester 1</a>
<a href="{SITE}/feed/">RSS</a> <a href="/wp-json/">API</a> <a href="/category/news/">Berita</a>
<a href="/brosur.pdf">Brosur</a> <a href="/cari?q=x">Cari</a> <a href="mailto:a@b.c">Surel</a>
<a href="https://lain.example.com/x">Situs lain</a>
<img src="/logo.png" alt="Logo prodi">
<p>Selamat datang di prodi.</p></body></html>"""
ROBOTS = "User-agent: *\n\n# plugin keamanan\nDisallow: /rahasia-login\n\nDisallow:\n"


def _client(routes: dict[str, httpx.Response]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.path + (("?" + request.url.query.decode()) if request.url.query else "")
        for pattern, resp in routes.items():
            if key == pattern or (pattern.endswith("*") and key.startswith(pattern[:-1])):
                return resp
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler), base_url=SITE)


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    monkeypatch.setattr(crawler, "assert_public_url", lambda url: None)
    monkeypatch.setattr(converter, "assert_public_url", lambda url: None)


def test_normalize_link_hanya_halaman_di_host_yang_sama():
    host = "prodi.example.ac.id"
    assert crawler.normalize_link(SITE + "/", "/kurikulum/#a", host) == SITE + "/kurikulum/"
    for href in ("/feed/", "/wp-json/wp/v2", "/category/news/", "/x.pdf", "/foto.jpg", "/cari?q=1",
                 "mailto:a@b.c", "https://lain.example.com/", "javascript:void(0)", "#atas"):
        assert crawler.normalize_link(SITE + "/", href, host) is None, href


def test_discover_tautan_robots_dan_wordpress():
    pages_api = [{"link": f"{SITE}/kurikulum/", "title": {"rendered": "Kurikulum &#038; MBKM"}},
                 {"link": f"{SITE}/struktur/", "title": {"rendered": "Struktur Kurikulum"}}]
    posts_api = [{"link": f"{SITE}/berita-wisuda/", "title": {"rendered": "Wisuda 2026"}}]
    client = _client({
        "/": httpx.Response(200, text=HOME),
        "/robots.txt": httpx.Response(200, text=ROBOTS),
        "/wp-json/wp/v2/pages*": httpx.Response(200, text=json.dumps(pages_api), headers={"x-wp-totalpages": "1"}),
        "/wp-json/wp/v2/posts*": httpx.Response(200, text=json.dumps(posts_api), headers={"x-wp-totalpages": "1"}),
    })
    found = crawler.discover(SITE + "/", client=client)
    by_url = {p["url"]: p for p in found}
    assert found[0]["url"] == SITE + "/" and found[0]["title"] == "Prodi TI"
    # /dosen dan /dosen/ dianggap sama; tautan menu, halaman WP yang tak ada di menu, dan berita ikut
    assert set(by_url) == {SITE + "/", SITE + "/kurikulum/", SITE + "/dosen", SITE + "/organisasi/",
                           SITE + "/struktur/", SITE + "/berita-wisuda/"}
    assert by_url[SITE + "/kurikulum/"]["title"] == "Kurikulum & MBKM"  # judul WP, entitas di-decode
    assert by_url[SITE + "/berita-wisuda/"]["kind"] == "post"
    assert by_url[SITE + "/struktur/"]["kind"] == "page"
    # robots.txt dengan baris kosong di tengah grup tetap dihormati
    assert not any("rahasia" in u for u in by_url)


def test_discover_bukan_wordpress_dan_halaman_awal_gagal():
    client = _client({"/": httpx.Response(200, text=HOME)})
    found = crawler.discover(SITE + "/", client=client)
    assert {p["kind"] for p in found} == {"page"} and any("rahasia" in p["url"] for p in found)

    with pytest.raises(ConversionError):
        crawler.discover(SITE + "/", client=_client({}))


def test_same_page():
    assert crawler.same_page("https://www.a.id/x/", "http://a.id/x")
    assert not crawler.same_page("https://a.id/x", "https://a.id/y")
    assert not crawler.same_page(None, "https://a.id/y")


def test_email_cloudflare_dikembalikan():
    def enc(email, key=0x42):
        return f"{key:02x}" + "".join(f"{ord(c) ^ key:02x}" for c in email)

    page = (f'<p>Email: <span class="__cf_email__" data-cfemail="{enc("dosen@telkom.ac.id")}">[email&#160;protected]</span></p>'
            f'<a href="/cdn-cgi/l/email-protection#{enc("prodi@telkom.ac.id")}">kirim</a>')
    out = converter.decode_cloudflare_emails(page)
    assert "dosen@telkom.ac.id" in out and "protected" not in out
    assert 'href="mailto:prodi@telkom.ac.id"' in out


def test_halaman_isi_hanya_menu_terdeteksi():
    parser = PageParser()
    parser.feed(MENU)
    assert converter.nav_ratio("Beranda\nKurikulum\n- Profil Dosen\nOrganisasi", parser) > 0.9
    assert converter.nav_ratio("Kurikulum\nSyarat lulus adalah 144 SKS dan IPK minimal 2,00.", parser) < 0.3


def test_gambar_isi_tanpa_logo_dan_gambar_kecil():
    parser = PageParser()
    parser.feed('<img src="/logo.png"><img src="data:image/png;base64,xx" data-src="/up/bagan.jpg" title="Struktur Prodi">'
                '<img src="/kecil.jpg" width="120"><img src="/up/bagan.jpg"><img src="/ikon/icon-wa.png">')
    assert converter.content_images(parser, SITE + "/organisasi/") == [(SITE + "/up/bagan.jpg", "Struktur Prodi")]


def _fake_trafilatura(monkeypatch, page: str, extracted: str):
    import trafilatura
    monkeypatch.setattr(trafilatura, "fetch_url", lambda url: page)
    monkeypatch.setattr(trafilatura, "extract", lambda *a, **k: extracted)
    monkeypatch.setattr(trafilatura, "extract_metadata", lambda *a, **k: None)


def test_url_hanya_menu_tanpa_gambar_ditolak(monkeypatch):
    _fake_trafilatura(monkeypatch, f"<html><title>PLO</title>{MENU}</html>", "Beranda\nKurikulum\nProfil Dosen\nOrganisasi")
    with pytest.raises(ConversionError, match="hanya menu"):
        converter.url_to_markdown(SITE + "/plo/")


def test_url_isi_gambar_dibaca_ocr(monkeypatch):
    page = f'<html><title>Organisasi</title>{MENU}<img src="/up/bagan.jpg" alt="Struktur Prodi"></html>'
    _fake_trafilatura(monkeypatch, page, "Beranda\nKurikulum\nProfil Dosen\nOrganisasi")
    seen = {}

    def fake_ocr(images):
        seen["images"] = images
        return "## Struktur Prodi (hasil OCR)\n\nKETUA PRODI\nKEPALA LABORATORIUM", "Isi halaman ini berupa gambar; cek."
    monkeypatch.setattr(converter, "_ocr_web_images", fake_ocr)
    md, title, note = converter.url_to_markdown(SITE + "/organisasi/")
    assert seen["images"] == [(SITE + "/up/bagan.jpg", "Struktur Prodi")]
    assert "KETUA PRODI" in md and title == "Organisasi" and "gambar" in note


def test_url_isi_gambar_tanpa_teks_ditolak(monkeypatch):
    page = f'<html>{MENU}<img src="/up/foto.jpg"></html>'
    _fake_trafilatura(monkeypatch, page, "Beranda\nKurikulum")
    monkeypatch.setattr(converter, "_ocr_web_images", lambda images: ("", ""))
    with pytest.raises(ConversionError, match="hanya gambar"):
        converter.url_to_markdown(SITE + "/galeri/")


def test_url_teks_biasa_tanpa_catatan(monkeypatch):
    _fake_trafilatura(monkeypatch, f"<html>{MENU}<p>isi</p></html>",
                      "## Program Transfer\n\nMahasiswa transfer masuk dengan mentransfer mata kuliah dari PT lain.")
    md, _, note = converter.url_to_markdown(SITE + "/transfer/")
    assert md.startswith("## Program Transfer") and note is None
