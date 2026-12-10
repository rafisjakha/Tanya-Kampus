"""Pertanyaan jadwal per kelas/ruang dijawab dari baris jadwal tanpa LLM, dan bertanya balik bila kurang jelas."""
from datetime import datetime, timedelta, timezone

import pytest

from app.rag.timetable import (
    Timetable,
    answer_schedule,
    describe_room,
    parse_class_code,
    parse_lecturers,
    parse_rows,
)

WIB = timezone(timedelta(hours=7))
KAMIS_10 = datetime(2026, 12, 10, 10, 15, tzinfo=WIB)  # Kamis 10.15

SCHEDULE_MD = """# Jadwal Perkuliahan Semester Ganjil

## Jadwal hari Senin, kelas mulai jam 06.30

- Kuliah PANCASILA | Hari Senin | Jam 06.30 sampai 07.30 | Ruang RKB.KJ.203 | Dosen kode KIH | Kelas JS1TI-26-REG-01
- Kuliah STRUKTUR DATA | Hari Senin | Jam 06.30 sampai 08.30 | Ruang RKB.KJ.302 | Dosen INDRA AULIA (IAU) | Kelas S1IT-KJ-25-01
- Kuliah ORARKOM | Hari Senin | Jam 09.30 sampai 11.30 | Ruang RKB.KJ.404 | Dosen kode FER | Kelas S1IT-KJ-24-01

## Jadwal hari Kamis, kelas mulai jam 06.30

- Kuliah BLOCKCHAIN | Hari Kamis | Jam 06.30 sampai 08.30 | Ruang RKB.KJ.404 | Dosen AGUNG KURNIAWAN (KWN) | Kelas S1IT-KJ-23-003
- Kuliah BLOCKCHAIN | Hari Kamis | Jam 09.30 sampai 11.30 | Ruang RKB.KJ.403 | Dosen SYIFA (SYJ) | Kelas S1IT-KJ-23-001
- Praktikum PEMR. WEB | Hari Kamis | Jam 09.30 sampai 11.30 | Ruang RLB.KJ.402 | Dosen ARIES (AED) | Kelas S1IT-KJ-24-03
- Kuliah KALKULUS | Hari Kamis | Jam 12.30 sampai 14.30 | Ruang RKB.KJ.201 | Dosen DEVAN (DJV) | Kelas S1IT-KJ-25-03

## Jadwal hari Jumat, kelas mulai jam 08.30

- Kuliah PROYEK TI | Hari Jumat | Jam 08.30 sampai 10.30 | Ruang RKB.KJ.403 | Dosen SYIFA (SYJ) | Kelas S1IT-KJ-23-003

## Daftar kode dosen

- IAU: INDRA AULIA, S.TI., M.Kom.
- SYJ: SYIFA NURGAIDA YUTIA, S.Tr., M.T.
"""


@pytest.fixture()
def tt():
    return Timetable({"id": 5, "title": "Jadwal", "source_url": None, "effective_date": None, "downloadable": 1},
                     parse_rows(SCHEDULE_MD), parse_lecturers(SCHEDULE_MD))


def ask(tt, *messages, now=KAMIS_10):
    """Kirim beberapa pesan berurutan seperti di chat; kembalikan balasan terakhir (None = lanjut ke RAG)."""
    history, reply = [], None
    for m in messages:
        reply = answer_schedule(tt, m, history, now)
        history.append((m, reply[0] if reply else "jawaban RAG"))
    return reply


def test_kode_kelas_dan_ruang_diurai():
    c = parse_class_code("S1IT-KJ-23-003")
    assert (c.angkatan, c.number, c.suffix) == (23, 3, "003")
    c = parse_class_code("JS1TI-26-REG-01")
    assert (c.angkatan, c.number) == (26, 1)
    assert describe_room("RKB.KJ.404") == "RKB.KJ.404 (ruang kelas, Kampus B Halimun, lantai 4)"
    assert describe_room("RLB.KJ.402") == "RLB.KJ.402 (lab, Kampus B Halimun, lantai 4)"
    assert describe_room("XYZ.12") == "XYZ.12"


def test_semua_baris_terbaca(tt):
    assert len(tt.rows) == 8
    assert tt.angkatans == [23, 24, 25, 26]
    praktikum = next(r for r in tt.rows if r.kind == "Praktikum")
    assert (praktikum.course, praktikum.start, praktikum.end) == ("PEMR. WEB", "09.30", "11.30")


def test_kelas_003_hari_ini_hanya_baris_kelas_itu(tt):
    text, with_source = ask(tt, "kalo kelas 003 ada matkul apa aja hari ini?")
    assert with_source
    assert "Hari ini (Kamis), kelas S1IT-KJ-23-003 (angkatan 2023)" in text
    assert "06.30-08.30 BLOCKCHAIN di RKB.KJ.404 (ruang kelas, Kampus B Halimun, lantai 4)" in text
    assert "S1IT-KJ-23-001" not in text.split("Kalau maksudmu")[0]
    assert "S1IT-KJ-25-03" in text  # disebut sebagai kemungkinan angkatan lain


