"""Pipeline tanya-jawab: retrieve -> guardrail -> generate -> sumber -> log.

Guardrail berlapis:
1. Panjang pertanyaan dibatasi.
2. Skor hybrid terbaik harus >= SCORE_THRESHOLD, kalau tidak LLM tidak dipanggil sama sekali.
3. LLM diminta membalas TIDAK_DITEMUKAN bila konteks tidak memuat jawaban.
4. Kegagalan LLM (kuota, jaringan) menghasilkan pesan ramah, bukan error mentah.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime

from ..about import about_answer, identity_answer, is_about_question, is_identity_question
from ..config import Settings
from ..db import db, get_index_version
from .clock import describe_now, now_local, resolve_relative_days
from .llm import LLMClient, LLMError
from .prompt import (
    CHAT_PROMPT,
    NOT_FOUND_MESSAGE,
    NOT_FOUND_TOKEN,
    REWRITE_PROMPT,
    SCHEDULE_CHAT_PROMPT,
    SYSTEM_PROMPT,
    build_chat_prompt,
    build_prompt,
    build_rewrite_prompt,
    build_schedule_chat_prompt,
)
from .search import Hit, Retriever
from .textclean import clean_answer, clip_middle, is_affirmation
from .timetable import Timetable, answer_schedule, is_nuanced, load_timetable, schedule_facts

# Pesan lebih panjang langsung memakai pesan 'tidak ditemukan' baku (hemat kuota). Cukup longgar supaya cerita
# kendala yang panjang tetap sampai ke LLM dan diarahkan ke kontak yang tepat.
CHAT_MAX_WORDS = 60
DIRECTORY_CATEGORY = "kontak"  # dokumen kategori ini menjadi DIREKTORI KONTAK yang selalu dikirim ke LLM
DIRECTORY_MAX_CHARS = 3000  # batas supaya direktori tidak menghabiskan token di setiap pertanyaan
FALLBACK_SOURCE_RATIO = 0.9  # tanpa sitasi dari LLM: sumber tambahan harus sedekat 90% dari skor sumber terbaik
REWRITE_MAX_WORDS = 15  # pesan lebih panjang dianggap sudah berdiri sendiri (tanpa panggilan LLM tambahan)
HISTORY_MAX_TURNS = 3
HISTORY_MAX_CHARS = 600  # cukup untuk ringkasan topik beserta daftar pilihannya (jawaban bertahap)
# jawaban yang bergantung pada waktu sekarang tidak boleh dipakai ulang dari cache
_TIME_SENSITIVE_RE = re.compile(r"\b(selanjutnya|berikutnya|nanti|tanggal|jam\s+berapa|jam\s+\d{2}\.\d{2}|minggu\s+ini|bulan\s+ini)\b", re.I)
_CITATION_RE = re.compile(r"\[(\d+)\]")
ERROR_MESSAGE = "Maaf, layanan jawaban sedang bermasalah. Coba lagi beberapa saat lagi."
_NORM_RE = re.compile(r"[^\w\s]", re.UNICODE)
# Tawaran di akhir jawaban: "Mau aku jelaskan juga batas waktunya?"
_OFFER_RE = re.compile(
    r"\b(?:mau|perlu|ingin|butuh)\s+(?:aku|saya)\s+(?:bantu\s+)?"
    r"(?:jelaskan|jelasin|terangkan|bahas|kasih tahu|kasih tau|ceritakan|rangkum|tunjukkan|sebutkan|berikan|kirimkan)\s+"
    r"(?:juga\s+)?(?:lebih\s+(?:lanjut|detail)\s+)?(?:tentang\s+|soal\s+|mengenai\s+)?(.+?)\s*\?*\s*$", re.I)
# Jawaban di cache hanya berlaku untuk versi prompt yang membuatnya: prompt diubah = cache lama tidak dipakai lagi.
_PROMPT_VERSION = hashlib.sha1(SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:8]


@dataclass
class AskResult:
    query_id: int
    status: str  # answered | not_found | error
    answer: str
    sources: list[dict] = field(default_factory=list)
    top_score: float | None = None
    cached: bool = False
    hits: list[dict] = field(default_factory=list)
    standalone_question: str | None = None  # hasil tulis ulang pesan lanjutan, bila ada

    def to_dict(self, include_debug: bool = False) -> dict:
        data = {
            "query_id": self.query_id,
            "status": self.status,
            "found": self.status == "answered",
            "answer": self.answer,
            "sources": self.sources,
            "top_score": self.top_score,
            "cached": self.cached,
        }
        if include_debug:
            data["hits"] = self.hits
            data["standalone_question"] = self.standalone_question
        return data


def normalize_question(q: str) -> str:
    return " ".join(_NORM_RE.sub(" ", q.casefold()).split())


def _source_dict(n: int, h: Hit) -> dict:
    return {
        "n": n,
        "doc_id": h.doc_id,
        "title": h.doc_title,
        "heading": h.heading_path,
        "url": h.source_url,
        "effective_date": h.effective_date,
        "score": round(h.score, 4),
        "downloadable": h.downloadable,
    }


def _cited_sources(answer: str, hits: list[Hit]) -> list[dict]:
    cited = sorted({int(n) for n in _CITATION_RE.findall(answer) if 1 <= int(n) <= len(hits)})
    if not cited:
        # LLM lupa mencantumkan nomor: ambil sumber yang benar-benar dekat dengan yang terbaik (maks. tiga), bukan
        # tiga teratas begitu saja. Hit di bawah ambang kemiripan tidak boleh ikut, karena dari sumber inilah
        # tombol "Unduh" dan daftar sumber dibuat.
        top = hits[0].score
        cited = [i for i, h in enumerate(hits[:3], 1) if i == 1 or h.score >= FALLBACK_SOURCE_RATIO * top]
    return [_source_dict(n, hits[n - 1]) for n in cited]


class Pipeline:
    def __init__(self, retriever: Retriever, llm: LLMClient, settings: Settings):
        self.retriever = retriever
        self.llm = llm
        self.settings = settings
        self._directory_cache: tuple[int, str] | None = None  # (index_version, isi direktori)
        self._timetable_cache: tuple[int, Timetable | None] | None = None  # (index_version, jadwal kuliah)

    # -- cache --------------------------------------------------------------------------------

    def _cache_key(self, version: int, question: str, category: str | None) -> str:
        raw = f"{_PROMPT_VERSION}|{version}|{category or ''}|{normalize_question(question)}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    def _directory(self, conn, version: int) -> str:
        """Isi dokumen kategori 'kontak' yang sudah di-index. Dibaca ulang hanya bila indeks berubah."""
        cached = self._directory_cache
        if cached and cached[0] == version:
            return cached[1]
        rows = conn.execute(
            """
            SELECT c.content FROM chunks c JOIN documents d ON d.id = c.doc_id
            WHERE d.category = ? ORDER BY d.effective_date DESC, d.id, c.chunk_index
            """,
            (DIRECTORY_CATEGORY,),
        ).fetchall()
        text = "\n\n".join(r["content"] for r in rows)[:DIRECTORY_MAX_CHARS].strip()
        self._directory_cache = (version, text)
        return text

    def _timetable(self, conn, version: int) -> Timetable | None:
        """Baris dokumen jadwal kuliah terindeks. Dibaca ulang hanya bila indeks berubah."""
        cached = self._timetable_cache
        if cached and cached[0] == version:
            return cached[1]
        tt = load_timetable(conn)
        self._timetable_cache = (version, tt)
        return tt

    def _cache_get(self, conn, key: str) -> dict | None:
        ttl = self.settings.cache_ttl_hours
        if ttl <= 0:
            return None
        row = conn.execute(
            """
            SELECT answer, sources_json, top_score FROM answer_cache
            WHERE key = ? AND created_at >= datetime('now', ?)
            """,
            (key, f"-{ttl} hours"),
        ).fetchone()
        return dict(row) if row else None

    def _cache_put(self, conn, key: str, answer: str, sources: list[dict], top: float | None) -> None:
        if self.settings.cache_ttl_hours <= 0:
            return
        conn.execute(
            """
            INSERT INTO answer_cache(key, answer, sources_json, top_score, created_at)
            VALUES (?, ?, ?, ?, datetime('now'))
            ON CONFLICT(key) DO UPDATE SET answer = excluded.answer,
              sources_json = excluded.sources_json, top_score = excluded.top_score,
              created_at = excluded.created_at
            """,
            (key, answer, json.dumps(sources, ensure_ascii=False), top),
        )

    # -- log ----------------------------------------------------------------------------------

    def _log(self, *, question, category, channel, user_ref, status, answer, top_score,
             sources, latency_ms, cached=False, error=None, llm=None) -> int:
        with db() as conn:
            cur = conn.execute(
                """
                INSERT INTO query_log(channel, user_ref, question, category, status, answer,
                                      top_score, sources_json, latency_ms, cached, error, llm)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (channel, user_ref, question, category, status, answer, top_score,
                 json.dumps(sources, ensure_ascii=False), latency_ms, int(cached), error, llm),
            )
            return int(cur.lastrowid)

    def _phrase_schedule(self, question: str, history: list[tuple[str, str]] | None, answer: str, facts: str,
                         used: list[int]) -> str | None:
        """Tanggapan natural untuk koreksi atau kebingungan soal jadwal. Gagal: None (pakai jawaban jadwal apa adanya)."""
        turns = [(q[:HISTORY_MAX_CHARS], clip_middle(a, HISTORY_MAX_CHARS)) for q, a in (history or [])[-2:]]
        used[0] += 1
        try:
            raw = self.llm.generate(SCHEDULE_CHAT_PROMPT, build_schedule_chat_prompt(turns, question, answer, facts))
        except LLMError:
            return None
        text = clean_answer(raw)
        return text if text and not text.startswith(NOT_FOUND_TOKEN) else None

    @staticmethod
    def _accepted_offer(question: str, history: list[tuple[str, str]] | None) -> str | None:
        """Pesan "boleh"/"iya mau" setelah tawaran bot -> pertanyaan tentang hal yang ditawarkan (tanpa LLM)."""
        if not history or not is_affirmation(question):
            return None
        last_q, last_a = history[-1]
        lines = [ln.strip() for ln in last_a.splitlines() if ln.strip().endswith("?")]
        m = _OFFER_RE.search(lines[-1]) if lines else None
        if not m:
            return None
        return f"Jelaskan {m.group(1).rstrip(' ?.')} (lanjutan dari pertanyaan: {last_q[:HISTORY_MAX_CHARS]})"

    def _standalone(self, question: str, history: list[tuple[str, str]] | None, used: list[int]) -> str:
        """Tulis ulang pesan lanjutan ("kalo hari kamis?") menjadi pertanyaan lengkap memakai riwayat chat.

        Satu panggilan LLM, hanya bila ada riwayat dan pesannya pendek. Gagal atau hasilnya janggal: pakai pesan asli.
        """
        if not history or len(question.split()) > REWRITE_MAX_WORDS:
            return question
        accepted = self._accepted_offer(question, history)
        if accepted:
            return accepted[: self.settings.max_question_chars]
        turns = [(q[:HISTORY_MAX_CHARS], clip_middle(a, HISTORY_MAX_CHARS)) for q, a in history[-HISTORY_MAX_TURNS:]]
        used[0] += 1
        try:
            raw = self.llm.generate(REWRITE_PROMPT, build_rewrite_prompt(turns, question))
        except LLMError:
            return question
        lines = raw.strip().splitlines()
        text = " ".join(lines[0].split()).strip(" \"'") if lines else ""
        if not text or text.startswith(NOT_FOUND_TOKEN) or _CITATION_RE.search(text):
            return question
        return text[: self.settings.max_question_chars]

    def _llm_fallback(self, question: str, now_text: str | None, directory: str,
                      used: list[int]) -> tuple[str, str]:
        """Balasan LLM saat dokumen tidak menjawab: ("answered", obrolan ringan) atau ("not_found", pesan ramah
        yang mengarahkan ke kontak dari direktori bila relevan)."""
        if len(question.split()) > CHAT_MAX_WORDS:
            return "not_found", NOT_FOUND_MESSAGE
        used[0] += 1
        try:
            raw = self.llm.generate(CHAT_PROMPT, build_chat_prompt(question, now_text, directory)).strip()
        except LLMError:
            return "not_found", NOT_FOUND_MESSAGE
        if raw.startswith(NOT_FOUND_TOKEN):
            text = raw[len(NOT_FOUND_TOKEN):].lstrip(" :.-\n").strip()
            if not text or _CITATION_RE.search(text):
                text = NOT_FOUND_MESSAGE
            return "not_found", clean_answer(text)
        if not raw or _CITATION_RE.search(raw):
            return "not_found", NOT_FOUND_MESSAGE
        return "answered", clean_answer(raw)

    # -- inti -----------------------------------------------------------------------------------

    def ask(
        self,
        question: str,
        category: str | None = None,
        channel: str = "api",
        user_ref: str | None = None,
        history: list[tuple[str, str]] | None = None,
        now: datetime | None = None,
    ) -> AskResult:
        started = time.perf_counter()
        question = " ".join(question.split())[: self.settings.max_question_chars]
        category = category or None

        standalone: str | None = None
        used = [0]  # jumlah panggilan LLM pada permintaan ini (dicatat di log bersama nama modelnya)

        def finish(status, answer, sources=None, top=None, cached=False, error=None, hits=None):
            qid = self._log(
                question=question, category=category, channel=channel, user_ref=user_ref,
                status=status, answer=answer, top_score=top, sources=sources or [],
                latency_ms=int((time.perf_counter() - started) * 1000), cached=cached, error=error,
                llm=getattr(self.llm, "name", None) if used[0] else None,
            )
            return AskResult(qid, status, answer, sources or [], top, cached, hits or [], standalone)

        if not question:
            return finish("not_found", NOT_FOUND_MESSAGE)

        now = now or now_local(self.settings.timezone)

        # 0. "siapa yang membuat kamu?" dijawab dengan data tim yang tetap (tanpa LLM, tidak bisa salah sebut nama)
        if is_about_question(question):
            return finish("answered", about_answer())
        if is_identity_question(question):
            return finish("answered", identity_answer())

        # jadwal kuliah per kelas/ruang dijawab langsung dari baris jadwal (tanpa LLM); bila kurang jelas,
        #    bertanya balik (kelas, angkatan, hari). Pesan lain lanjut ke RAG.
        if category in (None, "akademik"):
            with db() as conn:
                tt = self._timetable(conn, get_index_version(conn))
            reply = answer_schedule(tt, question, history, now) if tt else None
            if reply:
                text, with_source = reply
                if is_nuanced(question):  # koreksi/bingung: fakta dari jadwal, kalimatnya dirangkai LLM
                    text = self._phrase_schedule(question, history, text, schedule_facts(tt, question, history, now),
                                                 used) or text
                return finish("answered", text, [tt.source()] if with_source else [])

        # 1. pesan lanjutan dilengkapi dari riwayat chat; log tetap mencatat pesan asli
        search_q = self._standalone(question, history, used)
        if search_q != question:
            standalone = search_q
        # waktu server: "hari ini"/"besok"/"sekarang" diganti nama hari sebenarnya (baris jadwal memuat nama hari)
        now_text = describe_now(now, self.settings.timezone)
        search_q = resolve_relative_days(search_q, now)

        # 2. cache jawaban untuk pertanyaan yang sama pada versi indeks yang sama
        time_sensitive = bool(_TIME_SENSITIVE_RE.search(search_q))
        with db() as conn:
            version = get_index_version(conn)
            key = self._cache_key(version, search_q, category)
            cached = None if time_sensitive else self._cache_get(conn, key)
            directory = self._directory(conn, version)
        if cached:
            return finish("answered", cached["answer"], json.loads(cached["sources_json"]),
                          cached["top_score"], cached=True)

        # 3. retrieval + ambang skor
        hits = self.retriever.search(search_q, category=category)
        debug_hits = [h.to_debug() for h in hits]
        top = hits[0].score if hits else None
        if not hits or top < self.settings.score_threshold:
            status, text = self._llm_fallback(search_q, now_text, directory, used)
            return finish(status, text, top=top, hits=debug_hits)

        # 4. generate
        used[0] += 1
        try:
            raw = self.llm.generate(SYSTEM_PROMPT, build_prompt(search_q, hits, now_text, directory))
        except LLMError as exc:
            return finish("error", ERROR_MESSAGE, top=top, error=str(exc), hits=debug_hits)

        if raw.strip().strip(".").upper() == NOT_FOUND_TOKEN or raw.strip().startswith(NOT_FOUND_TOKEN):
            status, text = self._llm_fallback(search_q, now_text, directory, used)
            return finish(status, text, top=top, hits=debug_hits)

        raw = clean_answer(raw)
        sources = _cited_sources(raw, hits)
        if not time_sensitive:
            with db() as conn:
                self._cache_put(conn, key, raw, sources, top)
        return finish("answered", raw, sources, top, hits=debug_hits)
