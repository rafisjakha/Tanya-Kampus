"""Menu Insight: topik yang paling sering ditanya dan knowledge yang perlu ditambah."""
import pytest

from app.insights import BOT_TOPIC, CHAT_TOPIC, OTHER_TOPIC, assign_topics, question_key, summarize, topic_of


@pytest.mark.parametrize("question, topic", [
    ("kalo mau daftar KP syaratnya apa aja?", "Kerja Praktik"),
    ("syarat kerja pratik apa", "Kerja Praktik"),
    ("dosen pembimbing TA gimana milihnya?", "Tugas Akhir"),  # lebih spesifik dari Dosen
    ("mau tanya soal TAK", "TAK"),
    ("kelas 003 besok ada matkul apa?", "Jadwal & ruang"),
    ("dosen kode IAU siapa?", "Dosen"),
    ("cara ikut pertukaran mahasiswa gimana?", "MBKM"),
    ("siapa pengembangmu?", BOT_TOPIC),
    ("tanya kampus itu apa?", BOT_TOPIC),
    ("hellooo", CHAT_TOPIC),
    ("makasih ya", CHAT_TOPIC),
    ("siapa pemenang piala dunia 2022?", OTHER_TOPIC),
])
def test_topik_dari_kata_kunci(question, topic):
    assert topic_of(question) == topic


def test_pertanyaan_sama_dikelompokkan_tanpa_kata_pengisi():
    assert question_key("Syarat KP apa ya?") == question_key("syarat kp apa dong")


def row(q, status="answered", t="2026-12-10 10:00:00", user="1", feedback=None):
    return {"question": q, "status": status, "created_at": t, "channel": "telegram", "user_ref": user,
            "feedback": feedback}


def test_pesan_lanjutan_pendek_ikut_topik_sebelumnya():
    rows = [row("cara lapornya gimana?", t="2026-12-10 10:01:00"), row("mau tanya soal TAK", t="2026-12-10 10:00:00")]
    assert assign_topics(rows) == ["TAK", "TAK"]
    later = [row("cara lapornya gimana?", t="2026-12-10 11:00:00"), row("mau tanya soal TAK")]  # sejam kemudian
    assert assign_topics(later)[0] == OTHER_TOPIC
    after_chat = [row("link", t="2026-12-10 10:01:00"), row("halo")]  # sapaan tidak diwariskan
    assert assign_topics(after_chat)[0] == OTHER_TOPIC


def test_ringkasan_topik_dan_knowledge_yang_kurang():
    rows = [  # terbaru dulu, seperti dari database
        row("syarat KP apa dong", status="not_found", t="2026-12-10 10:05:00", user="2"),
        row("Syarat KP apa ya?", status="not_found", t="2026-12-10 10:04:00", user="3"),
        row("cara lapor TAK", feedback=-1, t="2026-12-10 10:03:00", user="4"),
        row("halo", status="not_found", t="2026-12-10 10:02:00", user="5"),
        row("kelas 003 hari ini", t="2026-12-10 10:01:00", user="6"),
    ]
    s = summarize(rows)
    assert (s["total"], s["answered"], s["not_found"], s["down"]) == (5, 2, 3, 1)
    assert s["topics"][0] == {"topic": "Kerja Praktik", "total": 2, "answered": 0, "not_found": 2, "down": 0}
    assert s["frequent"][0]["count"] == 2 and s["frequent"][0]["question"] == "syarat KP apa dong"
    gaps = {g["topic"]: g for g in s["gaps"]}
    assert set(gaps) == {"Kerja Praktik", "TAK"}  # sapaan tidak dianggap kekurangan knowledge
    assert gaps["Kerja Praktik"]["count"] == 2 and gaps["Kerja Praktik"]["distinct"] == 1
    assert gaps["TAK"]["questions"][0]["down"] == 1


def test_endpoint_insights(client, auth, indexed_doc, stub_llm):
    stub_llm.reply = "TIDAK_DITEMUKAN"
    client.post("/api/ask", headers={"X-API-Key": "bot-key-tes"},
                json={"question": "syarat daftar magang apa?", "channel": "telegram", "user_ref": "7"})
    client.post("/api/admin/ask", headers=auth, json={"question": "syarat daftar magang apa?"})  # Tes Tanya
    d = client.get("/api/insights?days=7", headers=auth).json()
    assert d["days"] == 7 and d["total"] == 1  # pertanyaan dari Tes Tanya tidak dihitung
    assert d["gaps"][0]["topic"] == "Magang"
    assert client.get("/api/insights", headers={}).status_code == 401
