from app.bot.formatting import format_answer
from app.rag.textclean import clean_answer


def test_tebal_judul_dan_bullet_bintang_dibuang():
    raw = "## Jadwal\n* Kuliah **PROYEK TI** di __RKB.KJ.403__\n* Dosen `SYJ`"
    assert clean_answer(raw) == "Jadwal\n- Kuliah PROYEK TI di RKB.KJ.403\n- Dosen SYJ"


def test_tanda_hubung_khusus_jadi_hubung_biasa():
    assert clean_answer("S1IT‑KJ‑23‑003, 08.30‑10.30") == "S1IT-KJ-23-003, 08.30-10.30"


def test_bintang_biasa_dan_tanda_lain_tidak_rusak():
    assert clean_answer("Nilai 5 * 3 = 15 (lihat catatan*)") == "Nilai 5 * 3 = 15 (lihat catatan*)"
    assert clean_answer("- poin satu\n1. poin dua") == "- poin satu\n1. poin dua"


def test_jawaban_contoh_dari_bot():
    raw = ("Tentu, ini infonya ya. Kelas S1IT‑KJ‑23‑003:\n\n"
           "- **Jumat, 08.30‑10.30** – Kuliah **PROYEK TI** [1]")
    text = format_answer({"status": "answered", "answer": raw, "sources": []})
    assert "**" not in text and "[1]" not in text and "‑" not in text
    assert "- Jumat, 08.30-10.30 – Kuliah PROYEK TI" in text


def test_sitasi_penuh_lebar_dibersihkan_juga():
    assert clean_answer("Nomornya +62 811 9780 0200【1】.") == "Nomornya +62 811 9780 0200[1]."
    text = format_answer({"status": "answered", "answer": "Hubungi admin prodi【1】 ya.", "sources": []})
    assert "【" not in text and "[1]" not in text and text == "Hubungi admin prodi ya."


def test_penekanan_satu_bintang_dibuang():
    assert clean_answer("Hai! Aku *Tanya Kampus*, asisten Prodi.") == "Hai! Aku Tanya Kampus, asisten Prodi."


def test_spasi_khusus_dan_perintah_terpotong_dirapikan():
    assert clean_answer("Silakan\u202fketik / about ya, 10 / 2 = 5") == "Silakan ketik /about ya, 10 / 2 = 5"


def test_sitasi_karangan_model_dibersihkan():
    raw = "Unggah bukti lewat sistem [3]c.i. Hubungi LAAK (loket lantai dasar) [Direktori Kontak]."
    assert clean_answer(raw) == "Unggah bukti lewat sistem [3]. Hubungi LAAK (loket lantai dasar)."
    assert clean_answer("Lihat pasal 3[2] dan [1].") == "Lihat pasal 3[2] dan [1]."


def test_potong_tengah_menyimpan_tawaran_di_akhir():
    from app.rag.textclean import clip_middle

    text = "isi " * 300 + "Mau aku jelaskan batas waktunya?"
    clipped = clip_middle(text, 600)
    assert len(clipped) <= 600 and clipped.endswith("Mau aku jelaskan batas waktunya?")
    assert clip_middle("pendek", 600) == "pendek"


def test_balasan_setuju():
    from app.rag.textclean import is_affirmation

    assert is_affirmation("boleh dong tolong") and is_affirmation("Iya mau!") and is_affirmation("gas")
    assert not is_affirmation("makasih ya") and not is_affirmation("jelasin caranya") and not is_affirmation("")


def test_sitasi_berupa_nama_dibuang():
    assert clean_answer("Lewat iGracias [ PIC TAK ]. Validasi oleh LAAK [1].") == "Lewat iGracias. Validasi oleh LAAK [1]."
    assert clean_answer("Lihat [panduan](https://contoh.id).") == "Lihat [panduan](https://contoh.id)."