def test_pesan_lanjutan_mewarisi_hari(tt):
    text, _ = ask(tt, "kalo kelas 003 ada matkul apa aja hari ini?", "kalo kelas 001?")
    assert "S1IT-KJ-23-001" in text and "Hari ini (Kamis)" in text and "09.30-11.30 BLOCKCHAIN" in text


def test_tanpa_kelas_ditanya_kelasnya(tt):
    text, with_source = ask(tt, "hari ini ada kelas apa aja?")
    assert not with_source and "kelas mana" in text


def test_nomor_ambigu_ditanya_angkatan_lalu_dijawab(tt):
    text, _ = ask(tt, "hari ini ada kelas apa aja?", "kelas 01")
    assert "angkatan berapa" in text
    assert "S1IT-KJ-24-01" in text and "S1IT-KJ-25-01" in text and "JS1TI-26-REG-01" in text
    text, with_source = ask(tt, "hari ini ada kelas apa aja?", "kelas 01", "2024")
    assert with_source and "S1IT-KJ-24-01" in text
    assert "nggak ada jadwal kuliah" in text and "Senin" in text  # 24-01 hanya kuliah hari Senin


def test_tanpa_hari_ditanya_harinya_lalu_seminggu(tt):
    text, with_source = ask(tt, "jadwal kelas S1IT-KJ-23-003")
    assert not with_source and "hari apa" in text
    text, _ = ask(tt, "jadwal kelas S1IT-KJ-23-003", "seminggu")
    assert "Kamis:" in text and "Jumat:" in text and "PROYEK TI" in text


def test_angkatan_saja_ditanya_nomor_kelas(tt):
    text, _ = ask(tt, "angkatan 2023 jadwal hari kamis")
    assert "Angkatan 2023 punya kelas 001, 003" in text


def test_kelas_tidak_ada(tt):
    text, _ = ask(tt, "kelas 7 angkatan 23 hari senin")
    assert "tidak menemukan kelas 7 angkatan 2023" in text and "angkatan 2025: 01, 03" in text


def test_kelas_reg_berarti_angkatan_2026(tt):
    text, _ = ask(tt, "kelas reg 1 hari senin")
    assert "JS1TI-26-REG-01" in text and "PANCASILA" in text


def test_ruangan_yang_sedang_dipakai(tt):
    text, with_source = ask(tt, "ruangan mana saja yang sedang kelas?")
    assert with_source and "Sekarang (Kamis, 10.15)" in text
    assert "RKB.KJ.403" in text and "RLB.KJ.402" in text
    assert "RKB.KJ.404" not in text  # kelas 06.30-08.30 sudah selesai


def test_ruang_tertentu_dan_ruang_kosong(tt):
    text, _ = ask(tt, "ruang 404 hari senin dipakai siapa aja?")
    assert "RKB.KJ.404" in text and "ORARKOM, kelas S1IT-KJ-24-01" in text
    text, _ = ask(tt, "ada ruang kosong jam 10?")
    assert "RKB.KJ.404" in text and "RKB.KJ.403 (" not in text
    text, with_source = ask(tt, "ruang kosong dong")
    assert not with_source and "hari apa" in text


def test_mata_kuliah_tanpa_hari_dicari_seminggu(tt):
    text, _ = ask(tt, "proyek ti kelas 003 kapan?")
    assert "Jumat:" in text and "08.30-10.30 PROYEK TI" in text and "BLOCKCHAIN" not in text


@pytest.mark.parametrize("question", [
    "apa syarat KP?",
    "kelas internasional itu apa?",
    "apa itu mata kuliah proyek ti?",
    "jadwal sidang tugas akhir hari senin?",
    "makasih ya",
])
def test_pertanyaan_lain_diteruskan_ke_rag(tt, question):
    assert ask(tt, question) is None


def test_ucapan_terima_kasih_setelah_jadwal_tidak_dianggap_jadwal(tt):
    assert ask(tt, "kelas 003 hari ini", "makasih ya") is None


def test_pipeline_menjawab_jadwal_tanpa_llm(client, auth, stub_llm):
    r = client.post("/api/documents/manual", headers=auth,
                    json={"title": "Jadwal Perkuliahan", "markdown": SCHEDULE_MD, "category": "akademik"})
    doc_id = r.json()["id"]
    assert client.post(f"/api/documents/{doc_id}/index", headers=auth).status_code == 200

    from app import deps

    pipeline = client.app.dependency_overrides[deps.get_pipeline]()
    res = pipeline.ask("kelas 003 hari ini ada apa?", now=KAMIS_10)
    assert res.status == "answered" and "BLOCKCHAIN" in res.answer
    assert res.sources and res.sources[0]["doc_id"] == doc_id
    res = pipeline.ask("kelas 01", history=[("hari ini ada kelas apa aja?", "Boleh aku tahu kamu kelas mana?")],
                       now=KAMIS_10)
    assert "angkatan berapa" in res.answer and res.sources == []
    assert stub_llm.calls == 0


