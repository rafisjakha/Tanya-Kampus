"""Pembersihan teks jawaban LLM sebelum ditampilkan.

Model sering menulis Markdown (tebal, judul, bullet bintang) walau prompt melarangnya, padahal Telegram dan
kotak jawaban panel admin menampilkan teks biasa. Beberapa model juga memakai tanda hubung khusus (U+2011) yang
membuat kode kelas atau jam tidak cocok saat disalin atau dicari.
"""
from __future__ import annotations

import re

_HYPHENS = dict.fromkeys(map(ord, "‐‑‒⁃﹣－"), "-")
# spasi khusus (mis. U+202F yang dipakai sebagian model) membuat teks tampak renggang di Telegram
_SPACES = dict.fromkeys(map(ord, "\u00a0\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"), " ")
# sitasi yang dikarang model: "[Direktori Kontak]", dan nomor butir pasal yang menempel ("[3]c.i", "[2]b.")
# (sitasi asli selalu berupa angka; tautan Markdown "[teks](url)" tidak disentuh)
_FAKE_CITE_RE = re.compile(r"[ \t]*\[\s*[A-Za-z][A-Za-z .&/-]{0,40}\s*\](?!\()")
_CITE_SUFFIX_RE = re.compile(r"(\[\d+\])[a-z](?:\.[ivx]+)*(\.?)(?=[\s.,;:!?)]|$)")
_COMMAND_RE = re.compile(r"(?<![\w/])/\s+(about|start|help|menu|tanya)\b")
_BOLD_RE = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", re.S)
_EMPHASIS_RE = re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])")  # *miring* / *tebal*
_CODE_RE = re.compile(r"`([^`\n]+)`")
_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.M)
_STAR_BULLET_RE = re.compile(r"^([ \t]*)[*+][ \t]+", re.M)
_TRAILING_RE = re.compile(r"[ \t]+$", re.M)
_FULLWIDTH_CITE_RE = re.compile(r"[【［](\d+)[】］]")  # sitasi gaya Cina/Jepang: 【1】 -> [1]


def clean_answer(text: str) -> str:
    text = text.translate(_HYPHENS).translate(_SPACES)
    text = _COMMAND_RE.sub(r"/\1", text)
    text = _FAKE_CITE_RE.sub("", text)
    text = _CITE_SUFFIX_RE.sub(r"\1\2", text)
    text = _FULLWIDTH_CITE_RE.sub(r"[\1]", text)
    text = _BOLD_RE.sub(r"\2", text)
    text = _EMPHASIS_RE.sub(r"\1", text)
    text = _CODE_RE.sub(r"\1", text)
    text = _HEADING_RE.sub("", text)
    text = _STAR_BULLET_RE.sub(r"\1- ", text)
    text = _TRAILING_RE.sub("", text)
    return text.strip()


def clip_middle(text: str, limit: int) -> str:
    """Potong teks panjang di tengah: awal dan akhirnya tetap ada. Kalimat terakhir jawaban sering berisi tawaran
    ("Mau aku jelaskan batas waktunya?") yang perlu dibaca untuk memahami balasan "boleh"."""
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head - 3
    return text[:head].rstrip() + " … " + text[-tail:].lstrip()


# Balasan setuju atas tawaran bot ("boleh dong tolong", "iya mau", "gas").
_AFFIRM_WORDS = frozenset("""
    iya iyaa iyaaa ya yaa yap yup yes boleh bole mau oke okee okay ok sip gas gass lanjut lanjutkan silakan silahkan
    please pls tolong dong deh banget kak min aku aja jelasin jelaskan terangin mantap betul bener yuk ayo lah
""".split())


def is_affirmation(text: str) -> bool:
    words = re.sub(r"[^\w\s]", " ", text.casefold()).split()
    return bool(words) and all(w in _AFFIRM_WORDS for w in words)
