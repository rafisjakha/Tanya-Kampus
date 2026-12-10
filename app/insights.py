"""Ringkasan pertanyaan untuk panel admin: topik yang paling sering ditanya, dan knowledge yang perlu ditambah.

Topik ditentukan dari kata kunci (tanpa LLM, jadi gratis dan konsisten). Urutan TOPICS penting: topik yang lebih
spesifik dicek lebih dulu, mis. "dosen pembimbing TA" masuk Tugas Akhir, bukan Dosen. Tambah kata kunci di sini bila
banyak pertanyaan jatuh ke "Lainnya".

Knowledge yang perlu ditambah = pertanyaan berstatus "tidak ditemukan" dan jawaban yang dinilai "Kurang tepat",
dikelompokkan per topik. Obrolan ringan dan pertanyaan tentang bot tidak dihitung sebagai kekurangan knowledge.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime

from .about import is_about_question, is_identity_question

TOPICS: tuple[tuple[str, str], ...] = (
    ("Tugas Akhir", r"tugas akhir|\bta\b|skripsi|sidang|proposal|pembimbing|luaran|publikasi|asesmen"),
    ("Kerja Praktik", r"\bkp\b|kerja pra[kc]?t[ie][kc]|sikape"),
    ("Magang", r"magang|internship"),
    ("MBKM", r"mbkm|\bwrap\b|kampus merdeka|pertukaran|studi independen"),
    ("TAK", r"\btak\b|transkrip aktivitas|poin keaktifan|\bikk\b|skkm"),
    ("Innovillage", r"innov?il+age"),
    ("Template & dokumen", r"template|format|surat|formulir|form\b|unduh|download"),
    ("Akademik", r"\bkrs\b|cuti|\bipk\b|\bips\b|\bsks\b|yudisium|wisuda|toefl|eprt|kalender|\buts\b|\buas\b|libur|"
                 r"registrasi|herregistrasi|semester|kelulusan|lulus|nilai|transkrip|dosen wali|perwalian"),
    ("Pembayaran & layanan", r"bayar|pembayaran|\bukt\b|\bbpp\b|tagihan|keuangan|akun|igracias|email kampus|wifi|"
                             r"\blms\b|password|login|sso"),
    ("Kontak", r"kontak|hubungi|nomor|\bwa\b|whatsapp|hotline|admin prodi"),
    ("Jadwal & ruang", r"jadwal|kelas|matkul|makul|mata kuliah|kuliah|ruang|ruangan|praktikum|kosong"),
    ("Dosen", r"dosen|\bpak\b|\bbu\b|\bibu\b|kode dosen|ngajar|mengajar"),
)
CHAT_TOPIC = "Obrolan"
BOT_TOPIC = "Tentang bot"
OTHER_TOPIC = "Lainnya"
NOT_GAPS = {CHAT_TOPIC, BOT_TOPIC}  # bukan kekurangan knowledge
FOLLOW_UP_MAX_WORDS = 6  # pesan pendek tanpa topik ("cara lapornya gimana?", "besok") ikut topik pesan sebelumnya
CONVERSATION_GAP_SECONDS = 600  # sama dengan lama bot mengingat riwayat chat

_COMPILED = tuple((name, re.compile(pattern)) for name, pattern in TOPICS)
_CHAT_RE = re.compile(
    r"^(?:h+[ae]+l+o+\w*|ha+i+|hi+|he+[yi]+|pagi|siang|sore|malam|selamat \w+|makasih|terima ?kasih|thanks?|thx|"
    r"ok(?:e|ay)?|"
    r"sip|mantap|keren|wah|wkwk\w*|haha\w*|assalamu\w*|p|tes|test)\b")
_FILLER_RE = re.compile(r"\b(dong|ya|yah|sih|kak|kakak|min|mimin|aja|nih|kah|deh|lah|nya|tuh|kok|gan|bang)\b")
_NORM_RE = re.compile(r"[^\w\s]")


def topic_of(question: str) -> str:
    t = " ".join(question.casefold().split())
    if is_about_question(t) or is_identity_question(t):
        return BOT_TOPIC
    for name, pattern in _COMPILED:
        if pattern.search(t):
            return name
    if _CHAT_RE.match(t) and len(t.split()) <= 5:
        return CHAT_TOPIC
    return OTHER_TOPIC


def question_key(question: str) -> str:
    """Kunci pengelompokan: huruf kecil, tanpa tanda baca dan kata pengisi ("dong", "ya", "sih")."""
    t = _NORM_RE.sub(" ", question.casefold())
    return " ".join(_FILLER_RE.sub(" ", t).split())


def _parse_time(value: str | None) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("T", " ")[:19]).timestamp()
    except ValueError:
        return 0.0


def assign_topics(rows: list[dict]) -> list[str]:
    """Topik tiap baris (urutan sama dengan rows). Pesan lanjutan yang pendek tanpa topik sendiri mengikuti topik
    pesan sebelumnya dari pengguna yang sama dalam satu percakapan."""
    topics = [topic_of(r["question"]) for r in rows]
    order = sorted(range(len(rows)), key=lambda i: (_parse_time(rows[i]["created_at"]), i))
    last: dict[tuple, tuple[float, str]] = {}  # (channel, user) -> (waktu, topik) pesan sebelumnya
    for i in order:
        r = rows[i]
        who = (r.get("channel"), r.get("user_ref"))
        when = _parse_time(r["created_at"])
        prev = last.get(who) if r.get("user_ref") else None
        if (topics[i] == OTHER_TOPIC and prev and prev[1] not in NOT_GAPS and prev[1] != OTHER_TOPIC
                and when - prev[0] <= CONVERSATION_GAP_SECONDS
                and len(r["question"].split()) <= FOLLOW_UP_MAX_WORDS):
            topics[i] = prev[1]
        last[who] = (when, topics[i])
    return topics


def summarize(rows: list[dict], top_n: int = 10, gap_examples: int = 5) -> dict:
    """rows: dict dengan question, status, created_at, feedback (1/-1/None), dan bila ada channel serta user_ref
    (untuk mengenali pesan lanjutan), urut dari yang terbaru."""
    topics: dict[str, Counter] = defaultdict(Counter)
    groups: dict[str, dict] = {}
    gaps: dict[str, dict[str, dict]] = defaultdict(dict)

    for r, topic in zip(rows, assign_topics(rows)):
        is_gap = r["status"] == "not_found" or r.get("feedback") == -1
        topics[topic]["total"] += 1
        topics[topic]["answered"] += r["status"] == "answered"
        topics[topic]["not_found"] += r["status"] == "not_found"
        topics[topic]["down"] += r.get("feedback") == -1

        key = question_key(r["question"]) or r["question"]
        g = groups.setdefault(key, {"question": r["question"], "topic": topic, "count": 0, "last": r["created_at"]})
        g["count"] += 1  # baris urut terbaru dulu: contoh pertanyaan dan "last" diambil dari yang terbaru

        if is_gap and topic not in NOT_GAPS:
            item = gaps[topic].setdefault(key, {"question": r["question"], "count": 0, "last": r["created_at"],
                                                "not_found": 0, "down": 0})
            item["count"] += 1
            item["not_found"] += r["status"] == "not_found"
            item["down"] += r.get("feedback") == -1

    topic_list = sorted(({"topic": t, **dict(c)} for t, c in topics.items()), key=lambda x: (-x["total"], x["topic"]))
    for t in topic_list:
        for k in ("answered", "not_found", "down"):
            t.setdefault(k, 0)
    recent_first = sorted((g for g in groups.values() if g["topic"] not in NOT_GAPS), key=lambda g: g["last"], reverse=True)
    frequent = sorted(recent_first, key=lambda g: -g["count"])[:top_n]  # sama banyak: yang terbaru dulu
    gap_list = []
    for topic, items in gaps.items():
        questions = sorted(sorted(items.values(), key=lambda q: q["last"], reverse=True), key=lambda q: -q["count"])
        gap_list.append({"topic": topic, "count": sum(q["count"] for q in questions),
                         "distinct": len(questions), "questions": questions[:gap_examples]})
    gap_list.sort(key=lambda g: (-g["count"], g["topic"]))

    return {
        "total": len(rows),
        "answered": sum(r["status"] == "answered" for r in rows),
        "not_found": sum(r["status"] == "not_found" for r in rows),
        "errors": sum(r["status"] == "error" for r in rows),
        "down": sum(r.get("feedback") == -1 for r in rows),
        "topics": topic_list,
        "frequent": frequent,
        "gaps": gap_list,
    }
