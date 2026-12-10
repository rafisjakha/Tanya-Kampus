"""Fungsi murni untuk bot (tanpa dependensi Telegram) supaya mudah dites."""
from __future__ import annotations

import html
import json
import logging
import re
import time
from pathlib import Path

from ..about import LECTURER, PARTNER, PARTNER_HEAD, TEAM_NAME, developer_lines
from ..rag.textclean import clean_answer, clip_middle

_log = logging.getLogger("tanya_kampus.bot")
TELEGRAM_LIMIT = 4096

WELCOME = (
    "Halo! Aku Tanya Kampus, asisten Prodi S1 Teknologi Informasi Telkom University Jakarta.\n\n"
    "Aku bantu cari informasi seputar magang, Kerja Praktik (KP), MBKM, Innovillage, konversi TAK, "
    "template dokumen, dan tugas akhir dari dokumen resmi, lengkap dengan sumbernya.\n\n"
    "Lagi ada kendala, misalnya soal pembayaran atau akun kampus? Ceritakan saja, nanti aku arahkan "
    "ke kontak yang tepat.\n\n"
    "Cara pakai: ketik pertanyaanmu langsung di kolom chat, contoh: Apa syarat mendaftar Kerja Praktik?\n\n"
    "Jawaban hanya berdasarkan dokumen yang tersedia. Untuk hal yang menentukan (batas waktu, "
    "persyaratan), selalu cocokkan dengan Prodi.\n\n"
    "Privasi: pertanyaanmu dicatat bersama ID Telegram untuk memperbaiki layanan."
)

HELP = (
    "Perintah:\n"
    "/menu : tampilkan tombol menu\n"
    "/about : tentang Tanya Kampus dan tim pengembang\n"
    "/tanya <pertanyaan> : tanya soal magang, KP, MBKM, TAK, dan lainnya\n"
    "/help : bantuan ini\n\n"
    "Di chat pribadi, kamu bisa langsung mengetik pertanyaan tanpa perintah."
)

MENU_TEXT = "Pilih menu di bawah, atau langsung ketik pertanyaanmu."

TANYA_TEXT = (
    "Ketik pertanyaanmu langsung di kolom chat.\n\n"
    "Contoh:\n"
    "- Apa syarat mendaftar Kerja Praktik?\n"
    "- Bagaimana cara konversi magang ke SKS?\n"
    "- Kegiatan apa saja yang bisa dapat poin TAK?\n"
    "- Ada template laporan KP?"
)

ABOUT = (
    "Tentang Tanya Kampus\n\n"
    "Tanya Kampus adalah chatbot Telegram berbasis RAG (Retrieval-Augmented Generation) yang membantu mahasiswa "
    "mendapatkan jawaban seputar magang, Kerja Praktik, MBKM, Innovillage, konversi TAK, template dokumen, dan "
    "tugas akhir dengan cepat. Jawabannya hanya berdasarkan dokumen resmi Prodi Teknologi Informasi yang sudah "
    "dipublikasikan, lengkap dengan sumbernya.\n\n"
    "Kenapa dibuat? Pedoman magang, KP, MBKM, TAK, tugas akhir, dan berbagai template dokumen tersebar di berbagai kanal "
    "dan direvisi tiap tahun ajaran, sehingga informasi di grup percakapan sering simpang siur atau sudah tidak "
    "berlaku. Tanya Kampus menjadi kanal tanya-jawab otomatis yang konsisten, sekaligus mengurangi beban staf Prodi "
    "yang harus menjawab pertanyaan serupa berulang kali.\n\n"
    f"Mitra: {PARTNER} (Kaprodi: {PARTNER_HEAD})\n\n"
    f"Tim pengembang ({TEAM_NAME}):\n{developer_lines()}\n\n"
    f"Dosen pengampu: {LECTURER}"
)

def _duration(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60} menit" if seconds >= 60 and seconds % 60 == 0 else f"{seconds} detik"


