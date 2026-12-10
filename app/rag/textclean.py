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
_FAKE_CITE_RE = re.compile(r"[ \t]*\[(?:direktori kontak|direktori|kontak)\]", re.I)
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
