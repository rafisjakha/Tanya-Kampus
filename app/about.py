"""Data tentang Tanya Kampus: tim pengembang, dosen pengampu, dan mitra.

Satu sumber untuk pesan /about bot dan untuk jawaban "siapa yang membuat kamu?" / "kamu siapa?" (dijawab tanpa LLM,
supaya nama tidak pernah salah sebut). Ubah di sini bila susunan tim berubah.
"""
from __future__ import annotations

import re

TEAM_NAME = "Kelompok TK, Mata Kuliah Proyek TI"
DEVELOPERS: tuple[tuple[str, str | None], ...] = (  # (nama, peran)
    ("Muhammad Raihan Fadani", "Project Manager"),
    ("Muhammad Raia Pratama Putra Wibowo", None),
    ("Agil Naufal Al Habib Gurning", None),
    ("Rafi Athallah Sjakha", None),
    ("David Chandra", None),
)
LECTURER = "Syifa Nurgaida Yutia, S.Tr., M.T."
PARTNER = "Program Studi S1 Teknologi Informasi, Universitas Telkom Jakarta"
PARTNER_HEAD = "Hertanto Suryoprayogo, S.Kom., M.Kom."


def developer_lines() -> str:
    return "\n".join(f"- {name}" + (f" ({role})" if role else "") for name, role in DEVELOPERS)



# --- pertanyaan "siapa yang membuat kamu?" dijawab tanpa LLM ------------------------------------

_WHO_RE = re.compile(r"\b(siapa|siapakah|sapa|who)\b")
_MAKER_RE = re.compile(
    r"\b(pengembang\w*|developer\w*|dev|devs|pembuat\w*|pencipta\w*|penemu\w*|inventor\w*|creator\w*|kreator\w*|"
    r"perancang\w*|tim\s*(?:nya|mu|pengembang)|yang\s+(?:bikin|buat|membuat|bikinin|ngembangin|mengembangkan|"
    r"nyiptain|menciptakan|merancang|develop)|made|built|created)\b")
_MADE_BY_RE = re.compile(r"\b(dibuat|dibikin|dikembangkan|diciptakan|dirancang|buatan|bikinan)\b.*\b(siapa|oleh)\b")
_BOT_REF_RE = re.compile(r"(\bkamu\b|\bkau\b|\w+mu\b|\w+nya\b|\bbot\b|\bchatbot\b|tanya kampus|\bini\b|\baplikasi\b|\byou\b)")
# yang ditanyakan pembuat hal lain (dokumen, template, jadwal), bukan pembuat bot
_OTHER_TOPIC_RE = re.compile(
    r"\b(template|dokumen|surat|laporan|proposal|jadwal|matkul|soal|ujian|kp|ta|skripsi|tugas|aturan|pedoman|"
    r"kebijakan|kalender|sk|website|web|aplikasi\s+\w+)\b")


def is_about_question(question: str) -> bool:
    t = " ".join(question.casefold().split())
    if _OTHER_TOPIC_RE.search(t):
        return False
    if _MADE_BY_RE.search(t) and _BOT_REF_RE.search(t):
        return True
    return bool(_WHO_RE.search(t) and _MAKER_RE.search(t) and (_BOT_REF_RE.search(t) or len(t.split()) <= 3))


def about_answer() -> str:
    return (
        f"Aku dibikin sama {TEAM_NAME.replace(', ', ' dari ')}:\n{developer_lines()}\n\n"
        f"Dosen pengampu: {LECTURER}\n"
        f"Mitra: {PARTNER} (Kaprodi: {PARTNER_HEAD})\n\n"
        "Cerita lengkapnya ada di /about."
    )


# --- "kamu siapa?" / "nama kamu siapa?" -----------------------------------------------------------

_IDENTITY_RE = re.compile(
    r"^(?:(?:halo|hallo|hai|hi|hey|hei|pagi|siang|sore|malam)\b[\s,!.]*)?(?:min\b[\s,]*)?"
    r"(?:nama\s*(?:kamu|mu|lu|lo|nya)(?:\s+(?:itu|tuh))?(?:\s+siapa)?|namamu(?:\s+siapa)?|siapa\s+nama\s*(?:kamu|mu)|"
    r"kamu\s+(?:itu\s+)?siapa|siapa\s+(?:kamu|kau|sih\s+kamu)|kamu\s+(?:itu\s+)?apa|who\s+are\s+you|your\s+name|"
    r"(?:apa\s+itu\s+)?tanya\s*kampus(?:\s+(?:itu|tuh))?(?:\s+(?:apa|apaan|siapa))?)"
    r"(?:\s+(?:sih|ya|dong|kak|min))*[\s?!.]*$")


def is_identity_question(question: str) -> bool:
    return bool(_IDENTITY_RE.match(" ".join(question.casefold().split())))


def identity_answer() -> str:
    return (
        "Aku Tanya Kampus, asisten info Prodi S1 Teknologi Informasi Telkom University Jakarta. Kamu bisa tanya "
        "soal magang, KP, MBKM, Innovillage, TAK, template dokumen, tugas akhir, sampai jadwal kuliah, ruang kosong, "
        "atau kode dosen. Mau tanya apa?"
    )