def session_expired_text(timeout: float) -> str:
    return (
        f"Sesi percakapan berakhir karena tidak ada aktivitas selama {_duration(timeout)}. "
        "Tekan Mulai di bawah atau kirim /start untuk memulai lagi."
    )


SESSION_NEEDED = "Sesi belum dimulai atau sudah berakhir. Tekan Mulai di bawah atau kirim /start untuk memulai."

TEXT_ONLY = "Aku hanya bisa membaca pesan teks. Ketik pertanyaanmu ya, contoh: Apa syarat mendaftar Kerja Praktik?"
DOWNLOAD_FAILED = "Maaf, file tidak bisa dikirim saat ini. Silakan ambil dari sumber resmi kampus."
NO_QUESTION = "Tulis pertanyaannya setelah perintah, contoh:\n/tanya Apa syarat mendaftar Kerja Praktik?"
BUSY = "Tunggu sebentar sebelum bertanya lagi."
STARTING = "Sedang diproses, tunggu sebentar ya."
START_LABEL = "Mulai"


def is_start_text(text: str) -> bool:
    """Pesan yang dikirim saat tombol "Mulai" (keyboard balasan) ditekan."""
    return text.strip().casefold() in {"mulai", "▶️ mulai", "▶ mulai"}
API_DOWN = "Maaf, layanan sedang tidak bisa dihubungi. Coba lagi beberapa saat lagi."
HANDLER_FAILED = "Maaf, pesanmu gagal diproses karena ada kendala. Coba kirim ulang ya."


_CITATION_RE = re.compile(r"[ \t]*(?:\[\d+\])+")


def format_answer(result: dict) -> str:
    """Teks jawaban untuk Telegram. Penanda sumber [1] dibuang karena daftar sumber tidak ditampilkan."""
    text = _CITATION_RE.sub("", clean_answer(result["answer"]))
    return re.sub(r"[ \t]+([.,;:!?])", r"\1", text).strip()


# Nomor telepon Indonesia: +62 811-9780-0200, 0811 9780 0200, 62811..., (021) 545 1597, 021-5451697.
# Jam ("08.30"), kode kelas ("S1IT-KJ-23-003"), tahun, dan angka biasa sengaja tidak cocok.
_PHONE_RE = re.compile(r"(?<![\w/=@.])\(?(?:\+62|62|0)[\s.\-]?\(?\d{2,4}\)?[\s.\-]?\d{3,4}[\s.\-]?\d{3,5}(?![\w@])")


def wa_number(raw: str) -> str | None:
    """Nomor dalam format wa.me (hanya angka, kode negara 62), atau None bila bukan nomor telepon yang wajar."""
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("0"):
        digits = "62" + digits[1:]
    return digits if digits.startswith("62") and 10 <= len(digits) <= 15 else None


