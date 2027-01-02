#!/usr/bin/env python3
"""Build data/students.json from the master student spreadsheet
("MAIN_ОБЩИЙ_1,2,3 БАТЧ_ВСЕХ_УЧЕНИКОВ_SL + ON").

The master sheet contains private data (parent/student phones, IIN, personal emails,
internal notes). Only the fields the public page needs are copied:
name, SL day, time slot, coach, ex-coach, stage and the student's @tumo.world email.

Input: the workbook as .xlsx (all schedule tabs) or a CSV export of a single tab.
  - xlsx: every tab named like "ПН ЧТ 1030" / "ВТ ПТ 1630" is read; the tab name gives the time slot.
    Onboarding stream tabs ("4 поток", see --streams) are read too: name from «ФИО ребенка»,
    days and slot from «Расписание», coach from «Коуч», room from «Зона обучения», stage «Онбординг».
  - csv:  the time slot is taken from "Новое расписание" or "Расписание".

Status of a student (row colour = fill of the «ФИО» cell; .xlsx only, a CSV has no colours):
  - RED row -> "inactive": the student left. The site shows only the name and «Если вы
    хотите продолжить обучение в TUMO, свяжитесь с нами через WhatsApp».
  - DARK PURPLE row (#9900FF, #674EA7, #351C75...) -> "waitlist": the account is suspended
    for now. The site shows only the name and «Сейчас ваш аккаунт приостановлен…».
    Light purples (#B4A7D6, #D9D2E9) are room groups in the "N поток" tabs, not a status.
  - Notes/status columns («Причина ухода», «Ушел к коучу», unlabelled note columns...):
    "отказ", "отчислен", "ignore", "self initiated", "не может/не сможет посещать" ->
    "inactive"; "приостановлено", "suspend", or a waitlist for a later period ("ЛИСТ
    ОЖИДАНИЯ 2027", "лист ожидания лето/январь/ноябрь", "на след./новый поток", "после НГ")
    -> "waitlist".
    Active: "лист ожидания", "лист ожидания (хочет пн/чт 16:30)", "хочет на 16:30"... — the
    student attends now and only wants another slot.
  Inactive/waitlist rows keep only the name (no schedule, coach or email).

Workshops (optional): a separate workshop sheet (--workshops, e.g. «Workshops 26.10») and/or
  a «Воркшопы…» tab in the master sheet. Columns (header row, any order):
    ФИО ученика | Почта TUMO (optional) | Воркшоп | Кабинет / Зона | Коуч | Дни и время |
    Дата начала | Дата окончания | Дата изменения
  One row per student per workshop (current and next). Matched to students by full name
  (TUMO email wins when given). The card shows «Текущий / Следующий воркшоп» and alerts for a
  new workshop starting soon or a recent change. No rows = no workshop on the cards.
  The «Расписание» column is not checked: "(лист ожидания)" there is the slot the family
  first asked for, not the student's current status.

Usage:
  python3 tools/sheet_to_students.py master.xlsx            # write data/students.json if changed
  python3 tools/sheet_to_students.py export.csv --dry-run   # only print the summary
Run automatically by .github/workflows/sync-students.yml.
"""
import argparse
import csv
import functools
import io
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sync_schedule import (  # noqa: E402
    CYR_TO_LATIN_COACH, DAYS_OK, STUDENTS_JSON, clean_ws, load_student_data, norm, proper_case,
    save_student_data,
)

STAGE = "Самообучение"
ONBOARDING_STAGE = "Онбординг"
STREAM_TAB_RE = re.compile(r"^(\d+)\s*поток(?:$|\s·)", re.I)  # «4 поток», or «6 поток · ПНЧТ 1030» (--stream-file)
NO_SEATS_RE = re.compile(r"нет\s+мест", re.I)  # «НЕТ МЕСТ - ЛИСТ ОЖИДАНИЯ» in an onboarding «Коуч»
DEFAULT_STREAMS = ("4", "5")  # onboarding stream tabs to include, by number
SLOT_BY_HOUR = {"10": "10:30-12:30", "14": "14:30-16:30", "16": "16:30-18:30"}
TAB_RE = re.compile(r"^(ПН\s*ЧТ|ВТ\s*ПТ)\s*(\d{2})\d{2}$", re.I)
DAYS_BY_PAIR = {"пнчт": {"Понедельник", "Четверг"}, "втпт": {"Вторник", "Пятница"}}
TUMO_EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@tumo\.world$")

# Notes/status columns checked for INACTIVE_RE (prefix match), plus columns with an empty header.
NOTE_HEADERS = ("причина ухода", "ушел к коучу", "ушёл к коучу", "статус", "примечан", "коммент", "status", "notes")
_LATER = r"(?:20[2-3]\d|лет|зим|весн|осен|январ|феврал|март|ноябр|декабр|след|нов\w*\s+поток)"
DROPPED_RE = re.compile(
    r"ignore|self[\s-]*initiated|отчисл|отказ|не\s+(?:может|сможет|будет)\s+посещать", re.I)
PAUSED_RE = re.compile(
    r"приостанов|suspend"
    r"|(?:лист\w*\s+ожидани\w*|waitlist|\bwl\b).*?" + _LATER +
    r"|(?:след\w*|нов\w*)\s+поток|после\s+нг",
    re.I,
)
INACTIVE_RE = re.compile(DROPPED_RE.pattern + "|" + PAUSED_RE.pattern, re.I)  # any non-active note
INACTIVE, WAITLIST = "inactive", "waitlist"
NOSEATS = "noseats"  # «НЕТ МЕСТ - ЛИСТ ОЖИДАНИЯ»: on the waiting list for a seat (card: «Вы в листе ожидания»)
STATUS_RANK = {"": 0, WAITLIST: 1, NOSEATS: 1, INACTIVE: 2}  # a student in several rows: the most active wins


def note_status(text):
    if DROPPED_RE.search(text):
        return INACTIVE
    if NO_SEATS_RE.search(text):
        return NOSEATS
    if PAUSED_RE.search(text):
        return WAITLIST
    return ""


def is_red(color):
    """openpyxl Color -> True for red highlights (#FF0000, #E06666, #CC0000...), not for orange,
    magenta, pink or yellow. Theme colours can't be resolved without the theme and count as not red."""
    if color is None:
        return False
    rgb = None
    if color.type == "rgb" and isinstance(color.rgb, str):
        rgb = color.rgb[-6:]
    elif color.type == "indexed" and color.indexed is not None:
        from openpyxl.styles.colors import COLOR_INDEX

        if 0 <= color.indexed < len(COLOR_INDEX):
            rgb = COLOR_INDEX[color.indexed][-6:]
    if not rgb or not re.fullmatch(r"[0-9A-Fa-f]{6}", rgb):
        return False
    r, g, b = (int(rgb[i:i + 2], 16) for i in (0, 2, 4))
    return r >= 200 and g <= 115 and b <= 115 and r - max(g, b) >= 90


