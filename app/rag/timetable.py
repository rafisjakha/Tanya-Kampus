"""Pertanyaan jadwal kuliah dijawab langsung dari baris dokumen jadwal, tanpa LLM.

Kode kelas S1IT-KJ-23-003: S1IT = S1 Teknologi Informasi, KJ = Kampus Jakarta, 23 = angkatan 2023, 003 = kelas ketiga
di angkatan itu. Penulisan nomornya tidak seragam antar angkatan (2023: 001, 2024 dan 2025: 01, 2026: JS1TI-26-REG-01),
jadi "kelas 01" bisa berarti beberapa kelas; bila begitu bot menanyakan angkatannya, tidak menebak.
Kode dosen (mis. IAU) dicari di "Daftar kode dosen" dokumen jadwal, beserta mata kuliah yang diajarnya.
Kode ruang RKB.KJ.404: R = ruang, K = kelas (L = lab, mis. RLB), B = Kampus B, KJ = Kampus Jakarta, 404 = lantai 4
ruang 04 (digit pertama lantai, sisanya nomor ruang). Tel-U Jakarta punya tiga kampus: A = Stasiun Bumi,
B = Halimun, C = Minangkabau. Pertanyaan lokasi ("ruang 403 di mana?") dijawab langsung dari kode ruangnya.

Pertanyaan yang kurang lengkap dijawab dengan pertanyaan balik satu per satu (kelas, lalu angkatan, lalu hari).
Balasan pendek berikutnya ("2023", "kamis", "seminggu", "kalo kelas 001?") digabung dengan pertanyaan sebelumnya
dari riwayat chat. Pertanyaan yang tidak dikenali sebagai pertanyaan jadwal dikembalikan ke pipeline RAG biasa.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime

from .clock import DAYS, day_name
from .textclean import is_affirmation

ROW_RE = re.compile(
    r"^- (Kuliah|Praktikum) (.+?) \| Hari (\w+) \| Jam (\d{2}\.\d{2})(?: sampai (\d{2}\.\d{2}))?"
    r" \| Ruang (\S+)(?: \| Dosen (.+?))?(?: \| Kelas (\S+))?\s*$",
    re.M,
)
# Kode ruang R + jenis + kampus: RKB = ruang kelas Kampus B, RLB = lab Kampus B. Huruf yang tidak dikenal dilewati.
ROOM_TYPES = {"K": "ruang kelas", "L": "lab"}
CAMPUSES = {"A": "Kampus A Stasiun Bumi", "B": "Kampus B Halimun", "C": "Kampus C Minangkabau"}
HISTORY_TURNS = 10  # sama dengan ChatHistory bot; tulis ulang LLM tetap hanya memakai 3 giliran terakhir
FRAGMENT_MAX_WORDS = 6


# --- data jadwal --------------------------------------------------------------------------------

@dataclass(frozen=True)
class Row:
    kind: str  # Kuliah | Praktikum
    course: str
    day: str
    start: str  # "06.30"
    end: str
    room: str
    lecturer: str
    class_code: str

    def covers(self, hhmm: str, until: str | None = None) -> bool:
        """Berlangsung pada jam itu, atau (bila `until` ada) beririsan dengan rentang hhmm-until."""
        if until:
            return self.start < until and self.end > hhmm
        return self.start <= hhmm < self.end


@dataclass(frozen=True)
class ClassInfo:
    code: str
    angkatan: int  # dua digit: 23 = angkatan 2023
    number: int
    suffix: str  # nomor apa adanya: "003", "01"


def parse_class_code(code: str) -> ClassInfo | None:
    """S1IT-KJ-23-003 -> angkatan 23 kelas 3; JS1TI-26-REG-01 -> angkatan 26 kelas 1."""
    nums = [p for p in code.split("-") if p.isdigit()]
    if len(nums) < 2:
        return None
    angkatan = next((p for p in nums[:-1] if len(p) == 2), None)
    if angkatan is None:
        return None
    return ClassInfo(code, int(angkatan), int(nums[-1]), nums[-1])


def room_number(room: str) -> str:
    last = room.split(".")[-1]
    return last if last.isdigit() else ""


def describe_room(room: str) -> str:
    """RKB.KJ.404 -> "RKB.KJ.404 (ruang kelas, Kampus B Halimun, lantai 4)"."""
    bits = []
    prefix = room.split(".")[0].upper()
    if len(prefix) == 3 and prefix[0] == "R":
        bits += [x for x in (ROOM_TYPES.get(prefix[1]), CAMPUSES.get(prefix[2])) if x]
    num = room_number(room)
    if len(num) >= 3:
        bits.append(f"lantai {num[0]}")
    return f"{room} ({', '.join(bits)})" if bits else room


_LECTURER_LINE_RE = re.compile(r"^- ([A-Z]{2,4}): (.+?)\s*$", re.M)
_ROW_LECTURER_RE = re.compile(r"(?:\(([A-Z]{2,4})\)|^kode ([A-Z]{2,4}))$")


def parse_lecturers(markdown: str) -> dict[str, str]:
    """Kode dosen -> nama dari bagian "Daftar kode dosen"."""
    part = markdown.split("## Daftar kode dosen", 1)
    if len(part) < 2:
        return {}
    section = part[1].split("\n## ", 1)[0]
    return {code: name for code, name in _LECTURER_LINE_RE.findall(section)}


def lecturer_code(row: "Row") -> str | None:
    m = _ROW_LECTURER_RE.search(row.lecturer)
    return (m.group(1) or m.group(2)) if m else None


def describe_location(room: str) -> str:
    """RKB.KJ.403 -> "RKB.KJ.403 itu ruang kelas di Kampus B Halimun, lantai 4 (ruang 03)."."""
    prefix = room.split(".")[0].upper()
    kind = ROOM_TYPES.get(prefix[1], "ruang") if len(prefix) == 3 and prefix[0] == "R" else "ruang"
    campus = CAMPUSES.get(prefix[2]) if len(prefix) == 3 and prefix[0] == "R" else None
    num = room_number(room)
    where = f" di {campus}, Tel-U Jakarta" if campus else ""
    floor = f", lantai {num[0]} (ruang {num[1:]})" if len(num) >= 3 else ""
    return f"{room} itu {kind}{where}{floor}."


def _plus_hour(hhmm: str) -> str:
    return f"{int(hhmm[:2]) + 1:02d}{hhmm[2:]}"


def parse_rows(markdown: str) -> list[Row]:
    rows = []
    for m in ROW_RE.finditer(markdown):
        kind, course, day, start, end, room, lecturer, code = m.groups()
        rows.append(Row(kind, course.strip(), day, start, end or _plus_hour(start), room,
                        (lecturer or "").strip(), code or ""))
    return rows


@dataclass
class Timetable:
    doc: dict  # id, title, source_url, effective_date, downloadable
    rows: list[Row]
    lecturers: dict[str, str] = field(default_factory=dict)  # kode -> nama ("" bila nama tidak tercantum)
    classes: dict[str, ClassInfo] = field(init=False)
    rooms: list[str] = field(init=False)
    angkatans: list[int] = field(init=False)
    courses: list[str] = field(init=False)

    def __post_init__(self):
        infos = (parse_class_code(r.class_code) for r in self.rows if r.class_code)
        self.classes = {c.code: c for c in infos if c}
        self.rooms = sorted({r.room for r in self.rows})
        self.angkatans = sorted({c.angkatan for c in self.classes.values()})
        self.courses = sorted({r.course for r in self.rows}, key=len, reverse=True)
        for r in self.rows:  # kode yang hanya muncul di baris jadwal ("kode KIH") ikut dikenal, tanpa nama
            code = lecturer_code(r)
            if code and code not in self.lecturers:
                name = r.lecturer.rsplit(" (", 1)[0] if r.lecturer.endswith(")") else ""
                self.lecturers[code] = name

    def source(self) -> dict:
        d = self.doc
        return {"n": 1, "doc_id": d["id"], "title": d["title"], "heading": "Jadwal", "url": d.get("source_url"),
                "effective_date": d.get("effective_date"), "score": 1.0, "downloadable": bool(d.get("downloadable"))}


def load_timetable(conn) -> Timetable | None:
    """Dokumen jadwal terindeks yang paling baru (tanggal berlaku, lalu id), atau None bila tidak ada."""
    docs = conn.execute(
        """
        SELECT id, title, source_url, effective_date, downloadable, markdown FROM documents
        WHERE status = 'indexed' AND markdown LIKE '%| Ruang %'
        ORDER BY COALESCE(effective_date, '') DESC, id DESC
        """
    ).fetchall()
    for d in docs:
        rows = parse_rows(d["markdown"])
        if rows:
            doc = {k: d[k] for k in ("id", "title", "source_url", "effective_date", "downloadable")}
            return Timetable(doc, rows, parse_lecturers(d["markdown"]))
    return None


# --- memahami pertanyaan ------------------------------------------------------------------------

@dataclass
class Query:
    mode: str | None = None  # "class" (jadwal satu kelas) | "room" (pemakaian ruang) | "lecturer" (dosen)
    lecturer: tuple[str, ...] | None = None  # kode dosen yang ditanyakan (bisa lebih dari satu)
    number: str | None = None  # nomor kelas apa adanya: "003", "3"
    angkatan: int | None = None  # dua digit
    angkatan_inherited: bool = False  # angkatan dari pesan sebelumnya, boleh dilepas bila tidak cocok
    room: tuple[str | None, str] | None = None  # (kode gedung atau None, nomor ruang)
    floor: int | None = None
    rooms_general: bool = False
    free: bool = False
    where: bool = False  # menanyakan lokasi ruang ("di mana?", "lokasinya"); hanya berlaku untuk pesan itu
    day: str | None = None
    day_label: str | None = None
    week: bool = False
    time: str | None = None  # "HH.MM"
    time_end: str | None = None  # akhir rentang ("jam 1 sampai jam 3"), atau None untuk satu titik waktu
    now: bool = False
    course: str | None = None
    bare: str | None = None  # balasan berupa angka saja; artinya ditentukan dari konteks


_EXCLUDE_RE = re.compile(
    r"\b(sidang|kp|kerja praktik|magang|mbkm|tak|ujian|uts|uas|wisuda|krs|libur|registrasi|bayar|pembayaran|"
    r"template|tugas akhir|ta|innovillage|cuti|yudisium|beasiswa|internasional)\b"
)
_SCHEDULE_WORD_RE = re.compile(
    r"\b(jadwal|kuliah|kul|matkul|makul|mata kuliah|kelas|kls|praktikum|ruang|ruangan|dipakai|dipake|kosong)\b")
_WEEK_RE = re.compile(r"\b(seminggu|sepekan|minggu ini|minggu depan|satu minggu|1 minggu|semua hari|seluruh hari)\b")
_DAY_RE = re.compile(r"\b(senin|selasa|rabu|kamis|jum'?at|sabtu|minggu)\b")
_REL_DAYS = (
    (re.compile(r"\b(?:hari|hr) ini\b"), 0, "hari ini"),
    (re.compile(r"\b(?:besok|esok|besuk)\b"), 1, "besok"),
    (re.compile(r"\blusa\b"), 2, "lusa"),
    (re.compile(r"\bkemarin\b"), -1, "kemarin"),
)
_NOW_RE = re.compile(r"\b(sekarang|skrg|skrng|saat ini|sedang|berlangsung|lagi (?:ada|dipakai|dipake|kelas|kuliah))\b")
_TIME_RE = re.compile(r"\b(?:jam|pukul|pkl)\s*(\d{1,2})(?:[.:](\d{2}))?\b")
_TIME_RANGE_RE = re.compile(
    r"\b(?:jam|pukul|pkl)\s*(\d{1,2})(?:[.:](\d{2}))?\s*(?:-|–|sampai|sampe|smpe|smp|hingga|s/d|sd|ke)\s*"
    r"(?:jam|pukul|pkl)?\s*(\d{1,2})(?:[.:](\d{2}))?\b")


def _hhmm(hour: str, minute: str | None) -> str:
    h = int(hour)
    h += 12 if h < 6 else 0  # "jam 1" = 13.00; tidak ada kuliah sebelum jam 6 pagi
    return f"{h:02d}.{minute or '00'}"
_ASKS_WHEN_RE = re.compile(r"\b(kapan|jam berapa|di ?mana|ruang berapa)\b")
_ANGKATAN_RE = re.compile(r"\b(?:angkatan|angk|akt)\s*'?\s*(\d{4}|\d{2})\b")
_AFTER_ANGKATAN_RE = re.compile(r"\s*[,/-]?\s*(?:kelas|kls)?\s*(?:reg\s*-?\s*)?(\d{1,3})\b")
_YEAR_AND_NUMBER_RE = re.compile(r"^'?(20\d{2}|\d{2})\s*[\s/-]\s*(\d{1,3})[?.!\s]*$")  # balasan "2023 003"
_YEAR_RE = re.compile(r"(?<![\d/])20(\d{2})(?![\d/])")
_PARTIAL_CODE_RE = re.compile(r"(?<![\d.:])(\d{2})\s*-\s*(?:reg\s*-\s*)?(\d{1,3})(?![\d.:])")
# dua angka berurutan: "kelas 25 02", "25/02", "kalo 25 02?" (angkatan lalu nomor kelas)
_NUMBER_PAIR_RE = re.compile(r"(?<![\d.:])(?<!jam )(?<!pukul )(\d{2})\s*[\s/]\s*(?:reg\s*-?\s*)?(\d{1,3})(?![\d.:])")
_FULL_CODE_RE = re.compile(r"\b(?:s1it|js1ti)[-\s]*(?:kj[-\s]*)?(\d{2})[-\s]*(?:reg[-\s]*)?(\d{1,3})\b")
_CLASS_NUM_RE = re.compile(r"\b(?:kelas|kls|kelasnya)\s*(?:ke\s*-?\s*|reg\s*-?\s*|nomor\s*|no\.?\s*)?(\d{1,3})\b")
_ROOM_CODE_RE = re.compile(r"\b(r[a-z]b)\s*[.\s]?\s*(?:kj\s*[.\s]?\s*)?(\d{3})\b")
_ROOM_NUM_RE = re.compile(r"\b(?:ruang(?:an)?|room|lab)\s*(?:no\.?\s*|nomor\s*)?(\d{3})\b")
_FLOOR_RE = re.compile(r"\blantai\s*(\d)\b")
_ROOMS_RE = re.compile(r"\bruang(?:an)?\b")
_LOCATION_RE = re.compile(r"\b(di ?mana|dmn|lokasi\w*|letak\w*|gedung\w*|kampus\b[\w\s]{0,20}?\b(?:mana|apa)|"
                          r"lantai berapa|arah\w*|ke sana)\b")
_FREE_RE = re.compile(r"\b(kosong|nganggur|(?:tidak|tdk|ga|gak|nggak|ngga|enggak|g)\s+(?:dipakai|dipake|dipakei|terpakai))\b")
_BARE_RE = re.compile(r"^'?(\d{1,4})[?.!\s]*$")


_LECTURER_HINT_RE = re.compile(r"\b(dosen|dosennya|kode|pak|bu|ibu|bapak|beliau|ngajar|mengajar|pengajar)\b")
_CODE_TOKEN_RE = re.compile(r"\b([A-Za-z]{3})\b")
_NAME_TITLE_WORDS = {"s.kom", "m.kom", "s.t", "m.t", "s.pd", "m.sc", "s.ti", "s.tr", "m.m.s.i", "s.st"}


def _find_lecturers(text: str, t: str, tt: Timetable) -> tuple[str, ...]:
    """Kode dosen yang disebut, berurutan: lewat kode (huruf besar, atau didahului kata seperti "dosen"/"kode")
    atau nama. "dosen kode IAU dan ZKP" -> ("IAU", "ZKP")."""
    found: list[str] = []
    hinted = bool(_LECTURER_HINT_RE.search(t))
    # kode tanpa kata petunjuk hanya bila ditulis kapital dan jelas ditanyakan ("IAU itu siapa?"), supaya singkatan
    # lain yang kebetulan sama (mis. "akun SIA") tidak dianggap kode dosen
    asks_who = bool(re.search(r"\bsiapa\b", t)) or len(t.split()) <= 3
    for m in _CODE_TOKEN_RE.finditer(text):
        code = m.group(1).upper()
        if code in tt.lecturers and code not in found and (hinted or (m.group(1).isupper() and asks_who)):
            found.append(code)
    named = {code: name.split(",")[0].casefold() for code, name in tt.lecturers.items() if name}
    for code, base in named.items():  # nama lengkap tanpa gelar, mis. "indra aulia"
        if code not in found and re.search(rf"(?<!\w){re.escape(base)}(?!\w)", t):
            found.append(code)
    if not found and hinted:  # satu kata nama yang cukup khas, mis. "bu syifa"
        words = set(re.findall(r"\w+", t))  # tanpa tanda baca: "indra?" -> "indra"
        hits = [code for code, base in named.items()
                if any(len(w) >= 4 and w not in _NAME_TITLE_WORDS and w in words for w in base.split())]
        if len(hits) == 1:
            found = hits
    return tuple(found)


def _course_key(text: str) -> str:
    return " ".join(text.casefold().replace("pemr.", "pemrograman").replace("&", " dan ").split())


def _parse(text: str, tt: Timetable, now: datetime) -> tuple[Query, str | None]:
    """Slot jadwal dari satu pesan, beserta jenisnya: "query", "fragment" (balasan pendek), atau None."""
    t = " ".join(text.casefold().replace("’", "'").split())
    q = Query()

    # kode kelas: lengkap, sebagian ("23-003"), atau "kelas 3"; kode ruang: "RKB.KJ.404", "ruang 404", "lantai 4"
    if m := (_FULL_CODE_RE.search(t) or _PARTIAL_CODE_RE.search(t)):
        if int(m.group(1)) in tt.angkatans:
            q.angkatan, q.number = int(m.group(1)), m.group(2)
    if q.number is None:
        for m in _NUMBER_PAIR_RE.finditer(t):  # hanya bila pasangan itu memang kelas yang ada di jadwal
            ang, num = int(m.group(1)), int(m.group(2))
            if any(c.angkatan == ang and c.number == num for c in tt.classes.values()):
                q.angkatan, q.number = ang, m.group(2)
                break
    if m := _ROOM_CODE_RE.search(t):
        q.room = (m.group(1).upper(), m.group(2))
    elif m := _ROOM_NUM_RE.search(t):
        q.room = (None, m.group(1))
    if q.number is None and (m := _CLASS_NUM_RE.search(t)):
        num = m.group(1)
        room_nums = {room_number(r) for r in tt.rooms}
        max_class = max((c.number for c in tt.classes.values()), default=0)
        if len(num) == 3 and not num.startswith("0") and int(num) > max_class and num in room_nums:
            q.room = q.room or (None, num)  # "kelas 404" maksudnya ruang 404
        else:
            q.number = num
            reg_angkatans = {c.angkatan for c in tt.classes.values() if "-REG-" in c.code.upper()}
            if "reg" in m.group(0) and len(reg_angkatans) == 1:
                q.angkatan = reg_angkatans.pop()
    if m := _FLOOR_RE.search(t):
        q.floor = int(m.group(1))
    if q.angkatan is None and (m := _ANGKATAN_RE.search(t)):
        q.angkatan = int(m.group(1)[-2:])
        if q.number is None and (n := _AFTER_ANGKATAN_RE.match(t, m.end())):
            q.number = n.group(1)
    if q.number is None and (m := _YEAR_AND_NUMBER_RE.match(t)) and int(m.group(1)[-2:]) in tt.angkatans:
        q.angkatan, q.number = int(m.group(1)[-2:]), m.group(2)
    if q.angkatan is None and (m := _YEAR_RE.search(t)) and int(m.group(1)) in tt.angkatans:
        q.angkatan = int(m.group(1))

    # waktu
    if _WEEK_RE.search(t):
        q.week = True
    t_days = _WEEK_RE.sub(" ", t)
    for pattern, offset, word in _REL_DAYS:
        if pattern.search(t_days):
            q.day = day_name(now, offset)
            q.day_label = f"{word} ({q.day})"
            break
    if q.day is None and (m := _DAY_RE.search(t_days)):
        q.day = {"jum'at": "Jumat"}.get(m.group(1), m.group(1).capitalize())
        q.day_label = f"hari {q.day}"
    if m := _TIME_RANGE_RE.search(t):
        q.time, q.time_end = _hhmm(m.group(1), m.group(2)), _hhmm(m.group(3), m.group(4))
        if q.time_end <= q.time:
            q.time_end = None
    elif m := _TIME_RE.search(t):
        q.time = _hhmm(m.group(1), m.group(2))
    elif _NOW_RE.search(t):
        q.now, q.time = True, f"{now:%H.%M}"
    if q.now and q.day is None and not q.week:  # "sekarang" selalu hari ini; jam lain mengikuti hari dari konteks
        q.day, q.day_label = day_name(now), f"hari ini ({day_name(now)})"

    # ruang kosong / ruangan apa saja, dan nama mata kuliah
    q.free = bool(_FREE_RE.search(t))
    q.where = bool(_LOCATION_RE.search(t))
    q.rooms_general = bool(_ROOMS_RE.search(t))
    key = _course_key(t)
    for course in tt.courses:
        if re.search(rf"(?<!\w){re.escape(_course_key(course))}(?!\w)", key):
            q.course = course
            break
    if m := _BARE_RE.match(t):
        q.bare = m.group(1)

    # jenis pesan
    excluded = _EXCLUDE_RE.search(t) and not (_FULL_CODE_RE.search(t) or _ROOM_CODE_RE.search(t))
    if not excluded and (codes := _find_lecturers(text, t, tt)):
        q.mode, q.lecturer = "lecturer", codes
        q.number = q.angkatan = q.room = q.floor = None
        q.free = q.rooms_general = False
        return q, "query"
    explicit = q.number is not None or q.room is not None or q.floor is not None
    slot = bool(q.day or q.week or q.time or q.angkatan or q.free or _ASKS_WHEN_RE.search(t))
    if excluded:
        return q, None
    if q.room is not None or q.floor is not None or q.free or (q.rooms_general and q.number is None):
        q.mode = "room"
    elif q.number is not None or q.angkatan is not None or _SCHEDULE_WORD_RE.search(t) or q.course:
        q.mode = "class"
    if explicit or ((_SCHEDULE_WORD_RE.search(t) or q.course) and slot):
        return q, "query"
    if len(t.split()) <= FRAGMENT_MAX_WORDS and (slot or q.bare or q.course or q.where):
        q.mode = q.mode if explicit or q.rooms_general else None
        return q, "fragment"
    return q, None


def _merge(old: Query, new: Query, tt: Timetable, kind: str) -> Query:
    """Pesan baru melengkapi atau mengganti slot dari pesan sebelumnya."""
    q = replace(old, bare=None)
    if new.mode and new.mode != old.mode:
        if new.mode != "room":
            q.room, q.floor, q.free, q.rooms_general = None, None, False, False
        if new.mode != "lecturer":
            q.lecturer = None
        if kind == "query" and old.mode is not None:
            # topik berganti (mis. ruang kosong -> nama dosen): hari, jam, dan mata kuliah topik lama tidak dibawa
            q.day = q.day_label = q.time = q.time_end = q.course = None
            q.week = q.now = False
        q.mode = new.mode
    if new.lecturer:
        q.lecturer = new.lecturer
    if new.number is not None:
        q.number = new.number
        q.angkatan_inherited = q.angkatan is not None and new.angkatan is None
    if new.angkatan is not None:
        q.angkatan, q.angkatan_inherited = new.angkatan, False
    if new.room is not None or new.floor is not None:
        q.room, q.floor = new.room, new.floor
    q.free = q.free or new.free
    q.where = new.where
    q.rooms_general = q.rooms_general or new.rooms_general
    if new.week:
        q.week, q.day, q.day_label, q.time, q.time_end, q.now = True, None, None, None, None, False
    if new.day:
        q.day, q.day_label, q.week = new.day, new.day_label, False
        if not new.time and q.now:  # "sekarang" tidak berlaku untuk hari lain; jam yang disebut tetap dipakai
            q.time, q.time_end, q.now = None, None, False
    if new.time:
        q.time, q.time_end, q.now = new.time, new.time_end, new.now
    has_own_when = new.day or new.week or new.time
    if new.course:
        q.course = new.course
    elif kind == "query" and has_own_when:
        q.course = None  # pertanyaan baru yang lengkap tidak mewarisi filter mata kuliah
    if new.bare:
        b = new.bare
        if len(b) == 4 and b.startswith("20") and int(b[2:]) in tt.angkatans:
            q.angkatan, q.angkatan_inherited = int(b[2:]), False
        elif q.mode == "room":
            if len(b) == 3:
                q.room = (None, b)
        elif q.number is not None and len(b) == 2 and int(b) in tt.angkatans and q.angkatan is None:
            q.angkatan = int(b)
        else:
            q.mode, q.number = "class", b
    return q


def understand(tt: Timetable, question: str, history: list[tuple[str, str]] | None, now: datetime) -> Query | None:
    """Gabungkan pertanyaan jadwal dengan riwayat chat. None bila pesan terakhir bukan soal jadwal."""
    texts = [q for q, _ in (history or [])][-HISTORY_TURNS:] + [question]
    ctx: Query | None = None
    for text in texts:
        if ctx is not None and ctx.mode in ("class", "lecturer") and not (ctx.day or ctx.week) and is_affirmation(text):
            ctx.week = True  # "boleh" atas tawaran "mau lihat jadwalnya? ... atau ketik seminggu"
            continue
        parsed, kind = _parse(text, tt, now)
        if kind == "query":
            ctx = parsed if ctx is None else _merge(ctx, parsed, tt, kind)
        elif kind == "fragment" and ctx is not None:
            ctx = _merge(ctx, parsed, tt, kind)
        else:
            ctx = None
    if ctx is not None and ctx.mode is None:
        ctx.mode = "class"
    if ctx is not None and ctx.mode == "room" and ctx.free and ctx.course and not (ctx.day or ctx.week):
        ctx.day, ctx.day_label = day_name(now), f"hari ini ({day_name(now)})"  # "kosong di jam matkul X"
    if ctx is not None and ctx.time and ctx.day is None and not ctx.week:  # jam tanpa hari: hari ini
        ctx.day, ctx.day_label = day_name(now), f"hari ini ({day_name(now)})"
    return ctx


# --- menyusun jawaban ---------------------------------------------------------------------------

def _when(q: "Query") -> str:
    if q.now:
        return f"Sekarang ({q.day}, {q.time})"
    span = f"{q.time}-{q.time_end}" if q.time_end else q.time
    return f"{_cap(q.day_label)} jam {span}"


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _class_label(c: ClassInfo) -> str:
    return f"kelas {c.code} (angkatan 20{c.angkatan:02d})"


def _row_for_class(r: Row) -> str:
    kind = " (praktikum)" if r.kind == "Praktikum" else ""
    lecturer = f", dosen {r.lecturer}" if r.lecturer else ""
    return f"- {r.start}-{r.end} {r.course}{kind} di {describe_room(r.room)}{lecturer}"


def _row_for_room(r: Row, with_room: bool = True) -> str:
    kind = " (praktikum)" if r.kind == "Praktikum" else ""
    who = f", kelas {r.class_code}" if r.class_code else ""
    where = f"{describe_room(r.room)}: " if with_room else ""
    return f"- {where}{r.start}-{r.end} {r.course}{kind}{who}"


def _by_time(rows) -> list[Row]:
    return sorted(rows, key=lambda r: (r.start, r.room))


def _class_list(tt: Timetable, angkatan: int | None = None) -> str:
    lines = []
    for ang in tt.angkatans:
        if angkatan is not None and ang != angkatan:
            continue
        nums = sorted((c for c in tt.classes.values() if c.angkatan == ang), key=lambda c: c.number)
        lines.append(f"- angkatan 20{ang:02d}: " + ", ".join(c.suffix for c in nums))
    return "\n".join(lines)


def _example_code(tt: Timetable) -> str:
    return max(tt.classes, key=lambda code: (len(code), code)) if tt.classes else "S1IT-KJ-23-003"


def _candidates(tt: Timetable, q: Query) -> tuple[list[ClassInfo], list[ClassInfo]]:
    """Kelas yang cocok, dan kelas lain bernomor sama bila pilihannya hanya dari penulisan nomor ("003" hanya ada
    di angkatan 2023, "03" di beberapa angkatan)."""
    n = int(q.number)
    same_number = [c for c in tt.classes.values() if c.number == n]
    literal = [c for c in same_number if len(q.number) >= 2 and c.suffix == q.number]
    if q.angkatan is not None:
        found = [c for c in tt.classes.values() if c.angkatan == q.angkatan and c.number == n]
        literal_elsewhere = len(literal) == 1 and literal[0].angkatan != q.angkatan
        if not q.angkatan_inherited or (found and not literal_elsewhere):
            return found, []
    if len(literal) == 1:
        return literal, sorted((c for c in same_number if c != literal[0]), key=lambda c: c.angkatan)
    return sorted(same_number, key=lambda c: c.angkatan), []


def _answer_class(tt: Timetable, q: Query) -> tuple[str, bool]:
    if q.number is None:
        if q.angkatan is not None and q.angkatan in tt.angkatans:
            nums = sorted((c for c in tt.classes.values() if c.angkatan == q.angkatan), key=lambda c: c.number)
            return (f"Angkatan 20{q.angkatan:02d} punya kelas {', '.join(c.suffix for c in nums)}. "
                    "Kamu kelas yang mana?"), False
        return ("Kamu kelas mana? Sebut kode kelasnya (mis. "
                f"{_example_code(tt)}), atau angkatan dan nomor kelasnya (mis. angkatan 2023 kelas 003)."), False

    found, others = _candidates(tt, q)
    if not found:
        which = f"kelas {q.number}" + (f" angkatan 20{q.angkatan:02d}" if q.angkatan is not None else "")
        return (f"Hmm, aku tidak menemukan {which} di jadwal semester ini. Kelas yang ada:\n{_class_list(tt)}\n\n"
                "Kamu kelas yang mana?"), False
    if len(found) > 1:
        options = "\n".join(f"- 20{c.angkatan:02d}: {c.code}" for c in found)
        return f"Kelas {q.number} ada di beberapa angkatan nih. Kamu angkatan berapa?\n{options}", False

    c = found[0]
    label = _class_label(c)
    rows = [r for r in tt.rows if r.class_code == c.code]
    if q.course:
        rows = [r for r in rows if r.course == q.course]
        label = f"{q.course} untuk {label}"
    if not (q.day or q.week or q.time or q.course):
        return (f"Oke, {label}. Mau lihat jadwal hari apa? Sebut aja harinya (mis. Senin, hari ini, besok), "
                "atau ketik \"seminggu\"."), False

    note = ""
    if others:
        alt = ", ".join(f"{c.code}" for c in others)
        note = f"\n\nKalau maksudmu kelas angkatan lain ({alt}), sebut angkatannya ya."

    if q.week or (q.course and not q.day):
        if not rows:
            return f"Aku tidak menemukan jadwal {label} di jadwal semester ini.{note}", True
        parts = []
        for day in DAYS:
            day_rows = _by_time(r for r in rows if r.day == day)
            if day_rows:
                parts.append(f"{day}:\n" + "\n".join(_row_for_class(r) for r in day_rows))
        return f"Jadwal {label} dalam seminggu:\n\n" + "\n\n".join(parts) + note, True

    day_rows = _by_time(r for r in rows if r.day == q.day)
    if q.time:
        ongoing = [r for r in day_rows if r.covers(q.time, q.time_end)]
        when = _when(q)
        if ongoing:
            text = f"{when}, {label} lagi ada kuliah ini:\n" + "\n".join(_row_for_class(r) for r in ongoing)
        else:
            later = [r for r in day_rows if r.start >= (q.time_end or q.time) and not r.covers(q.time, q.time_end)]
            text = f"{when}, {label} tidak sedang ada kuliah."
            if later:
                text += " Kuliah berikutnya:\n" + _row_for_class(later[0])
            else:
                text += " Setelah itu juga sudah nggak ada kuliah lagi di hari itu."
        return f"{text}{note}", True
    if not day_rows:
        days = [d for d in DAYS if any(r.day == d for r in rows)]
        text = f"{_cap(q.day_label)}, {label} nggak ada jadwal kuliah."
        if days:
            text += f" Kuliahnya ada di hari {', '.join(days)}."
        return f"{text}{note}", True
    count = f"{len(day_rows)} kuliah" if len(day_rows) > 1 else "satu kuliah"
    return (f"{_cap(q.day_label)}, {label} ada {count}:\n" + "\n".join(_row_for_class(r) for r in day_rows)
            + note), True


def _answer_room(tt: Timetable, q: Query) -> tuple[str, bool]:
    rooms = list(tt.rooms)
    scope = "ruang"
    if q.room is not None:
        building, num = q.room
        rooms = [r for r in tt.rooms if room_number(r) == num and (building is None or r.split(".")[0] == building)]
        if not rooms:
            return (f"Ruang {num} tidak ada di jadwal semester ini. Ruang yang dipakai kuliah: "
                    f"{', '.join(tt.rooms)}."), False
        if q.where and not q.time:  # "ruang 403 di mana?": lokasi, tanpa perlu hari
            return "\n".join(describe_location(r) for r in rooms), False
        if len(rooms) > 1:
            return f"Ada beberapa ruang bernomor {num}: {', '.join(rooms)}. Yang mana maksudmu?", False
        scope = f"ruang {describe_room(rooms[0])}"
    elif q.floor is not None:
        rooms = [r for r in tt.rooms if room_number(r).startswith(str(q.floor))]
        if not rooms:
            return f"Tidak ada ruang kuliah di lantai {q.floor} pada jadwal semester ini.", False
        scope = f"ruang di lantai {q.floor}"

    if q.free and not q.time and q.course and q.day:
        course_rows = [r for r in tt.rows if r.course == q.course and r.day == q.day]
        if q.number is not None:  # kelas penanya dari percakapan sebelumnya, bila ada
            found, _ = _candidates(tt, q)
            if len(found) == 1:
                course_rows = [r for r in course_rows if r.class_code == found[0].code] or course_rows
        spans = sorted({(r.start, r.end) for r in course_rows})
        if not spans:
            return f"{_cap(q.day_label)} nggak ada kuliah {q.course} di jadwal. Mau cek ruang kosong jam berapa?", False
        if len(spans) > 1:
            listed = ", ".join(f"{a}-{b}" for a, b in spans)
            return f"{q.course} {q.day_label} ada di beberapa jam ({listed}). Mau cek yang jam berapa?", False
        q = replace(q, time=spans[0][0], time_end=spans[0][1])
    if not (q.day or q.week):
        return ("Mau dicek hari apa? Contoh: \"sekarang\", \"hari ini jam 10.30\", atau \"Senin\"."), False
    if q.free and not q.time:
        return "Mau cek ruang kosong jam berapa? Contoh: \"jam 10.30\" atau \"sekarang\".", False

    in_scope = [r for r in tt.rows if r.room in rooms]
    single = len(rooms) == 1
    if q.week:
        if not single:
            return "Mau dicek hari apa? Untuk seminggu penuh, sebut satu ruangnya ya (mis. ruang 404).", False
        parts = []
        for day in DAYS:
            day_rows = _by_time(r for r in in_scope if r.day == day)
            if day_rows:
                parts.append(f"{day}:\n" + "\n".join(_row_for_room(r, with_room=False) for r in day_rows))
        return f"Pemakaian {scope} dalam seminggu:\n\n" + "\n\n".join(parts), True

    day_rows = [r for r in in_scope if r.day == q.day]
    if q.time:
        when = _when(q)
        used = sorted((r for r in day_rows if r.covers(q.time, q.time_end)), key=lambda r: r.room)
        if q.free:
            free = [r for r in rooms if r not in {u.room for u in used}]
            if not free:
                return f"{when}, semua {scope} sedang dipakai.", True
            return (f"{when}, {scope} yang kosong menurut jadwal:\n" + "\n".join(f"- {describe_room(r)}" for r in free)
                    + "\n\nTapi ini cuma dari jadwal kuliah ya, jadi tetap cek langsung di lokasi."), True
        if not used:
            return f"{when}, {scope} tidak sedang dipakai kuliah menurut jadwal.", True
        return f"{when}, {scope} yang sedang dipakai kuliah:\n" + "\n".join(_row_for_room(r) for r in used), True
    if not day_rows:
        return f"{_cap(q.day_label)}, {scope} tidak dipakai kuliah menurut jadwal.", True
    if single:
        lines = [_row_for_room(r, with_room=False) for r in _by_time(day_rows)]
        return f"Pemakaian {scope} {q.day_label}:\n" + "\n".join(lines), True
    lines = []
    for room in rooms:
        slots = [f"{r.start}-{r.end}" for r in _by_time(x for x in day_rows if x.room == room)]
        if slots:
            lines.append(f"- {describe_room(room)}: {', '.join(slots)}")
    return (f"{_cap(q.day_label)}, ini {scope} yang dipakai kuliah:\n" + "\n".join(lines)
            + "\n\nMau tahu kelas apa yang ada di satu ruang? Sebut ruangnya, mis. \"ruang 404\"."), True


def _lecturer_line(r: Row) -> str:
    kind = " (praktikum)" if r.kind == "Praktikum" else ""
    cls = f", kelas {r.class_code}" if r.class_code else ""
    return f"- {r.start}-{r.end} {r.course}{kind}{cls} di {describe_room(r.room)}"


def _lecturer_section(tt: Timetable, code: str, q: Query) -> str:
    """Bagian jawaban untuk satu dosen, tanpa kalimat penutup."""
    name = tt.lecturers.get(code, "")
    who = f"{name} (kode {code})" if name else f"dosen dengan kode {code}"
    rows = [r for r in tt.rows if lecturer_code(r) == code]
    intro = (f"Dosen dengan kode {code} adalah {name.rstrip('.')}." if name
             else f"Nama dosen dengan kode {code} tidak tercantum di dokumen jadwal. Untuk nama lengkapnya, "
                  "tanyakan ke Prodi ya.")
    if not rows:
        return f"{intro} Beliau tidak tercatat mengajar di jadwal semester ini."
    if q.week:
        parts = []
        for day in DAYS:
            day_rows = _by_time(r for r in rows if r.day == day)
            if day_rows:
                parts.append(f"{day}:\n" + "\n".join(_lecturer_line(r) for r in day_rows))
        return f"Jadwal mengajar {who} dalam seminggu:\n\n" + "\n\n".join(parts)
    if q.day:
        day_rows = _by_time(r for r in rows if r.day == q.day)
        if q.time:
            when = _when(q)
            ongoing = [r for r in day_rows if r.covers(q.time, q.time_end)]
            if ongoing:
                return f"{when}, {who} sedang mengajar:\n" + "\n".join(_lecturer_line(r) for r in ongoing)
            text = f"{when}, {who} tidak sedang mengajar menurut jadwal."
            later = [r for r in day_rows if r.start >= (q.time_end or q.time) and not r.covers(q.time, q.time_end)]
            if later:
                text += "\nJadwal berikutnya di hari itu:\n" + _lecturer_line(later[0])
            return text
        if not day_rows:
            days = [d for d in DAYS if any(r.day == d for r in rows)]
            return (f"{_cap(q.day_label)}, {who} tidak ada jadwal mengajar. "
                    f"Jadwal mengajarnya ada di hari {', '.join(days)}.")
        return f"Jadwal mengajar {who} {q.day_label}:\n" + "\n".join(_lecturer_line(r) for r in day_rows)

    by_course: dict[tuple[str, str], list[str]] = {}
    for r in _by_time(rows):
        classes = by_course.setdefault((r.course, r.kind), [])
        if r.class_code and r.class_code not in classes:
            classes.append(r.class_code)
    courses = "\n".join(
        f"- {course}{' (praktikum)' if kind == 'Praktikum' else ''}" + (f": {', '.join(sorted(cls))}" if cls else "")
        for (course, kind), cls in by_course.items())
    return f"{intro}\nSemester ini beliau mengajar:\n{courses}"


def _answer_lecturer(tt: Timetable, q: Query) -> tuple[str, bool]:
    sections = [_lecturer_section(tt, code, q) for code in q.lecturer]
    body = "\n\n".join(sections)
    if q.day or q.week:
        return body, True
    ask = "Mau lihat jadwal mengajarnya juga? Sebut aja harinya, atau ketik \"seminggu\"."
    return f"{body}\n\n{ask}", True


_RECALL_RE = re.compile(
    r"(?:\b(?:tadi|barusan|sebelumnya)\b.*\bkelas\b|\bkelas\s*(?:ku|aku|saya)\b|"
    r"\b(?:aku|saya)\s+(?:tuh\s+|itu\s+)?(?:di\s+)?kelas\b).*\b(?:berapa|apa|mana)\b")


def _recall_class(tt: Timetable, question: str, history: list[tuple[str, str]] | None,
                  now: datetime) -> str | None:
    """Jawaban untuk "tadi aku kelas berapa?" dari pesan-pesan sebelumnya, atau None bila bukan pertanyaan itu."""
    t = " ".join(question.casefold().split())
    if not _RECALL_RE.search(t) or _parse(question, tt, now)[0].number is not None:
        return None
    for past, _ in reversed((history or [])[-HISTORY_TURNS:]):
        parsed, _kind = _parse(past, tt, now)
        if parsed.number is None:
            continue
        found, _others = _candidates(tt, parsed)
        if len(found) == 1:
            return f"Tadi kamu bilang kelas {found[0].code} (angkatan 20{found[0].angkatan:02d})."
        if found:
            return (f"Tadi kamu menyebut kelas {parsed.number}, tapi belum menyebut angkatannya: "
                    + ", ".join(c.code for c in found) + ". Kamu angkatan berapa?")
    return "Kamu belum menyebut kelasmu di percakapan ini. Kamu kelas mana? (mis. angkatan 2023 kelas 003)"


_NUANCE_RE = re.compile(
    r"\b(bukannya|bukan|maksud(?:ku|nya|aku|saya)?|salah|keliru|kok|loh|lho|hah|beda(?:nya)?|yakin|serius|"
    r"kenapa|gimana sih|aneh|bingung)\b")


def is_nuanced(question: str) -> bool:
    """Pesan yang mengoreksi atau mempertanyakan jawaban ("bukannya itu kelas 03?"). Fakta tetap dari jadwal, tapi
    tanggapannya perlu dirangkai LLM supaya nyambung dengan maksud pengguna."""
    return bool(_NUANCE_RE.search(" ".join(question.casefold().split())))


def schedule_facts(tt: Timetable, question: str, history: list[tuple[str, str]] | None, now: datetime) -> str:
    """Fakta pendukung untuk tanggapan bernuansa: semua kelas bernomor sama (beda angkatan, beda penulisan) beserta
    jadwalnya di hari yang dibicarakan, supaya LLM bisa menjelaskan salah paham tanpa mengarang."""
    q = understand(tt, question, history, now)
    if q is None or q.number is None:
        return ""
    n = int(q.number)
    same = sorted((c for c in tt.classes.values() if c.number == n), key=lambda c: c.angkatan)
    lines = ["Kelas bernomor " + str(n) + ": " + ", ".join(
        f"{c.code} (angkatan 20{c.angkatan:02d}, nomornya ditulis {c.suffix})" for c in same)]
    if q.day and not q.week:
        for c in same:
            rows = _by_time(r for r in tt.rows if r.class_code == c.code and r.day == q.day)
            sched = "; ".join(f"{r.start}-{r.end} {r.course} di {r.room}" for r in rows) or "tidak ada kuliah"
            lines.append(f"Jadwal {c.code} {q.day_label}: {sched}")
    return "\n".join(lines)


def answer_schedule(tt: Timetable, question: str, history: list[tuple[str, str]] | None,
                    now: datetime) -> tuple[str, bool] | None:
    """(jawaban, sertakan dokumen jadwal sebagai sumber), atau None bila bukan pertanyaan jadwal."""
    recalled = _recall_class(tt, question, history, now)
    if recalled:
        return recalled, False
    q = understand(tt, question, history, now)
    if q is None:
        return None
    if q.mode == "lecturer":
        return _answer_lecturer(tt, q)
    return _answer_room(tt, q) if q.mode == "room" else _answer_class(tt, q)
