import pytest

from app.db import db
from tests.conftest import SAMPLE_MD


def test_health(client):
    assert client.get("/health").json()["status"] == "ok"


def test_endpoint_admin_butuh_login(client):
    assert client.get("/api/documents").status_code == 401
    assert client.get("/api/stats").status_code == 401
    assert client.post("/api/reindex").status_code == 401


def test_login_salah_dan_benar(client):
    bad = client.post("/api/auth/login", json={"username": "admin", "password": "salah"})
    assert bad.status_code == 401
    ok = client.post("/api/auth/login", json={"username": "admin", "password": "password-tes-123"})
    assert ok.status_code == 200 and ok.json()["access_token"]


def test_login_dibatasi_setelah_banyak_gagal(client):
    from app.security import login_limiter

    login_limiter._hits.clear()
    codes = [
        client.post("/api/auth/login", json={"username": "admin", "password": "x"}).status_code
        for _ in range(7)
    ]
    login_limiter._hits.clear()
    assert 429 in codes


def test_alur_upload_markdown_index_dan_tanya(client, auth, stub_llm):
    up = client.post(
        "/api/documents/upload",
        headers=auth,
        files={"file": ("panduan.md", SAMPLE_MD.encode(), "text/markdown")},
        data={"title": "Panduan Akademik", "category": "Akademik", "effective_date": "2026-01-01"},
    )
    assert up.status_code == 201, up.text
    doc = up.json()
    assert doc["status"] == "draft" and doc["category"] == "akademik" and doc["has_original"]
    assert "original_path" not in doc

    idx = client.post(f"/api/documents/{doc['id']}/index", headers=auth).json()
    assert idx["status"] == "indexed" and idx["chunk_count"] >= 2 and not idx["dirty"]

    r = client.post(
        "/api/ask", headers={"X-API-Key": "bot-key-tes"},
        json={"question": "Kapan batas pengajuan cuti akademik?", "channel": "telegram", "user_ref": "42"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["found"] and body["status"] == "answered"
    assert body["sources"][0]["title"] == "Panduan Akademik"
    assert "Cuti" in stub_llm.last_prompt  # konteks yang tepat dikirim ke LLM
    assert "Berlaku: 2026-01-01" in stub_llm.last_prompt


def test_ask_butuh_api_key_bila_diset(client, indexed_doc):
    assert client.post("/api/ask", json={"question": "cuti"}).status_code == 401
    assert client.post("/api/ask", headers={"X-API-Key": "salah"}, json={"question": "cuti"}).status_code == 401


def test_pertanyaan_di_luar_dokumen_not_found(client, indexed_doc, stub_llm):
    stub_llm.reply = "TIDAK_DITEMUKAN"  # LLM menilai ini pertanyaan informasi, bukan obrolan
    r = client.post(
        "/api/ask", headers={"X-API-Key": "bot-key-tes"},
        json={"question": "Siapa pemenang piala dunia sepak bola terakhir?"},
    )
    body = r.json()
    assert body["status"] == "not_found" and not body["found"]
    assert "belum nemu info" in body["answer"]


def test_not_found_disusun_llm(client, indexed_doc, stub_llm):
    stub_llm.reply = "TIDAK_DITEMUKAN: Soal piala dunia aku belum nemu di dokumen, coba tanya bagian akademik ya."
    r = client.post(
        "/api/ask", headers={"X-API-Key": "bot-key-tes"},
        json={"question": "Siapa pemenang piala dunia sepak bola terakhir?"},
    )
    body = r.json()
    assert body["status"] == "not_found" and not body["found"]
    assert body["answer"] == "Soal piala dunia aku belum nemu di dokumen, coba tanya bagian akademik ya."


def test_obrolan_ringan_dijawab_llm_tanpa_sumber(client, indexed_doc, stub_llm):
    stub_llm.reply = "Makasih! Kalau ada yang mau ditanyakan soal akademik, tanya aja ya."
    r = client.post(
        "/api/ask", headers={"X-API-Key": "bot-key-tes"},
        json={"question": "kamu membantu sekali!"},
    )
    body = r.json()
    assert body["status"] == "answered"
    assert body["answer"] == stub_llm.reply
    assert body["sources"] == []


def test_pertanyaan_panjang_tidak_dianggap_obrolan(client, indexed_doc, stub_llm):
    q = "Siapa pemenang piala dunia sepak bola terakhir " + "dan seterusnya " * 40  # > CHAT_MAX_WORDS
    r = client.post("/api/ask", headers={"X-API-Key": "bot-key-tes"}, json={"question": q})
    assert r.json()["status"] == "not_found"
    assert stub_llm.calls == 0


def test_llm_membalas_tidak_ditemukan(client, indexed_doc, stub_llm):
    stub_llm.reply = "TIDAK_DITEMUKAN"
    r = client.post("/api/ask", headers={"X-API-Key": "bot-key-tes"},
                    json={"question": "Bagaimana cara cuti akademik?"})
    assert r.json()["status"] == "not_found"


def test_kegagalan_llm_jadi_pesan_ramah(client, indexed_doc, stub_llm):
    from app.rag.llm import LLMError

    def boom(system, prompt):
        raise LLMError("kuota habis")

    stub_llm.generate = boom
    r = client.post("/api/ask", headers={"X-API-Key": "bot-key-tes"},
                    json={"question": "Bagaimana cara cuti akademik?"})
    assert r.status_code == 200
    assert r.json()["status"] == "error" and "bermasalah" in r.json()["answer"]


def test_cache_jawaban_dan_invalidasi_saat_index_berubah(client, auth, indexed_doc, stub_llm):
    h = {"X-API-Key": "bot-key-tes"}
    q = {"question": "Bagaimana cara cuti akademik?"}
    first = client.post("/api/ask", headers=h, json=q).json()
    second = client.post("/api/ask", headers=h, json=q).json()
    assert not first["cached"] and second["cached"]
    assert stub_llm.calls == 1

    client.post(f"/api/documents/{indexed_doc['id']}/index", headers=auth)  # versi indeks naik
    third = client.post("/api/ask", headers=h, json=q).json()
    assert not third["cached"] and stub_llm.calls == 2


def test_filter_kategori(client, auth, indexed_doc, stub_llm):
    h = {"X-API-Key": "bot-key-tes"}
    r = client.post("/api/ask", headers=h, json={"question": "cuti akademik", "category": "tugas_akhir"})
    assert r.json()["status"] == "not_found"
    r = client.post("/api/ask", headers=h, json={"question": "cuti akademik", "category": "akademik"})
    assert r.json()["status"] == "answered"


def test_edit_markdown_menandai_dirty_dan_index_ulang_mengganti_chunk(client, auth, indexed_doc):
    doc_id = indexed_doc["id"]
    r = client.put(f"/api/documents/{doc_id}", headers=auth,
                   json={"markdown": "# Panduan Akademik\n\n## Wisuda\n\nWisuda diadakan setiap bulan Oktober."})
    assert r.json()["dirty"] is True and r.json()["status"] == "indexed"
    client.post(f"/api/documents/{doc_id}/index", headers=auth)
    chunks = client.get(f"/api/documents/{doc_id}/chunks", headers=auth).json()
    assert len(chunks) == 1 and "Wisuda" in chunks[0]["content"]
    # chunk lama tidak lagi bisa ditemukan lewat keyword
    with db() as conn:
        n = conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH 'KRS'").fetchone()[0]
    assert n == 0


def test_hapus_dokumen_membersihkan_chunk_dan_fts(client, auth, indexed_doc):
    doc_id = indexed_doc["id"]
    assert client.delete(f"/api/documents/{doc_id}", headers=auth).status_code == 204
    assert client.get(f"/api/documents/{doc_id}", headers=auth).status_code == 404
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH 'cuti'").fetchone()[0] == 0
    r = client.post("/api/ask", headers={"X-API-Key": "bot-key-tes"}, json={"question": "cuti akademik"})
    assert r.json()["status"] == "not_found"


def test_format_tidak_didukung_dan_file_kosong(client, auth):
    r = client.post("/api/documents/upload", headers=auth,
                    files={"file": ("a.exe", b"abc", "application/octet-stream")})
    assert r.status_code == 422
    r = client.post("/api/documents/upload", headers=auth,
                    files={"file": ("a.md", b"", "text/markdown")})
    assert r.status_code == 422


def test_url_internal_ditolak(client, auth):
    r = client.post("/api/documents/url", headers=auth, json={"url": "http://127.0.0.1:8000/health"})
    assert r.status_code == 422 and "internal" in r.json()["detail"]


def test_feedback_dan_log_dan_stats(client, auth, indexed_doc):
    h = {"X-API-Key": "bot-key-tes"}
    qid = client.post("/api/ask", headers=h, json={"question": "Bagaimana cara cuti akademik?"}).json()["query_id"]
    assert client.post("/api/feedback", headers=h, json={"query_id": qid, "rating": 1}).status_code == 200
    assert client.post("/api/feedback", headers=h, json={"query_id": qid, "rating": 5}).status_code == 422
    assert client.post("/api/feedback", headers=h, json={"query_id": 9999, "rating": 1}).status_code == 404

    client.post("/api/ask", headers=h, json={"question": "resep nasi goreng spesial"})
    logs = client.get("/api/logs", headers=auth).json()
    assert len(logs) == 2
    nf = client.get("/api/logs?status=not_found", headers=auth).json()
    assert len(nf) == 1 and nf[0]["question"].startswith("resep")
    s = client.get("/api/stats", headers=auth).json()
    assert s["queries"] == 2 and s["feedback_up"] == 1 and s["not_found"] == 1 and s["documents_indexed"] == 1


def test_admin_ask_menyertakan_debug(client, auth, indexed_doc):
    r = client.post("/api/admin/ask", headers=auth, json={"question": "Bagaimana cara cuti akademik?"})
    body = r.json()
    assert body["hits"] and {"semantic", "lexical", "score", "heading"} <= set(body["hits"][0])
    # endpoint publik tidak membocorkan debug
    pub = client.post("/api/ask", headers={"X-API-Key": "bot-key-tes"}, json={"question": "cuti akademik"}).json()
    assert "hits" not in pub


def test_bot_ingest_selalu_draft_dan_butuh_key(client, auth):
    files = {"file": ("info.md", b"# Info\n\nIsi dokumen cukup panjang untuk lolos validasi.", "text/markdown")}
    assert client.post("/api/bot/ingest", files=files).status_code == 401
    r = client.post("/api/bot/ingest", headers={"X-API-Key": "bot-key-tes"}, files=files,
                    data={"user_ref": "123"})
    assert r.status_code == 201 and r.json()["status"] == "draft"


def test_reindex_all(client, auth, indexed_doc):
    r = client.post("/api/reindex", headers=auth).json()
    assert r["total"] == 1 and r["ok"] == 1 and r["failed"] == []


def test_ganti_password(client, auth):
    r = client.post("/api/auth/change-password", headers=auth,
                    json={"old_password": "password-tes-123", "new_password": "password-baru-456"})
    assert r.status_code == 200
    again = client.post("/api/auth/login", json={"username": "admin", "password": "password-baru-456"})
    assert again.status_code == 200


def test_karakter_aneh_di_pertanyaan_tidak_merusak_pencarian(client, auth, indexed_doc):
    h = {"X-API-Key": "bot-key-tes"}
    for q in ['cuti "akademik"', "cuti'; DROP TABLE chunks;--", "KRS AND OR NOT (*)", "^^^ ??? ***", "cuti\x00akademik"]:
        r = client.post("/api/ask", headers=h, json={"question": q})
        assert r.status_code == 200, (q, r.text)
    # tabel tetap utuh
    assert len(client.get("/api/documents", headers=auth).json()) == 1
    assert client.get("/api/stats", headers=auth).json()["chunks"] >= 2


def test_pesan_lanjutan_ditulis_ulang_memakai_riwayat(client, indexed_doc, stub_llm):
    calls = []
    original = stub_llm.generate

    def generate(system, prompt):
        calls.append((system, prompt))
        if "menulis ulang pesan lanjutan" in system:
            return "Kapan batas pengajuan cuti akademik?"
        return original(system, prompt)

    stub_llm.generate = generate
    r = client.post(
        "/api/ask", headers={"X-API-Key": "bot-key-tes"},
        json={"question": "kalo batas pengajuannya?",
              "history": [{"question": "Bagaimana cara mengajukan cuti akademik?", "answer": "Ajukan tertulis [1]."}]},
    )
    assert r.status_code == 200
    rewrite_prompt = next(p for s, p in calls if "menulis ulang pesan lanjutan" in s)
    assert "Bagaimana cara mengajukan cuti akademik?" in rewrite_prompt and "kalo batas pengajuannya?" in rewrite_prompt
    answer_prompt = next(p for s, p in calls if "menulis ulang pesan lanjutan" not in s and "PERTANYAAN:" in p)
    assert "PERTANYAAN: Kapan batas pengajuan cuti akademik?" in answer_prompt
    assert r.json()["status"] == "answered"


def test_tanpa_riwayat_tidak_ada_panggilan_tulis_ulang(client, indexed_doc, stub_llm):
    client.post("/api/ask", headers={"X-API-Key": "bot-key-tes"}, json={"question": "kalo syaratnya?"})
    assert stub_llm.calls <= 1  # hanya jawaban, tanpa tulis ulang


def test_pertanyaan_panjang_dengan_riwayat_tidak_ditulis_ulang(client, indexed_doc, stub_llm):
    q = "Apa saja syarat sidang tugas akhir " + "dan seterusnya " * 8
    client.post("/api/ask", headers={"X-API-Key": "bot-key-tes"},
                json={"question": q, "history": [{"question": "a", "answer": "b"}]})
    assert "RIWAYAT:" not in stub_llm.last_prompt


def test_hari_ini_diganti_nama_hari_dan_waktu_server_masuk_prompt(client, indexed_doc, stub_llm):
    from datetime import datetime, timedelta, timezone

    from app import deps

    pipeline = client.app.dependency_overrides[deps.get_pipeline]()
    senin = datetime(2026, 10, 19, 14, 35, tzinfo=timezone(timedelta(hours=7)))
    pipeline.ask("Kapan batas pengajuan cuti akademik hari ini?", now=senin)
    assert "PERTANYAAN: Kapan batas pengajuan cuti akademik hari Senin?" in stub_llm.last_prompt
    assert "WAKTU SEKARANG: Senin, 19 Oktober 2026, pukul 14.35 WIB" in stub_llm.last_prompt


def test_jawaban_yang_bergantung_waktu_tidak_dicache(client, indexed_doc, stub_llm):
    from app import deps

    pipeline = client.app.dependency_overrides[deps.get_pipeline]()
    q = "Kapan batas pengajuan cuti akademik selanjutnya?"
    pipeline.ask(q)
    second = pipeline.ask(q)
    assert second.cached is False
    plain = "Kapan batas pengajuan cuti akademik?"
    pipeline.ask(plain)
    assert pipeline.ask(plain).cached is True


def test_log_mencatat_llm_yang_dipakai(client, auth, indexed_doc, stub_llm):
    ask = lambda q: client.post("/api/ask", headers={"X-API-Key": "bot-key-tes"}, json={"question": q})  # noqa: E731
    ask("Kapan batas pengajuan cuti akademik?")                  # memanggil LLM
    ask("Kapan batas pengajuan cuti akademik?")                  # dari cache: tanpa LLM
    rows = client.get("/api/logs", headers=auth).json()
    cached, fresh = rows[0], rows[1]
    assert fresh["llm"] == "stub" and fresh["cached"] is False
    assert cached["cached"] is True and cached["llm"] is None


def test_log_pertanyaan_kosong_tanpa_llm(client, auth, indexed_doc, stub_llm):
    stub_llm.reply = "TIDAK_DITEMUKAN"
    long_q = "Siapa pemenang piala dunia sepak bola terakhir " + "dan seterusnya " * 40  # > CHAT_MAX_WORDS
    client.post("/api/ask", headers={"X-API-Key": "bot-key-tes"}, json={"question": long_q})
    row = client.get("/api/logs", headers=auth).json()[0]
    assert row["status"] == "not_found" and row["llm"] is None  # pesan baku tanpa memanggil LLM


def test_pulse_butuh_login_dan_berubah_saat_data_berubah(client, auth, indexed_doc, stub_llm):
    assert client.get("/api/pulse").status_code == 401
    before = client.get("/api/pulse", headers=auth).json()
    assert before == client.get("/api/pulse", headers=auth).json()  # tanpa perubahan data: penanda sama
    client.post("/api/ask", headers={"X-API-Key": "bot-key-tes"}, json={"question": "Kapan batas pengajuan cuti akademik?"})
    after = client.get("/api/pulse", headers=auth).json()
    assert after["logs"] != before["logs"] and after["docs"] == before["docs"]


def test_tanpa_sitasi_sumber_yang_jauh_dari_yang_terbaik_tidak_ikut():
    """Dulu tiga hit teratas selalu dijadikan sumber (dan tombol Unduh) walau skornya jauh lebih rendah."""
    from app.rag.pipeline import _cited_sources
    from app.rag.search import Hit

    def hit(i, score):
        return Hit(chunk_id=i, doc_id=i, doc_title=f"Dok {i}", category="umum", heading_path=f"Dok {i} > Bagian",
                   content="x", effective_date=None, source_url=None, semantic=score, lexical=0.0, score=score,
                   downloadable=True)

    hits = [hit(1, 0.84), hit(2, 0.50), hit(3, 0.49)]
    assert [s["doc_id"] for s in _cited_sources("Jawaban tanpa nomor.", hits)] == [1]
    close = [hit(1, 0.84), hit(2, 0.80), hit(3, 0.49)]
    assert [s["doc_id"] for s in _cited_sources("Jawaban tanpa nomor.", close)] == [1, 2]
    assert [s["doc_id"] for s in _cited_sources("Jawaban [3].", hits)] == [3]  # sitasi eksplisit tetap dihormati


@pytest.mark.parametrize("question", ["siapa pengembangmu?", "siapa yang bikin bot ini?", "inventornya siapa sih?"])
def test_pertanyaan_pembuat_bot_dijawab_tanpa_llm(client, indexed_doc, stub_llm, question):
    from app import deps

    pipeline = client.app.dependency_overrides[deps.get_pipeline]()
    res = pipeline.ask(question)
    assert res.status == "answered" and "Muhammad Raihan Fadani (Project Manager)" in res.answer
    assert "Rafi Athallah Sjakha" in res.answer and "/about" in res.answer
    assert stub_llm.calls == 0


def test_pembuat_hal_lain_tidak_dianggap_pertanyaan_tentang_bot():
    from app.about import is_about_question

    assert not is_about_question("siapa pembuat template KP?")
    assert not is_about_question("halo, kamu siapa?")


@pytest.mark.parametrize("question", ["nama kamu siapa?", "nama kamu????", "halo, kamu siapa?"])
def test_pertanyaan_identitas_dijawab_nama_bot_tanpa_llm(client, indexed_doc, stub_llm, question):
    from app import deps

    pipeline = client.app.dependency_overrides[deps.get_pipeline]()
    res = pipeline.ask(question)
    assert res.answer.startswith("Aku Tanya Kampus") and "Raihan" not in res.answer
    assert stub_llm.calls == 0


def test_panel_admin_memakai_versi_aset(client):
    import re

    r = client.get("/admin/")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    assert re.search(r'src="app\.js\?v=[0-9a-f]{10}"', r.text)
    assert re.search(r'href="style\.css\?v=[0-9a-f]{10}"', r.text)
    assert client.get("/admin/app.js?v=abc").status_code == 200


def test_balasan_setuju_atas_tawaran_menjadi_pertanyaan_tanpa_llm_tulis_ulang(client, indexed_doc, stub_llm):
    from app import deps

    pipeline = client.app.dependency_overrides[deps.get_pipeline]()
    long_answer = "Cuti diajukan lewat portal. " * 40 + "\n\nMau aku jelaskan juga batas pengajuannya?"
    res = pipeline.ask("boleh dong tolong", history=[("gimana cara cuti akademik?", long_answer)])
    assert res.standalone_question.startswith("Jelaskan batas pengajuannya")
    assert stub_llm.calls == 1  # hanya jawaban; tanpa panggilan LLM untuk tulis ulang
    assert "PERTANYAAN: Jelaskan batas pengajuannya" in stub_llm.last_prompt


def test_discover_url_internal_ditolak_dan_tandai_yang_sudah_ada(client, auth, monkeypatch):
    r = client.post("/api/documents/url/discover", headers=auth, json={"url": "http://127.0.0.1:8000/"})
    assert r.status_code == 422 and "internal" in r.json()["detail"]

    from app.ingestion import crawler
    client.post("/api/documents/manual", headers=auth, json={
        "title": "Kurikulum", "markdown": "# Kurikulum\n\nIsi kurikulum.", "source_url": "https://prodi.example.ac.id/kurikulum"})
    monkeypatch.setattr(crawler, "discover", lambda url: [
        {"url": "https://prodi.example.ac.id/kurikulum/", "title": "Kurikulum", "kind": "page"},
        {"url": "https://prodi.example.ac.id/dosen/", "title": "Dosen", "kind": "page"}])
    r = client.post("/api/documents/url/discover", headers=auth, json={"url": "https://prodi.example.ac.id/"})
    assert r.status_code == 200
    assert [p["exists"] for p in r.json()["pages"]] == [True, False]
    assert client.post("/api/documents/url/discover", json={"url": "https://prodi.example.ac.id/"}).status_code == 401