def _rgb(color):
    if color is None:
        return None
    rgb = None
    if color.type == "rgb" and isinstance(color.rgb, str):
        rgb = color.rgb[-6:]
    elif color.type == "indexed" and color.indexed is not None:
        from openpyxl.styles.colors import COLOR_INDEX

        if 0 <= color.indexed < len(COLOR_INDEX):
            rgb = COLOR_INDEX[color.indexed][-6:]
    if not rgb or not re.fullmatch(r"[0-9A-Fa-f]{6}", rgb):
        return None
    return tuple(int(rgb[i:i + 2], 16) for i in (0, 2, 4))


def is_dark_purple(color):
    """#9900FF (Sheets "purple"), #674EA7 / #351C75 ("dark purple 1/2") -> True. Light purples
    (#B4A7D6, #D9D2E9: room groups), magenta (#FF00FF) and blues -> False."""
    import colorsys

    rgb = _rgb(color)
    if rgb is None:
        return False
    h, l, s = colorsys.rgb_to_hls(*(v / 255 for v in rgb))
    return 0.70 <= h <= 0.80 and s >= 0.35 and l <= 0.55


def _fill_colors(cell):
    fill = getattr(cell, "fill", None)
    if fill is None or fill.fill_type in (None, "none"):
        return ()
    return (fill.fgColor, fill.start_color)


def red_fill(cell):
    return any(is_red(c) for c in _fill_colors(cell))


def fill_status(cell):
    colors = _fill_colors(cell)
    if any(is_red(c) for c in colors):
        return INACTIVE
    if any(is_dark_purple(c) for c in colors):
        return WAITLIST
    return ""


# Column header (lowercased, prefix match) -> field. Anything else in the sheet is ignored.
HEADERS = {
    "фио ученика": "name",
    "фио ребенка": "name",
    "фио ребёнка": "name",
    "день sl": "day",
    "новый коуч sl": "coach",
    "новый коуч": "coach",
    # «4 поток»: the onboarding coach, «Eх-Коуч OB» (the «E» may be Latin or Cyrillic)
    "eх-коуч": "ex", "ех-коуч": "ex", "ex-коуч": "ex", "ex коуч": "ex", "ех коуч": "ex",
    "коуч": "coach",
    "ex-coach": "ex",
    "почта tumo": "email",
    "почта тумо": "email",
    "зона обучения": "room",
    "новое расписание": "new_schedule",
    "расписание": "schedule",
}


# Latin letters that look like Cyrillic ones, typed by mistake inside Cyrillic names
# ("Tөлеуғазы" with a Latin T, "Iңкар" with a Latin I). Fixed only in words that mix both scripts,
# so Latin names ("Agayeva Zakhirat") stay as they are.
LATIN_TO_CYRILLIC = str.maketrans("ABCEHIKMOPTXYabceikmopxy", "АВСЕНІКМОРТХУавсеікморху")
CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")


def fix_mixed_script(name):
    return " ".join(w.translate(LATIN_TO_CYRILLIC) if CYRILLIC_RE.search(w) else w for w in name.split(" "))


def slot_from_text(text):
    m = re.search(r"(\d{1,2})[:.]\d{2}", str(text or ""))
    return SLOT_BY_HOUR.get(m.group(1).zfill(2)) if m else None


# «Almas Support if needed», «Nazym Support must»: that person only supports, the coach doesn't change
SUPPORT_ONLY_RE = re.compile(r"\bsupport\b", re.I)


def canon_coach(raw):
    # «Almas Support if needed», «Nazym Support must»: the support note is internal, the coach is the name
    s = re.sub(r"\s+support\b.*$", "", clean_ws(raw), flags=re.I)
    return CYR_TO_LATIN_COACH.get(s.lower(), proper_case(s)) if s else ""


def map_header(row):
    cols = {}
    squash = lambda t: re.sub(r"[\s\-]+", "", t)  # «НовыйКоуч», «Ex- Коуч»: spaces and hyphens don't matter
    for i, cell in enumerate(row):
        h = squash(clean_ws(cell).lower())
        for prefix, field in HEADERS.items():
            if h.startswith(squash(prefix)) and field not in cols:
                cols[field] = i
                break
    return cols


WORKSHOP_TAB_RE = re.compile(r"^\s*(воркшоп|workshop)", re.I)
# Header (lowercased) -> field; the longest matching prefix wins («дата начала» before «дата»).
WORKSHOP_HEADERS = {
    "фио": "name", "ученик": "name", "name": "name", "student": "name",
    "почта tumo": "email", "почта тумо": "email", "email": "email",
    "воркшоп": "workshop", "название": "workshop", "workshop": "workshop", "направление": "workshop", "тема": "workshop",
    "кабинет": "room", "зона": "room", "аудитория": "room", "room": "room",
    # the workshop leader (older sheets call the column «Коуч»)
    "лидер": "leader", "воркшоп лидер": "leader", "workshop leader": "leader", "leader": "leader",
    "коуч": "leader", "ведущий": "leader", "тренер": "leader", "coach": "leader", "workshop coach": "leader",
    "дни и время": "time", "расписание": "time", "время": "time", "дни": "time", "schedule": "time", "time": "time",
    "дата начала": "start", "начало": "start", "с даты": "start", "start": "start",
    "дата окончания": "end", "окончание": "end", "конец": "end", "по дату": "end", "end": "end",
    "дата изменения": "changed", "изменено": "changed", "изменен": "changed", "changed": "changed", "updated": "changed",
}
WORKSHOP_FIELDS = ["title", "room", "leader", "time", "start", "end", "changed"]  # one workshop in students.json


def _iso_date(value):
    """Cell value -> "YYYY-MM-DD" ("" if not a date). Accepts dates and dd.mm.yyyy / dd.mm text."""
    import datetime

    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.strftime("%Y-%m-%d")
    m = re.search(r"(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?", str(value or ""))
    if not m:
        return ""
    year = int(m.group(3)) if m.group(3) else datetime.date.today().year
    year += 2000 if year < 100 else 0
    try:
        return datetime.date(year, int(m.group(2)), int(m.group(1))).isoformat()
    except ValueError:
        return ""


def _workshop_columns(header):
    cols = {}
    for i, cell in enumerate(header):
        h = clean_ws(cell).lower()
        hits = [p for p in WORKSHOP_HEADERS if h.startswith(p)]
        if hits:
            field = WORKSHOP_HEADERS[max(hits, key=len)]
            cols.setdefault(field, i)
    return cols