def linkify_phones(text: str) -> str:
    """Ubah teks jawaban menjadi HTML Telegram: tiap nomor telepon menjadi tautan https://wa.me/<nomor>.

    Nomor tetap tampil seperti aslinya dan bisa diketuk. Semua teks lain di-escape supaya aman dikirim dengan
    parse_mode=HTML."""
    out, pos = [], 0
    for m in _PHONE_RE.finditer(text):
        number = wa_number(m.group())
        if not number:
            continue
        out.append(html.escape(text[pos:m.start()], quote=False))
        out.append(f'<a href="https://wa.me/{number}">{html.escape(m.group(), quote=False)}</a>')
        pos = m.end()
    out.append(html.escape(text[pos:], quote=False))
    return "".join(out)


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Pecah pesan panjang di batas baris/spasi supaya tidak melebihi batas Telegram."""
    parts: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        parts.append(text)
    return parts


class Cooldown:
    """Batasi frekuensi pertanyaan per pengguna untuk menjaga kuota LLM."""

    def __init__(self, seconds: float, clock=time.monotonic):
        self.seconds = seconds
        self._clock = clock
        self._last: dict[int, float] = {}

    def allow(self, user_id: int) -> bool:
        now = self._clock()
        last = self._last.get(user_id)
        if last is not None and now - last < self.seconds:
            return False
        self._last[user_id] = now
        if len(self._last) > 5000:  # bersihkan entri lama
            cutoff = now - self.seconds
            self._last = {k: v for k, v in self._last.items() if v >= cutoff}
        return True


# Riwayat hanya dipakai untuk memahami pesan lanjutan: API memakai 600 karakter jawaban (awal dan akhir), dan penjawab jadwal
# hanya membaca pertanyaannya. Menyimpan lebih dari ini hanya membuang memori dan ruang disk.
HISTORY_QUESTION_CHARS = 500
HISTORY_ANSWER_CHARS = 600


class ChatHistory:
    """Riwayat tanya-jawab singkat per pengguna (di memori) supaya pesan lanjutan bisa dipahami.

    Hanya beberapa giliran terakhir dan kedaluwarsa setelah `ttl` detik tanpa pesan baru. Bila `store_path` diisi,
    riwayat disimpan ke file JSON dan dimuat lagi saat bot menyala, supaya restart bot (deploy, atau mode dev yang
    memuat ulang bot tiap kode berubah) tidak memutus percakapan yang sedang berjalan.
    """

    def __init__(self, ttl: float = 600, max_turns: int = 10, clock=time.monotonic,
                 store_path: Path | None = None, wall_clock=time.time):
        self.ttl, self.max_turns, self._clock, self._wall = ttl, max_turns, clock, wall_clock
        self._store = Path(store_path) if store_path else None
        self._turns: dict[int, list[tuple[float, str, str]]] = {}
        self._load()

    def _load(self) -> None:
        if not self._store or not self._store.exists():
            return
        try:
            data = json.loads(self._store.read_text())
            mono, wall = self._clock(), self._wall()
            for user, turns in data.items():  # waktu disimpan sebagai jam dinding, diubah balik ke jam monotonic
                kept = [(mono - (wall - float(ts)), str(q), str(a)) for ts, q, a in turns if wall - float(ts) < self.ttl]
                if kept:
                    self._turns[int(user)] = kept[-self.max_turns:]
        except (OSError, ValueError, TypeError):
            _log.warning("File riwayat chat %s tidak terbaca, diabaikan", self._store)
            self._turns = {}

    def _save(self) -> None:
        if not self._store:
            return
        mono, wall = self._clock(), self._wall()
        data = {}
        for u, turns in self._turns.items():  # riwayat yang sudah kedaluwarsa tidak ikut disimpan
            live = [(wall - (mono - t), q, a) for t, q, a in turns if mono - t < self.ttl]
            if live:
                data[str(u)] = live
        try:
            self._store.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._store.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False))
            tmp.replace(self._store)
        except OSError:
            _log.warning("Gagal menyimpan riwayat chat ke %s", self._store, exc_info=True)

    def get(self, user_id: int) -> list[tuple[str, str]]:
        now = self._clock()
        turns = [t for t in self._turns.get(user_id, []) if now - t[0] < self.ttl]
        if turns:
            self._turns[user_id] = turns
        else:
            self._turns.pop(user_id, None)
        return [(q, a) for _, q, a in turns]

    def add(self, user_id: int, question: str, answer: str) -> None:
        now = self._clock()
        turns = [t for t in self._turns.get(user_id, []) if now - t[0] < self.ttl]
        turns.append((now, question[:HISTORY_QUESTION_CHARS], clip_middle(answer, HISTORY_ANSWER_CHARS)))
        self._turns[user_id] = turns[-self.max_turns:]
        if len(self._turns) > 5000:  # bersihkan pengguna yang sudah lama diam
            self._turns = {u: ts for u, ts in self._turns.items() if ts and now - ts[-1][0] < self.ttl}
        self._save()

    def clear(self, user_id: int) -> None:
        if self._turns.pop(user_id, None) is not None:
            self._save()
