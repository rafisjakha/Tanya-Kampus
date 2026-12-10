"""Sesi percakapan bot: berakhir bila pengguna diam selama `timeout` detik, lalu harus /start lagi.

Saat sesi berakhir, bot mengirim pemberitahuan lewat callback `on_expire`. timeout <= 0 berarti sesi tidak dipakai.

Bila `store_path` diisi, sesi yang aktif disimpan ke file JSON (batas waktunya dalam jam dinding) dan dipulihkan
lewat `restore()` saat bot menyala lagi. Tanpa ini, restart bot (deploy, atau mode dev yang memuat ulang bot tiap
kode berubah) menghapus semua hitung mundur, sehingga pemberitahuan "sesi berakhir" tidak pernah terkirim.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

log = logging.getLogger("tanya_kampus.bot")

# Sesi yang berakhir saat bot mati lebih lama dari ini tidak diberi tahu lagi (pemberitahuan basi membingungkan);
# pengguna tetap diminta /start saat mengirim pesan berikutnya.
LATE_NOTICE_SECONDS = 3600


class Sessions:
    def __init__(
        self,
        timeout: float,
        on_expire: Callable[[int, int], Awaitable[None]] | None = None,
        clock=time.monotonic,
        store_path: Path | None = None,
        wall_clock=time.time,
    ):
        self.timeout = timeout
        self._on_expire = on_expire
        self._clock = clock
        self._wall = wall_clock
        self._store = Path(store_path) if store_path else None
        self._deadline: dict[int, float] = {}
        self._chat: dict[int, int] = {}
        self._tasks: dict[int, asyncio.Task] = {}
        self._busy: set[int] = set()  # sedang menunggu jawaban: jangan kedaluwarsakan di tengah proses

    @property
    def enabled(self) -> bool:
        return self.timeout > 0

    def is_active(self, user_id: int) -> bool:
        if not self.enabled:
            return True
        deadline = self._deadline.get(user_id)
        return deadline is not None and self._clock() < deadline

    def touch(self, user_id: int, chat_id: int) -> None:
        """Mulai atau perpanjang sesi, dan jadwalkan ulang hitung mundurnya."""
        if not self.enabled:
            return
        self._schedule(user_id, chat_id, self.timeout)
        self._save()

    def _schedule(self, user_id: int, chat_id: int, delay: float) -> None:
        deadline = self._clock() + delay
        self._deadline[user_id] = deadline
        self._chat[user_id] = chat_id
        old = self._tasks.pop(user_id, None)
        if old:
            old.cancel()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # dipanggil di luar event loop (mis. tes sinkron)
            return
        self._tasks[user_id] = loop.create_task(self._expire_later(user_id, chat_id, deadline, delay))

    def end(self, user_id: int) -> None:
        self._deadline.pop(user_id, None)
        self._chat.pop(user_id, None)
        task = self._tasks.pop(user_id, None)
        if task:
            task.cancel()
        self._save()

    def begin_work(self, user_id: int, chat_id: int) -> None:
        self._busy.add(user_id)
        self.touch(user_id, chat_id)

    def end_work(self, user_id: int, chat_id: int) -> None:
        """Jawaban sudah terkirim: hitung mundur dimulai ulang dari sekarang."""
        self._busy.discard(user_id)
        self.touch(user_id, chat_id)

    async def _expire_later(self, user_id: int, chat_id: int, deadline: float, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        if user_id in self._busy or self._deadline.get(user_id) != deadline:
            return  # ada aktivitas baru atau jawaban masih diproses
        await self._expire(user_id, chat_id)

    async def _expire(self, user_id: int, chat_id: int) -> None:
        self._deadline.pop(user_id, None)
        self._chat.pop(user_id, None)
        self._tasks.pop(user_id, None)
        self._save()
        if self._on_expire:
            try:
                await self._on_expire(user_id, chat_id)
            except Exception:  # noqa: BLE001 - kegagalan kirim pesan tidak boleh mematikan bot
                log.exception("Gagal mengirim pemberitahuan sesi berakhir")

    # --- penyimpanan ---------------------------------------------------------------------------

    def _save(self) -> None:
        if not self._store:
            return
        now_mono, now_wall = self._clock(), self._wall()
        data = {str(u): {"chat_id": self._chat[u], "expires_at": now_wall + (d - now_mono)}
                for u, d in self._deadline.items() if u in self._chat}
        try:
            self._store.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._store.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            tmp.replace(self._store)
        except OSError:
            log.warning("Gagal menyimpan sesi ke %s", self._store, exc_info=True)

    async def restore(self) -> int:
        """Pulihkan sesi dari file setelah bot menyala lagi. Sesi yang masih berjalan dijadwalkan ulang; yang
        berakhir saat bot mati segera diberi tahu (bila belum terlalu lama). Mengembalikan jumlah sesi dipulihkan."""
        if not self.enabled or not self._store or not self._store.exists():
            return 0
        try:
            data = json.loads(self._store.read_text())
        except (OSError, ValueError):
            log.warning("File sesi %s tidak terbaca, diabaikan", self._store)
            return 0
        now = self._wall()
        restored, overdue = 0, []
        for user, item in data.items():
            try:
                user_id, chat_id, expires_at = int(user), int(item["chat_id"]), float(item["expires_at"])
            except (KeyError, TypeError, ValueError):
                continue
            remaining = expires_at - now
            if remaining > 0:
                self._schedule(user_id, chat_id, remaining)
                restored += 1
            elif -remaining <= LATE_NOTICE_SECONDS:
                overdue.append((user_id, chat_id))
        self._save()  # buang entri yang sudah lewat
        for user_id, chat_id in overdue:
            await self._expire(user_id, chat_id)
        return restored