def read_workshop_rows(raw, tab_re=None):
    """xlsx bytes -> [{name, email, title, room, leader, time, start, end, changed}].

    Reads every tab whose header has a «Воркшоп» column and a «ФИО ученика» (or «Почта TUMO»)
    column; tab_re limits the tabs (the master sheet: only «Воркшопы…» tabs). Other columns
    (phones, notes...) are ignored. [] for CSV input or when nothing matches."""
    if raw[:2] != b"PK":
        return []
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    out = []
    for ws in wb.worksheets:
        if tab_re is not None and not tab_re.match(ws.title):
            continue
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue
        cols = _workshop_columns(rows[0])
        if "workshop" not in cols or not ({"name", "email"} & set(cols)):
            continue
        for line_no, r in enumerate(rows[1:], start=2):
            get = lambda f: r[cols[f]] if f in cols and cols[f] < len(r) else None  # noqa: E731
            title = clean_ws(get("workshop"))
            if not title:
                continue
            out.append({
                "where": f"[{ws.title}:{line_no}]",
                "name": proper_case(fix_mixed_script(clean_ws(get("name")))),
                "email": clean_ws(get("email")).lower(),
                "title": title, "room": clean_ws(get("room")),
                "leader": canon_coach(get("leader")), "time": clean_ws(get("time")),
                "start": _iso_date(get("start")), "end": _iso_date(get("end")), "changed": _iso_date(get("changed")),
            })
    return out


def attach_workshops(students, workshop_rows):
    """Add each workshop row to its student's workshop list (field 9), sorted by start date.

    The full name is the key (Kazakh/Russian letters, case and word order don't matter); a
    TUMO email, when given, wins; a name without the patronymic matches if only one student
    fits. Inactive / waitlist students get nothing. Returns the rows that matched no student."""
    active = [s for s in students if not s[8]]
    by_email = {s[6]: s for s in active if s[6]}
    # a student found by their own email can't also be claimed by the name in another email
    claimed = {id(by_email[w["email"]]): w["email"] for w in workshop_rows if w.get("email") in by_email}

    def name_match(w, parts=None):
        other = match_by_email_name(w["email"], w.get("coach", ""), active, parts)
        if other is None or claimed.get(id(other), w["email"]) != w["email"]:
            return None
        coach = w.get("coach", "")
        if other[6] and other[6] != w["email"] and coach and other[3] and \
                _latin_key(coach.split()[0]) != _latin_key(other[3].split()[0]):
            return None  # has another email in the master sheet and another coach: someone else
        return other
    by_name = {}
    for s in active:
        by_name.setdefault(norm(s[0]), []).append(s)
    tokens = [(frozenset(norm(s[0]).split()), s) for s in active]
    unmatched = []
    for w in workshop_rows:
        s = by_email.get(w["email"]) if w["email"] else None
        if w["email"] and not w["name"]:  # the platform export: email only
            parts = _email_parts(w["email"])
            if s is None or (parts and not _email_fits(parts, s[0])):
                # not in the master sheet, or the master sheet has this email on someone else
                other = name_match(w)
                if other is not None and other is not s:
                    if s is not None:
                        w["note"] = f"почта {w['email']} в главной таблице записана у «{s[0]}», взят «{other[0]}»"
                    s = other
                elif s is not None:
                    w["note"] = f"почта {w['email']} не похожа на имя «{s[0]}» — проверьте почту в главной таблице"
            if s is None and w.get("latin_name"):  # «Upcoming» also has the name in Latin
                s = name_match(w, [p for p in re.split(r"[\s\-]+", w["latin_name"].lower()) if p])
        elif not w["email"] and not w["name"] and w.get("latin_name"):  # «Декабрь по группам» without a username
            s = name_match(w, [p for p in re.split(r"[\s\-]+", w["latin_name"].lower()) if p])
        if s is None and w["name"]:
            same = by_name.get(norm(w["name"]), [])
            if len(same) == 1:
                s = same[0]
            elif not same:
                want = frozenset(norm(w["name"]).split())
                fits = [st for tk, st in tokens if len(want) >= 2 and want <= tk]
                s = fits[0] if len(fits) == 1 else None
        if s is None:
            unmatched.append(w)
            continue
        w["student"] = s[0]
        entry = [w[f] for f in WORKSHOP_FIELDS] + ([w["activities"]] if w.get("activities") else [])
        if entry not in s[9]:
            s[9].append(entry)
            s[9].sort(key=lambda e: (e[4] or "9999", e[0]))
    return unmatched


# ---- the TUMO platform's workshop export («Лист3»): the one source of truth when present ----
# Columns: Location | Year | Month | StartDate | Workshop | WorkshopSchedule | StudentSchedule | AppliedStatus |
# TumoEmail | TumoID | Attendance | PassStatus | Star | WithdrawDate | Comment | CoachName. One row per student.
# It has no room, leader or Russian title: those come per workshop from the «Кабинеты и лидеры» tab
# (Workshop | На карточке | Кабинет / Зона | Workshop Leader).
EXPORT_DAYS = {"monday": ("Пн", "Чт"), "thursday": ("Пн", "Чт"), "tuesday": ("Вт", "Пт"), "friday": ("Вт", "Пт"),
               "wednesday": ("Ср",), "saturday": ("Сб",)}
MONTHS_EN = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _export_date(value):
    """"Oct 27, 2026" (or a date cell) -> datetime.date, None if not a date."""
    import datetime

    if isinstance(value, (datetime.date, datetime.datetime)):
        return value if not isinstance(value, datetime.datetime) else value.date()
    m = re.match(r"\s*([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})", str(value or ""))
    if not m or m.group(1).lower() not in MONTHS_EN:
        return None
    return datetime.date(int(m.group(3)), MONTHS_EN[m.group(1).lower()], int(m.group(2)))


def _export_time(schedule):
    """"Tuesday 14:30" -> "Вт, Пт 14:30–16:30" (TUMO pairs Mon/Thu and Tue/Fri; a session is 2 hours)."""
    m = re.match(r"\s*([A-Za-z]+)\s+(\d{1,2}):(\d{2})", str(schedule or ""))
    if not m or m.group(1).lower() not in EXPORT_DAYS:
        return clean_ws(schedule)
    h, mm = int(m.group(2)), m.group(3)
    return f"{', '.join(EXPORT_DAYS[m.group(1).lower()])} {h:02d}:{mm}–{h + 2:02d}:{mm}"


def _header_index(header):
    return {clean_ws(c).lower(): i for i, c in enumerate(header) if clean_ws(c)}