def test_hari_dari_awal_percakapan_tetap_diingat(tt):
    # alur nyata: hari disebut di pesan pertama, angkatan baru dijawab di pesan kelima
    text, with_source = ask(tt, "kelas 003 besok ada matkul apa aja ya?", "kalo kelas 002?", "kalo kelas 001?",
                            "kalo kelas 01?", "angkatan 25")
    assert with_source and "S1IT-KJ-25-01" in text and "Besok (Jumat)" in text


def test_kode_dosen_dijawab_beserta_mata_kuliahnya(tt):
    text, with_source = ask(tt, "oalah okay, kalo dosen kode IAU tuh siapa ya?")
    assert with_source and "Dosen dengan kode IAU adalah INDRA AULIA, S.TI., M.Kom." in text and ".." not in text
    assert "STRUKTUR DATA: S1IT-KJ-25-01" in text
    text, _ = ask(tt, "oalah okay, kalo dosen kode IAU tuh siapa ya?", "kalo hari senin?")
    assert "Jadwal mengajar INDRA AULIA" in text and "06.30-08.30 STRUKTUR DATA" in text


def test_dosen_dicari_lewat_nama_dan_kode_tanpa_nama(tt):
    text, _ = ask(tt, "bu syifa ngajar apa aja?")
    assert "kode SYJ" in text and "PROYEK TI" in text and "BLOCKCHAIN" in text
    text, _ = ask(tt, "dosen kode FER siapa?")
    assert "tidak tercantum" in text and "ORARKOM" in text


@pytest.mark.parametrize("question", ["akun IAU aku error", "dosen wali aku siapa?", "dosen pembimbing TA gimana?"])
def test_singkatan_lain_bukan_kode_dosen(tt, question):
    assert ask(tt, question) is None


def test_beberapa_kode_dosen_sekaligus(tt):
    text, _ = ask(tt, "dosen dengan kode IAU dan SYJ siapa ya?")
    assert "kode IAU adalah INDRA AULIA" in text and "kode SYJ adalah SYIFA NURGAIDA YUTIA" in text
    text, _ = ask(tt, "dosen dengan kode IAU dan SYJ siapa ya?", "senin?")
    assert "INDRA AULIA, S.TI., M.Kom. (kode IAU)" in text and "(kode SYJ) tidak ada jadwal mengajar" in text


@pytest.mark.parametrize("reply", ["angkatan 2023 003", "2023 003", "angkatan 23 kelas 3", "23-003"])
def test_angkatan_dan_nomor_dalam_satu_balasan(tt, reply):
    text, with_source = ask(tt, "kalo besok ada matkul apa aja?", reply)
    assert with_source and "Besok (Jumat), kelas S1IT-KJ-23-003 (angkatan 2023)" in text and "PROYEK TI" in text


def test_rentang_jam_dan_ganti_hari_mempertahankan_jam(tt):
    # Kamis 09.30-11.30 RKB.KJ.403 dan RLB.KJ.402 dipakai; 12.30-14.30 RKB.KJ.201
    text, _ = ask(tt, "kalo jam 11 sampe jam 1 yang kosong dimana?")
    assert "Hari ini (Kamis) jam 11.00-13.00" in text
    assert "RKB.KJ.403" not in text and "RKB.KJ.201" not in text and "RKB.KJ.404" in text
    text, _ = ask(tt, "kalo jam 11 sampe jam 1 yang kosong dimana?", "kalo besok?")
    assert "Besok (Jumat) jam 11.00-13.00" in text  # jam tetap, hari berganti
    text, _ = ask(tt, "kalo jam 11 sampe jam 1 yang kosong dimana?", "kalo besok?", "jam 8 sampe jam 9")
    assert "Besok (Jumat) jam 08.00-09.00" in text and "RKB.KJ.403 (" not in text  # hari tetap besok


def test_ganti_topik_tidak_membawa_hari_dan_jam(tt):
    text, _ = ask(tt, "kalo jam 1 sampe jam 3 yang kosong dimana?", "dosen IAU tuh nama lengkapnya siapa ya?")
    assert "Dosen dengan kode IAU adalah INDRA AULIA" in text and "jam 13.00" not in text
    text, _ = ask(tt, "kelas 003 hari ini", "ruang 404 dipakai siapa aja?")
    assert "hari apa" in text  # hari dari pertanyaan kelas tidak dibawa ke pertanyaan ruang
    text, _ = ask(tt, "kelas 003 hari ini", "kalo kelas 001?")
    assert "Hari ini (Kamis)" in text  # topik sama: hari tetap dibawa
