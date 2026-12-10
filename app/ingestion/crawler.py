"""Temukan halaman-halaman lain di satu situs, supaya admin bisa mengambil seluruh isi situs sekaligus.

Hanya MENEMUKAN alamat (tidak menyimpan apa pun). Admin memilih halaman yang mau diambil di panel, lalu
tiap halaman dikonversi lewat converter.url_to_markdown menjadi satu dokumen sendiri (sitasi tetap
menunjuk ke halaman yang tepat).

Sumber alamat:
1. Tautan di halaman awal yang mengarah ke host yang sama (menu, footer, isi).
2. Bila situsnya WordPress: daftar seluruh halaman (dan artikel/berita) dari REST API /wp-json/wp/v2,
   karena sebagian halaman tidak ditautkan di menu.
robots.txt dihormati; alamat teknis (feed, wp-json, wp-admin, file gambar, dll.) dilewati.
"""
from __future__ import annotations

import html
import re
from urllib.parse import urldefrag, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

from .converter import ConversionError, PageParser, assert_public_url

USER_AGENT = "Mozilla/5.0 (compatible; TanyaKampusBot/1.0)"
TIMEOUT = 20.0
MAX_PAGES = 300
WP_MAX_API_PAGES = 3  # x 100 item per jenis

_SKIP_PATH_RE = re.compile(
    r"/(wp-json|wp-admin|wp-content|wp-includes|wp-login\.php|xmlrpc\.php|feed|cdn-cgi|"
    r"my-account|cart|checkout|login|logout|register|category|tag|author|search)(/|$)"
    r"|/page/\d+/?$",
    re.I,
)
_SKIP_EXT_RE = re.compile(
    r"\.(jpe?g|png|gif|svg|webp|ico|bmp|tiff?|css|js|json|xml|txt|zip|rar|7z|gz|mp4|mp3|wav|avi|mov|"
    r"woff2?|ttf|eot|pdf|docx?|xlsx?|pptx?|csv)$",
    re.I,
)


def _key(url: str) -> str:
    """Kunci pembanding: tanpa skema, www, garis miring akhir, dan huruf besar."""
    p = urlparse(url)
    host = (p.hostname or "").lower().removeprefix("www.")
    return host + (p.path.rstrip("/") or "")


def normalize_link(base: str, href: str, host: str) -> str | None:
    """URL absolut untuk tautan ke host yang sama yang layak diambil; None bila dilewati."""
    if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
        return None
    url, _ = urldefrag(urljoin(base, href.strip()))
    p = urlparse(url)
    if p.scheme not in ("http", "https") or (p.hostname or "").lower() != host:
        return None
    if p.query or _SKIP_PATH_RE.search(p.path) or _SKIP_EXT_RE.search(p.path):
        return None
    return f"{p.scheme}://{p.netloc}{p.path or '/'}"


def _robots(client: httpx.Client, origin: str) -> RobotFileParser | None:
    try:
        r = client.get(origin + "/robots.txt")
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    rp = RobotFileParser()
    # baris kosong memutus grup "User-agent" di RobotFileParser, padahal banyak robots.txt (mis. dari
    # plugin WordPress) menyisipkannya di tengah grup; buang supaya aturan Disallow tetap terbaca.
    rp.parse([line for line in r.text.splitlines() if line.strip()])
    return rp


def _wordpress(client: httpx.Client, origin: str, kind: str) -> list[tuple[str, str]]:
    """(link, judul) dari REST API WordPress; kosong bila bukan WordPress / API ditutup."""
    out: list[tuple[str, str]] = []
    for page in range(1, WP_MAX_API_PAGES + 1):
        try:
            r = client.get(f"{origin}/wp-json/wp/v2/{kind}",
                           params={"per_page": 100, "page": page, "_fields": "link,title"})
            if r.status_code != 200:
                break
            items = r.json()
        except (httpx.HTTPError, ValueError):
            break
        if not isinstance(items, list) or not items:
            break
        for it in items:
            try:
                out.append((it["link"], html.unescape(it["title"]["rendered"]).strip()))
            except (KeyError, TypeError):
                continue
        try:
            total = int(r.headers.get("x-wp-totalpages", "1"))
        except ValueError:
            total = 1
        if page >= total:
            break
    return out


def discover(start_url: str, *, client: httpx.Client | None = None) -> list[dict]:
    """Daftar halaman situs: [{url, title, kind: 'page'|'post'}], halaman awal paling depan."""
    assert_public_url(start_url)
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    try:
        try:
            r = client.get(start_url)
        except httpx.HTTPError as exc:
            raise ConversionError("Halaman awal tidak bisa diunduh (diblokir, timeout, atau URL salah).") from exc
        if r.status_code >= 400:
            raise ConversionError(f"Halaman awal mengembalikan status {r.status_code}.")
        final = str(r.url)
        p = urlparse(final)
        host = (p.hostname or "").lower()
        origin = f"{p.scheme}://{p.netloc}"
        robots = _robots(client, origin)

        found: dict[str, dict] = {}

        def add(url: str | None, title: str, kind: str) -> None:
            if not url or len(found) >= MAX_PAGES:
                return
            if robots is not None and not robots.can_fetch(USER_AGENT, url):
                return
            k = _key(url)
            if k in found:
                cur = found[k]
                if not cur["title"] and title:
                    cur["title"] = title
                if kind == "page":
                    cur["kind"] = "page"
                return
            found[k] = {"url": url, "title": title, "kind": kind}

        parser = PageParser()
        parser.feed(r.text)
        add(normalize_link(final, final, host), " ".join(parser.title.split()), "page")
        for href, text in parser.links:
            add(normalize_link(final, href, host), text if len(text) <= 120 else "", "page")
        # judul dari WordPress lebih rapi daripada teks tautan menu
        for kind, api in (("page", "pages"), ("post", "posts")):
            for link, title in _wordpress(client, origin, api):
                url = normalize_link(origin, link, host)
                if url and _key(url) in found:
                    cur = found[_key(url)]
                    cur["title"] = title or cur["title"]
                    cur["url"] = url  # alamat kanonik dari WordPress
                    if kind == "page" or cur.get("source") != "wp":
                        cur["kind"] = kind
                    cur["source"] = "wp"
                else:
                    add(url, title, kind)
                    if url and _key(url) in found:
                        found[_key(url)]["source"] = "wp"
        for page in found.values():
            page.pop("source", None)
        return list(found.values())
    finally:
        if own:
            client.close()


def same_page(a: str | None, b: str | None) -> bool:
    return bool(a and b) and _key(a) == _key(b)