def read_platform_export(raw, today=None):
    """xlsx bytes -> (rows, info) from every platform export tab («Лист3», «Записи 23.11»…) and the
    «Кабинеты и лидеры» tab.

    rows: [{where, email, coach, title, room, leader, time, start, end, changed, name, key, next}] for
    every student who hasn't withdrawn; title/room/leader come from the info tab (title falls back to
    the export's English name `key`). next = the workshop starts after `today` (an enrollment for the
    next cycle, e.g. the 23.11 report). The period ends on the Sunday of the 4th week (26.10 -> 22.11).
    info: {export workshop name: (title, room, leader)}. ([], {}) when there is no export tab."""
    import datetime

    if raw[:2] != b"PK":
        return [], {}
    import openpyxl

    today = today or datetime.date.today()
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    exports, info = [], {}
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue
        h = _header_index(rows[0])
        if {"tumoemail", "workshop", "workshopschedule"} <= set(h):
            exports.append((ws.title, h, rows[1:]))
        elif "workshop" in h and any(k.startswith("кабинет") for k in h):
            room_col = next(i for k, i in h.items() if k.startswith("кабинет"))
            lead_col = next((i for k, i in h.items() if "leader" in k or "лидер" in k), None)
            title_col = next((i for k, i in h.items() if k.startswith("на карточке")), None)
            for r in rows[1:]:
                key = clean_ws(r[h["workshop"]] if h["workshop"] < len(r) else "")
                cell = lambda i: clean_ws(r[i]) if i is not None and i < len(r) else ""  # noqa: E731
                if key:
                    info[key.lower()] = (cell(title_col) or key, cell(room_col), canon_coach(cell(lead_col)))
    out = []
    for tab, h, body in exports:
        out += _export_rows(tab, h, body, info, today)
    return out, info


def _export_rows(tab, h, body, info, today):
    import datetime

    col = lambda r, k: r[h[k]] if k in h and h[k] < len(r) else None  # noqa: E731
    out = []
    for line_no, r in enumerate(body, start=2):
        email = clean_ws(col(r, "tumoemail")).lower()
        if not email:
            continue
        withdrawn = clean_ws(col(r, "passstatus")).lower() == "withdrawn" or clean_ws(col(r, "withdrawdate")).lower() not in ("", "null")
        if withdrawn or clean_ws(col(r, "appliedstatus")).lower() not in ("", "approved"):
            continue
        name = clean_ws(col(r, "workshop"))
        start = _export_date(col(r, "startdate"))
        title, room, leader = info.get(name.lower(), (name, "", ""))
        end = start - datetime.timedelta(days=start.weekday()) + datetime.timedelta(days=27) if start else None
        out.append({"where": f"[{tab}:{line_no}]", "name": "", "email": email,
                    "coach": clean_ws(col(r, "coachname")), "title": title, "room": room, "leader": leader,
                    "time": _export_time(col(r, "workshopschedule")),
                    "start": start.isoformat() if start else "", "end": end.isoformat() if end else "", "changed": "",
                    "key": name.lower(), "next": bool(start and start > today)})
    return out


# «Upcoming»: the platform's plan of future workshops, one row per student per prerequisite activity:
# Full Name | Schedule | Workshop | Start Date | Activity | Activity Status | Reject Count |
# Last Submission Date | Tumo Email | Link. Only the next cycle is kept: workshops starting in the week
# of the earliest start date after `today` (e.g. 23–24.11), with their activities [[activity, status]];
# later ones (January…) are left out. The link is never published.
def read_upcoming(raw, info, today=None, enrolled=None):
    """-> the next workshop per student. With enrolled (the export rows of the next cycle, e.g. the
    23.11 report) those are the next workshops and «Upcoming» only adds each one's activities (same
    student, same workshop); without them, «Upcoming»'s plan for the next cycle is used."""
    import datetime

    if raw[:2] != b"PK":
        return []
    import openpyxl

    today = today or datetime.date.today()
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    plans = {}  # email -> {(workshop, start): {...}}
    for ws in wb.worksheets:
        it = ws.iter_rows(values_only=True)
        h = _header_index(next(it, ()) or ())
        if not {"tumo email", "workshop", "start date", "activity", "activity status"} <= set(h):
            continue
        col = lambda r, k: r[h[k]] if k in h and h[k] < len(r) else None  # noqa: E731
        for line_no, r in enumerate(it, start=2):
            email = clean_ws(col(r, "tumo email")).lower()
            name = clean_ws(col(r, "workshop"))
            start = _export_date(col(r, "start date"))
            if not email or not name or not start or start <= today:
                continue
            key = (name, start)
            p = plans.setdefault(email, {}).setdefault(key, {
                "where": f"[{ws.title}:{line_no}]", "email": email, "name": "",
                "latin_name": clean_ws(col(r, "full name")), "schedule": clean_ws(col(r, "schedule")), "acts": []})
            act = clean_ws(col(r, "activity"))
            if act:
                status = clean_ws(col(r, "activity status"))
                p["acts"].append([act, "" if status.lower() == "null" else status])
    if enrolled:
        acts = {(email, name.lower()): p["acts"] for email, by_ws in plans.items() for (name, _), p in by_ws.items()}
        return [dict(w, activities=sorted(acts.get((w["email"], w["key"]), []))) for w in enrolled]
    starts = [start for by_ws in plans.values() for _, start in by_ws]
    if not starts:
        return []
    first = min(starts)
    cycle_end = first - datetime.timedelta(days=first.weekday()) + datetime.timedelta(days=6)  # that week's Sunday
    out = []
    for email, by_ws in plans.items():
        (name, start), p = min(by_ws.items(), key=lambda kv: kv[0][1])
        if start > cycle_end:
            continue  # the student's next workshop is in a later cycle
        title, room, leader = info.get(name.lower(), (name, "", ""))
        end = start - datetime.timedelta(days=start.weekday()) + datetime.timedelta(days=27)
        out.append({"where": p["where"], "name": "", "latin_name": p["latin_name"], "email": email, "coach": "",
                    "title": title, "room": room, "leader": leader, "time": _export_time(p["schedule"]),
                    "start": start.isoformat(), "end": end.isoformat(), "changed": "",
                    "activities": sorted(p["acts"])})
    return out


# «Декабрь по группам»: the next cycle's groups as checked against the platform, one table per workshop
# and slot. A workshop title row (e.g. «3D Modeling II» | «Пн/Чт 10:30»), then «ФИО | Username | Ссылка (360) |
# Коуч | Можно убрать / куда | Пререквизиты | Остаётся» and one student per row; tables sit side by side
# (7 columns each). Candidates («перевести сюда…») and closing groups are not enrolled; a student on any
# workshop's waiting list gets no upcoming workshop at all.
# The period is in the tab's first cell: «Декабрь (23.11–20.12)…» (Пн/Чт start on 23.11, Вт/Пт a day later).
DECEMBER_TAB_RE = re.compile(r"по\s*группам", re.I)
SLOT_RE = re.compile(r"^(Пн/Чт|Вт/Пт)\s+(\d{1,2}):(\d{2})")
# waiting list = anyone being moved («перевести сюда (добавить в …)», «перевести на …», «to be moved», «waiting list»)
WAITLIST_RE = re.compile(r"waiting\s*list|лист\s+ожидания|to\s+be\s+moved|перевести", re.I)
NOT_ENROLLED_RE = re.compile(r"не\s+хочет", re.I)


