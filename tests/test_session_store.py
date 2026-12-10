"""Sesi bot bertahan saat bot restart: hitung mundur dilanjutkan dan pemberitahuan "sesi berakhir" tetap terkirim."""
import asyncio
import json

from app.bot.session import LATE_NOTICE_SECONDS, Sessions


def test_sesi_dilanjutkan_setelah_restart(tmp_path):
    store = tmp_path / "sessions.json"

    async def scenario():
        expired = []

        async def on_expire(user_id, chat_id):
            expired.append((user_id, chat_id))

        before = Sessions(0.3, on_expire, store_path=store)
        before.touch(7, 70)
        assert json.loads(store.read_text())["7"]["chat_id"] == 70
        await asyncio.sleep(0.1)
        # bot "mati" di sini: tugas hitung mundur lama ikut hilang bersama prosesnya
        for task in before._tasks.values():
            task.cancel()

        after = Sessions(0.3, on_expire, store_path=store)
        assert await after.restore() == 1
        assert after.is_active(7)
        await asyncio.sleep(0.35)  # sisa waktu ~0.2 detik, bukan 0.3 penuh dari awal
        assert expired == [(7, 70)]
        assert not after.is_active(7)
        assert json.loads(store.read_text()) == {}

    asyncio.run(scenario())


def test_sesi_yang_berakhir_saat_bot_mati_diberi_tahu_saat_menyala(tmp_path):
    store = tmp_path / "sessions.json"
    now = 1_000_000.0
    store.write_text(json.dumps({
        "1": {"chat_id": 10, "expires_at": now - 60},                         # berakhir semenit lalu
        "2": {"chat_id": 20, "expires_at": now - LATE_NOTICE_SECONDS - 60},  # sudah terlalu lama
    }))

    async def scenario():
        expired = []

        async def on_expire(user_id, chat_id):
            expired.append((user_id, chat_id))

        sessions = Sessions(180, on_expire, store_path=store, wall_clock=lambda: now)
        assert await sessions.restore() == 0
        assert expired == [(1, 10)]
        assert json.loads(store.read_text()) == {}

    asyncio.run(scenario())


def test_file_sesi_rusak_diabaikan(tmp_path):
    store = tmp_path / "sessions.json"
    store.write_text("bukan json")
    assert asyncio.run(Sessions(180, store_path=store).restore()) == 0


def test_tanpa_file_penyimpanan_tetap_jalan():
    sessions = Sessions(180)
    sessions.touch(1, 10)  # di luar event loop: tanpa tugas hitung mundur, tanpa file
    assert sessions.is_active(1)