def read_december_groups(raw, info=None, today=None):
    """xlsx bytes -> [{where, email, latin_name, coach, title, room, leader, time, start, end, changed, key,
    waitlist}] for every enrolled or waitlisted student of the «Декабрь по группам» tab ([] when there is
    none). waitlist: the row is on a workshop's waiting list — such a student gets no upcoming workshop."""
    import datetime

    if raw[:2] != b"PK":
        return []
    import openpyxl

    info = info or {}
    today = today or datetime.date.today()
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    # one tab per cycle: «Декабрь по группам» (the cycle that ran), «Январь по группам» (the next one)…;
    # copies like «Декабрь по группам (live)» are used only when no tab is named exactly «<месяц> по группам»
    tabs = [w for w in wb.worksheets if DECEMBER_TAB_RE.search(w.title)]
    exact = [w for w in tabs if MONTH_TAB_RE.fullmatch(w.title.strip())]
    out = []
    for ws in exact or tabs[:1]:
        out += _read_month_groups(ws, info, today)
    return out


MONTH_TAB_RE = re.compile(r"[А-Яа-яЁё]+\s+по\s+группам", re.I)


def _read_month_groups(ws, info, today):
    import datetime

    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    first = clean_ws(rows[0][0] if rows and rows[0] else "")
    m = re.search(r"(\d{1,2})\.(\d{1,2})\s*[–—-]\s*(\d{1,2})\.(\d{1,2})", first)
    if not m:
        print(f"  [{ws.title}] в первой ячейке нет дат («Январь (11.01–07.02)…») — вкладка пропущена", file=sys.stderr)
        return []
    year = today.year
    start = datetime.date(year, int(m.group(2)), int(m.group(1)))
    if start < today - datetime.timedelta(days=200):
        start = start.replace(year=year + 1)
    end = datetime.date(start.year + (int(m.group(4)) < start.month), int(m.group(4)), int(m.group(3)))
    cell = lambda r, c: clean_ws(rows[r][c]) if c < len(rows[r]) else ""  # noqa: E731
    out = []
    skipped = 0
    for i, r in enumerate(rows):
        for c in range(0, len(r), 7):
            slot = SLOT_RE.match(cell(i, c + 4)) if c + 4 < len(r) else None
            title = cell(i, c + 3)
            if not slot or not title or "закрыва" in cell(i, c + 4).lower():
                continue
            days = ("Пн", "Чт") if slot.group(1) == "Пн/Чт" else ("Вт", "Пт")
            day0 = start + datetime.timedelta(days=(0 if days[0] == "Пн" else 1) - start.weekday())
            h, mm = int(slot.group(2)), slot.group(3)
            t, room, leader = info.get(title.lower(), (title, "", ""))
            # the table has an «Остаётся» tick column (in its «ФИО» header): only ticked students are enrolled
            stays_col = any(cell(k, c).lower() == "фио" and STAYS_RE.search(cell(k, c + 6))
                            for k in range(i + 1, min(i + 3, len(rows))))
            for j in range(i + 2, len(rows)):  # the student rows below the «ФИО» header
                name = cell(j, c)
                nxt = j + 1 < len(rows) and SLOT_RE.match(cell(j + 1, c + 4))
                if SLOT_RE.match(cell(j, c + 4)) or nxt:  # the next workshop's title (and its band label)
                    break
                if name.lower() == "фио":
                    stays_col = STAYS_RE.search(cell(j, c + 6)) is not None
                    continue
                if not name or NOT_ENROLLED_RE.search(cell(j, c + 4)):
                    continue
                waitlist = bool(WAITLIST_RE.search(cell(j, c + 4)))
                # waiting-list rows are kept: they take away that cycle's workshop (drop_waitlisted)
                if stays_col and not waitlist and not is_ticked(rows[j][c + 6] if c + 6 < len(rows[j]) else None):
                    skipped += 1
                    continue
                user = cell(j, c + 1).lower()
                email = f"{user}@tumo.world" if re.fullmatch(r"[a-z0-9._%+-]+", user) else ""
                # no username and a Cyrillic name: match it like the master sheet's own names
                cyr = "" if email or not re.search(r"[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі]", name) else name
                out.append({"where": f"[{ws.title}:{j + 1}]", "name": cyr, "email": email, "latin_name": name,
                            "coach": cell(j, c + 3), "title": t, "room": room, "leader": leader,
                            "time": f"{days[0]}, {days[1]} {h:02d}:{mm}–{h + 2:02d}:{mm}",
                            "start": day0.isoformat(), "end": end.isoformat(), "changed": "",
                            "key": title.lower(), "waitlist": waitlist})
    if skipped:
        print(f"  [{ws.title}] «Остаётся» не отмечено — не показываются: {skipped}", file=sys.stderr)
    return out


STAYS_RE = re.compile(r"оста[её]тся", re.I)


def is_ticked(value):
    """A checkbox cell: True / «TRUE» / ✓ / да / x count as ticked; empty or FALSE don't."""
    if isinstance(value, bool):
        return value
    return clean_ws(value or "").lower() in {"true", "✓", "✔", "☑", "да", "x", "х", "1", "+"}


def drop_waitlisted(students, workshop_rows):
    """A student on a workshop's waiting list («Декабрь по группам») gets no workshop of that cycle at all."""
    cycles = {(w["student"], w["start"][:7]) for w in workshop_rows if w.get("waitlist") and w.get("student")}
    for s in students:
        s[9][:] = [x for x in s[9] if (s[0], str(x[4])[:7]) not in cycles]
    return {n for n, _ in cycles}


LATIN = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюяәғқңөұүһі",
                 ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r", "s", "t",
                  "u", "f", "h", "ts", "ch", "sh", "sh", "", "i", "", "e", "iu", "ia", "a", "g", "k", "n", "o", "u",
                  "u", "h", "i"]))


def _latin_key(word):
    """A spelling-insensitive Latin key: «Сағат» and «sagat», «Ерсұлтан» and «yersultan», «Артём» and
    «artyom» agree."""
    w = "".join(LATIN.get(c, c) for c in word.lower())
    for a, b in (("yo", "e"), ("kh", "h"), ("q", "k"), ("y", "i"), ("j", "zh"), ("dzh", "zh"), ("gh", "g"),
                 ("ss", "s"), ("ll", "l"), ("ii", "i")):
        w = w.replace(a, b)
    return re.sub(r"^ie", "e", re.sub(r"[^a-z]", "", w))


# An initial in an email -> the Cyrillic letters a name may start with («y» = Е/Ы/Й/Ю/Я, «d» = Д/Дж…).
INITIALS = {"a": "аә", "b": "б", "c": "цч", "d": "д", "e": "еэ", "f": "ф", "g": "гғ", "h": "хһ", "i": "иіы",
            "j": "дж", "k": "кқх", "l": "л", "m": "м", "n": "нң", "o": "оө", "p": "п", "q": "қк", "r": "р",
            "s": "сш", "t": "т", "u": "уұүю", "v": "в", "y": "еыйюя", "z": "зж"}


def _email_parts(email):
    """«alikhan.yntalbek1@tumo.world» -> ["alikhan", "yntalbek"] (lowercase ASCII); [] when no part
    of it is longer than an initial."""
    parts = [re.sub(r"[^a-z]", "", p) for p in re.split(r"[._\-]+", email.split("@")[0].lower())]
    parts = [p for p in parts if p]
    return [] if all(len(p) <= 2 for p in parts) else parts


PATRONYMIC_RE = re.compile(r"(ович|евич|овна|евна|ична|[ұу]лы|[қк]ызы)$")


@functools.lru_cache(maxsize=None)
def _name_pieces(name):
    """Name words (patronymics after the first two words left out: «Сапарова Аяна Джамбуловна» is
    not «diana.zhambulova») as Latin keys, single and adjacent pairs."""
    raw = [w for i, w in enumerate(name.lower().replace("-", " ").split()) if i < 2 or not PATRONYMIC_RE.search(w)]
    words = [_latin_key(w) for w in raw]
    return raw, [(w, {i}) for i, w in enumerate(words)] + [(words[i] + words[i + 1], {i, i + 1}) for i in range(len(words) - 1)]


def _email_fits(parts, name, exact=False):
    """Every part of the email is a different word of the name: spelling-insensitive; a 1–2 letter
    part is an initial; hyphenated names count as separate words and two words may be written
    together («diarali» = «Диар Али», «abu_muslim» = «Абу-Муслим»)."""
    import difflib

    raw, pieces = _name_pieces(name)
    used = set()
    for p in sorted(parts, key=len, reverse=True):
        key = _latin_key(p)
        for w, idx in pieces:
            if idx & used:
                continue
            first = raw[min(idx)][:1]
            if len(p) <= 2:
                ok = len(idx) == 1 and (first in INITIALS.get(p[0], "") or w.startswith(key))
            else:
                ok = w == key or (not exact and difflib.SequenceMatcher(None, key, w).ratio() >= 0.8)
            if ok:
                used |= idx
                break
        else:
            return False
    return True


def match_by_email_name(email, coach, students, parts=None):
    """«sagat.nuraly@tumo.world» -> the one active student whose name has those words, narrowed by
    the SL coach when several fit. None if no single student fits. parts: words to use instead of
    the email's (a Latin full name, «Abay Shalabay»)."""
    parts = parts if parts is not None else _email_parts(email)
    if not parts:
        return None
    cands = [s for s in students if not s[8] and _email_fits(parts, s[0])]
    if len(cands) > 1:  # prefer names where every long part is spelled the same («ailana» = Айлана, not Алан)
        exact = [s for s in cands if _email_fits(parts, s[0], exact=True)]
        cands = exact or cands
    if len(cands) > 1 and coach:
        c = _latin_key(coach.split()[0])
        cands = [s for s in cands if s[3] and _latin_key(s[3].split()[0]) == c] or cands
    return cands[0] if len(cands) == 1 else None


SECOND_DAY = {"Понедельник": "Четверг", "Вторник": "Пятница"}


def _ticked(v):
    return v is True or clean_ws(v).lower() in ("true", "1", "да", "✓", "✔", "v", "x", "х")


def sl_day_from_ticks(cells, pair_first):
    """«4 поток» «День SL» ticks [first day, second day] of the student's pair -> the SL day, "" when
    neither is ticked, "both" when both are. A day name typed into a cell counts as itself."""
    for v in cells:
        typed = clean_ws(v).capitalize()
        if typed in DAYS_OK:
            return typed
    first, second = (_ticked(v) for v in cells)
    if first and second:
        return "both"
    if first:
        return pair_first
    return SECOND_DAY.get(pair_first, "") if second else ""


def stream_of(tab):
    m = STREAM_TAB_RE.match(tab or "")
    return m.group(1) if m else None


def read_tables(raw, streams=DEFAULT_STREAMS, stream=None):
    """bytes -> [(tab_name or None, rows, colors)] where colors[i] is the status the fill of
    row i's «ФИО» cell stands for: "inactive" (red), "waitlist" (dark purple) or "". CSV: None.
    stream: a separate onboarding-stream file («6 ПОТОК»): every tab is read as «<stream> поток · <tab>»."""
    if raw[:2] == b"PK":
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
        tables = []
        for ws in wb.worksheets:
            title = ws.title.strip()
            if stream:
                title = f"{stream} поток · {title}"
            elif not (TAB_RE.match(title) or stream_of(title) in set(streams)):
                continue
            rows, red, name_col = [], [], 0
            for i, cells in enumerate(ws.iter_rows()):
                values = tuple(c.value for c in cells)
                if i == 0:
                    name_col = map_header(values).get("name", 0)
                rows.append(values)
                red.append(fill_status(cells[name_col]) if i > 0 and name_col < len(cells) else "")
            tables.append((title, rows, red))
        return tables
    text = raw.decode("utf-8-sig")
    if text.lstrip()[:1] == "<":
        raise SystemExit("Got an HTML page instead of the sheet: check the link/sharing or the credentials.")
    return [(None, list(csv.reader(io.StringIO(text))), None)]


def note_columns(header, name_col):
    """Indexes of notes/status columns: known headers, or unlabelled columns after the name."""
    cols = []
    for i, cell in enumerate(header):
        h = clean_ws(cell).lower()
        if (h and h.startswith(NOTE_HEADERS)) or (not h and i > name_col):
            cols.append(i)
    return cols


def pick_duplicate(cands, published):
    """A student listed in several tabs (usually moved between slots). Prefer, in order:
    an active row over a waitlist row over an inactive one, the row whose "Новое расписание"
    confirms its tab slot, the row matching what is published now (so an ambiguous sheet
    doesn't flip the schedule), then the last row."""
    best = min(STATUS_RANK[c["rec"][8]] for c in cands)
    cands = [c for c in cands if STATUS_RANK[c["rec"][8]] == best]
    # a separate stream file («6 ПОТОК», --stream-file) only adds students: the master sheet's row wins
    cands = [c for c in cands if not c.get("extra")] or cands
    if len(cands) == 1:
        return cands[0]
    confirmed = [c for c in cands if c["confirmed"]]
    if len(confirmed) == 1:
        return confirmed[0]
    if published:
        same = [c for c in cands if c["rec"][1:3] == published[1:3]]
        if same:
            return same[-1]
    return cands[-1]


def parse(tables, published=None, stats=None):
    """-> (students, problems). published: {norm(name): row} of the current data/students.json.
    stats (optional dict) receives the counts of inactive / waitlist rows by reason."""
    published = published or {}
    stats = stats if stats is not None else {}
    stats.update(red=0, purple=0, notes_inactive=0, notes_waitlist=0)
    by_key, problems = {}, []
    for table in tables:
        tab, rows = table[0], table[1]
        colors = table[2] if len(table) > 2 and table[2] else [""] * len(rows)
        if not rows:
            continue
        cols = map_header(rows[0])
        onboarding = stream_of(tab) is not None
        if not onboarding and "coach" not in cols and "ex" in cols:
            nxt = cols["ex"] + 1
            if nxt < len(rows[0]) and not clean_ws(rows[0][nxt]):
                # the «Новый коуч SL» header was deleted: the coach column is still the one right after «ex-Coach»
                cols["coach"] = nxt
                problems.append(f"[{tab}] нет заголовка «Новый коуч SL» — коуч взят из колонки после «ex-Coach»")
        extra = " · " in (tab or "")  # a tab of a separate stream file (--stream-file)
        stream_no = stream_of(tab) if extra else None
        if "name" not in cols or ("schedule" if onboarding else "day") not in cols:
            problems.append(f"[{tab}] нет колонок «ФИО» / «{'Расписание' if onboarding else 'День SL'}» — вкладка пропущена")
            continue
        notes = note_columns(rows[0], cols["name"])
        m = TAB_RE.match(tab or "")
        tab_slot = SLOT_BY_HOUR.get(m.group(2)) if m else None
        pair_days = DAYS_BY_PAIR[re.sub(r"\s", "", m.group(1)).lower()] if m else set(DAYS_OK)

        def get(row, field):
            i = cols.get(field)
            return row[i] if i is not None and i < len(row) else None

        # «4 поток» moving to self-learning (temporary, until it joins the main tabs): «День SL» is two
        # tick columns under one header, sub-headed «Понедельник / Вторник» and «Четверг / Пятница».
        sl_ticks = None
        if onboarding and "day" in cols and len(rows) > 1:
            d = cols["day"]
            sub = [clean_ws(c).lower() if c is not None else "" for c in rows[1][d:d + 2]]
            if len(sub) == 2 and "понедельник" in sub[0] and "четверг" in sub[1]:
                sl_ticks = (d, d + 1)
        if onboarding and not sl_ticks:
            # «5 поток»: the two tick columns carry the day names in the header row itself
            head = [clean_ws(c).lower() if c is not None else "" for c in rows[0]]
            for d in range(len(head) - 1):
                if "понедельник" in head[d] and "четверг" in head[d + 1]:
                    sl_ticks = (d, d + 1)
                    break

        for line_no, row in enumerate(rows[1:], start=2):
            name = proper_case(fix_mixed_script(clean_ws(get(row, "name"))))
            if not name:
                continue
            where = f"[{tab or 'csv'}:{line_no}] {name}"
            stage = ONBOARDING_STAGE if onboarding else STAGE
            status = colors[line_no - 1] or ""
            if status:
                stats["red" if status == INACTIVE else "purple"] += 1
            else:
                for i in notes:
                    if i < len(row) and row[i]:
                        status = note_status(str(row[i]))
                        if status:
                            stats["notes_inactive" if status == INACTIVE else "notes_waitlist"] += 1
                            break
                if not status and onboarding:
                    # «… 16:30–18:30 (ЛИСТ ОЖИДАНИЯ НА 2027)» or «Коуч: НЕТ МЕСТ - ЛИСТ ОЖИДАНИЯ»: waiting for a
                    # later period. A plain «(лист ожидания)» is only the slot first requested: attends now.
                    sched, coach_cell = clean_ws(get(row, "schedule")), clean_ws(get(row, "coach"))
                    if NO_SEATS_RE.search(coach_cell) or note_status(sched) == NOSEATS:
                        status = NOSEATS
                    elif note_status(sched) == WAITLIST:
                        status = WAITLIST
                    if status:
                        stats["notes_waitlist"] += 1
            if status:
                # Only the name: the card says «свяжитесь с нами», no schedule/coach/email.
                rec = [name, "", "", "", "", stage, "", "", status, []]
                by_key.setdefault(norm(name), []).append({"rec": rec, "where": where, "confirmed": False,
                                                          "extra": extra})
                continue
            if onboarding:
                # «Понедельник, Четверг : 10:30–12:30»: the pair's first day stands for the pair
                # (onboarding has no main SL day yet); the slot comes from the start time.
                sched = clean_ws(get(row, "schedule")).lower()
                day = "Понедельник" if "понедельник" in sched or "четверг" in sched else (
                      "Вторник" if "вторник" in sched or "пятница" in sched else sched.capitalize())
                pair_days = set(DAYS_OK)
                if sl_ticks:
                    sl_day = sl_day_from_ticks([row[i] if i < len(row) else None for i in sl_ticks], day)
                    if sl_day == "both":
                        problems.append(f"{where}: отмечены оба дня SL — оставлен онбординг")
                    elif sl_day:
                        day, stage = sl_day, STAGE
            else:
                day = clean_ws(get(row, "day")).capitalize()
            time = tab_slot or slot_from_text(get(row, "new_schedule")) or slot_from_text(get(row, "schedule"))
            if day not in DAYS_OK or day not in pair_days:
                problems.append(f"{where}: день SL не распознан: {day!r}")
                continue
            if not time:
                problems.append(f"{where}: время не распознано")
                continue
            email = clean_ws(get(row, "email")).lower()
            coach, ex = canon_coach(get(row, "coach")), canon_coach(get(row, "ex"))
            if onboarding and (not coach or SUPPORT_ONLY_RE.search(clean_ws(get(row, "coach")))):
                # «4 поток»: no «Новый коуч» yet, or «Almas Support if needed / Support must» (Almas only
                # supports): the onboarding coach stays, nothing changed
                coach, ex = ex, ""
            rec = [name, day, time, coach, ex, stage,
                   email if TUMO_EMAIL_RE.match(email) else "", clean_ws(get(row, "room")), "", []]
            if stream_no:  # remembered so main() can mark the row's stream (field 11) once duplicates are resolved
                stats.setdefault("stream_of", {})[id(rec)] = stream_no
            confirmed = bool(tab_slot) and slot_from_text(get(row, "new_schedule")) == tab_slot
            by_key.setdefault(norm(name), []).append({"rec": rec, "where": where, "confirmed": confirmed,
                                                      "extra": extra})

    students = []
    for key, cands in by_key.items():
        if len({tuple(c["rec"][:9]) for c in cands}) > 1:
            chosen = pick_duplicate(cands, published.get(key))
            # A red/purple old row next to the current one is expected; warn only when rows
            # of the same status disagree, i.e. the sheet is really ambiguous.
            same = {tuple(c["rec"][:9]) for c in cands if c["rec"][8] == chosen["rec"][8]}
            if len(same) == 1:
                students.append(chosen["rec"])
                continue
            problems.append(f"{chosen['where']}: ученик есть в нескольких строках ("
                            + "; ".join(c["where"].split("]")[0] + "]" for c in cands)
                            + f") — выбрано {chosen['rec'][1]} {chosen['rec'][2]}")
            students.append(chosen["rec"])
        else:
            students.append(cands[0]["rec"])
    return students, problems


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", help="Downloaded master sheet (.xlsx or .csv)")
    ap.add_argument("--out", default=str(STUDENTS_JSON))
    ap.add_argument("--min-students", type=int, default=200,
                    help="Refuse to write if fewer students were parsed (protects against a broken download)")
    ap.add_argument("--max-drop", type=float, default=0.2,
                    help="Refuse to write if the student count falls by more than this share "
                         "(e.g. a single-tab CSV instead of the whole workbook)")
    ap.add_argument("--streams", default=",".join(DEFAULT_STREAMS),
                    help='Onboarding stream tabs to include, e.g. "4" or "4,5" (default: %(default)s)')
    ap.add_argument("--stream-file", action="append", default=[], metavar="N=FILE",
                    help="A separate onboarding-stream sheet (.xlsx), e.g. 6=6_potok.xlsx: every tab is read as «N поток»")
    ap.add_argument("--workshops", action="append", default=[], metavar="FILE",
                    help="Downloaded workshop sheet (.xlsx); may be given several times")
    ap.add_argument("--december", metavar="FILE",
                    help="Downloaded sheet with the «Декабрь по группам» tab: when given, its groups are the only "
                         "workshops (the next one; no current workshop)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    out = Path(args.out)
    current = load_student_data(out) if out.exists() else []
    stats = {}
    streams = tuple(s.strip() for s in args.streams.split(",") if s.strip())
    raw = Path(args.source).read_bytes()
    tables = read_tables(raw, streams)
    for spec in args.stream_file:
        n, _, path = spec.partition("=")
        if Path(path).exists():
            tables += [t for t in read_tables(Path(path).read_bytes(), stream=n.strip()) if len(t[1]) > 1]
    students, problems = parse(tables, {norm(r[0]): r for r in current}, stats)
    # The platform export («Лист3») in the workshop sheet is the one source of truth; without it, the
    # older hand-filled tabs («3d-modeling»…) and the master sheet's «Воркшопы» tab are read.
    export_rows, upcoming_rows = [], []
    for extra in args.workshops:
        if Path(extra).exists():
            rows_, info = read_platform_export(Path(extra).read_bytes())
            export_rows += [w for w in rows_ if not w["next"]]
            enrolled = [w for w in rows_ if w["next"]]
            problems += [f"{w['where']} пустое поле Workshop — пропущено: {w['email']}" for w in enrolled if not w["title"]]
            upcoming_rows += read_upcoming(Path(extra).read_bytes(), info, enrolled=[w for w in enrolled if w["title"]])
    if export_rows:
        workshop_rows = [w for w in export_rows if w["title"]]
        print(f"Воркшопы из выгрузки платформы: {len(export_rows)} учеников (без отказавшихся)")
        problems += [f"{w['where']} пустое поле Workshop — пропущено: {w['email']}" for w in export_rows if not w["title"]]
    if upcoming_rows:
        workshop_rows += upcoming_rows
        print(f"Следующие воркшопы (Upcoming): {len(upcoming_rows)} учеников")
    else:
        workshop_rows = read_workshop_rows(raw, WORKSHOP_TAB_RE)
        for extra in args.workshops:
            if Path(extra).exists():
                workshop_rows += read_workshop_rows(Path(extra).read_bytes())
    if args.december and Path(args.december).exists():
        info, ws_raw = {}, b""
        for extra in args.workshops:
            if Path(extra).exists():
                ws_raw = Path(extra).read_bytes()
                info.update(read_platform_export(ws_raw)[1])
        dec = read_december_groups(Path(args.december).read_bytes(), info)
        if dec:
            # the activities («Задания к воркшопу») come from «Upcoming», same student and workshop
            workshop_rows = read_upcoming(ws_raw, info, enrolled=dec) if ws_raw else dec
            for w in workshop_rows:
                if not w.get("activities"):
                    w.pop("activities", None)
            print(f"Воркшопы из вкладок «<Месяц> по группам»: {len(dec)} записей (прошедший / текущий / следующий цикл)")
    unmatched = attach_workshops(students, workshop_rows)
    drop_waitlisted(students, workshop_rows)
    if workshop_rows:
        print(f"Воркшопы: {len(workshop_rows)} строк, найдено учеников: {len(workshop_rows) - len(unmatched)}")
        for w in unmatched:
            problems.append(f"{w['where']} воркшоп «{w['title']}»: ученик не найден: {w['email'] or w['name'] or w.get('latin_name', '')}")
        problems += [f"{w['where']} {w['note']}" for w in workshop_rows if w.get("note")]
    active = [s for s in students if not s[8]]
    onboarding = sum(1 for s in active if s[5] == ONBOARDING_STAGE)
    print(f"Учеников: {len(students)} — активных: {len(active)} (самообучение: {len(active) - onboarding}, "
          f"онбординг: {onboarding}), неактивных: {sum(1 for s in students if s[8] == INACTIVE)}, "
          f"в листе ожидания: {sum(1 for s in students if s[8] in (WAITLIST, NOSEATS))}; проблем: {len(problems)}")
    print(f"Строки по статусу — неактивные: красная заливка {stats['red']}, отметка в примечаниях "
          f"{stats['notes_inactive']}; лист ожидания: фиолетовая заливка {stats['purple']}, отметка в "
          f"примечаниях {stats['notes_waitlist']}")
    for p in problems:
        print("  " + p)
    if len(students) < args.min_students:
        raise SystemExit(f"Слишком мало учеников ({len(students)} < {args.min_students}) — файл не записан.")

    if current and len(students) < len(current) * (1 - args.max_drop):
        raise SystemExit(f"Учеников стало {len(students)} вместо {len(current)} (> {args.max_drop:.0%} меньше) — "
                         "файл не записан. Проверьте, что выгружается вся книга, а не одна вкладка, "
                         "или запустите с --max-drop 1.")
    if current == students:
        print("Без изменений.")
        return
    if args.dry_run:
        print("Dry-run: файл не записан.")
        return
    # field 11 «stream»: set for students taken from a separate stream file («6 ПОТОК»); the page shows the
    # temporary password only on those cards (PASSWORD_STREAMS in index.html)
    stream_of_rec = stats.get("stream_of", {})
    for s in students:
        if id(s) in stream_of_rec and len(s) == 10:
            s.append(stream_of_rec[id(s)])
    save_student_data(students, out)
    print(f"Записано: {out}")


if __name__ == "__main__":
    main()
