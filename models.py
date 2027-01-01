"""Data access and business rules for the weekly report app.

Every function takes an explicit sqlite3 connection so the same rules are used
by the web app, the importer and the command-line tools.
"""
import re
import sqlite3
from datetime import date, datetime, timedelta

# The first one is the default in forms.
DEPARTMENTS = [
    "Local Government Statistics",
    "Macroeconomic Statistics",
    "Production and Environment Statistics",
    "Digital Solutions",
    "Outreach and Quality Assurance",
    "Demography and Social Statistics",
    "Social Censuses and Surveys",
    "Economic Censuses and Surveys",
    "Administration",
    "Finance and Accounts",
    "Human Resource",
    "Projects & Methodology",
    "Internal Audit",
    "Risk and Compliance Management",
    "Professional Services",
    "Procurement & Disposal",
    "Public and Media Relations",
    "Legal Services & Board Affairs",
    "Data Capability",
]

STATUSES = [
    ("completed", "Completed"),
    ("ongoing", "Ongoing"),
    ("partial", "Partially completed"),
    ("not_started", "Not started"),
    ("not_undertaken", "Not undertaken"),
]
STATUS_LABELS = dict(STATUSES)

# (code, label shown in the form, phrase used in the report note)
ABSENCE_REASONS = [
    ("leave", "Official leave", "on official leave"),
    ("head_office", "Assignment at Head Office", "on assignment at Head Office"),
    ("training", "Training / workshop", "attending a training"),
    ("other", "Other", "away"),
]
ABSENCE_LABELS = {code: label for code, label, _ in ABSENCE_REASONS}
ABSENCE_PHRASES = {code: phrase for code, _, phrase in ABSENCE_REASONS}

# Recurring activities sort after the week's own activities, as in the
# office's existing reports (IT routine, meeting and coordination come last).
RECURRING_SEQ_BASE = 1000

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS officers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    email TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'officer' CHECK (role IN ('officer', 'senior')),
    must_change_pw INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1,
    rota_order INTEGER
);
CREATE TABLE IF NOT EXISTS departments (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE
);
CREATE TABLE IF NOT EXISTS weeks (
    id INTEGER PRIMARY KEY,
    monday TEXT NOT NULL UNIQUE,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    finalised_at TEXT,
    finalised_by INTEGER REFERENCES officers(id)
);
CREATE TABLE IF NOT EXISTS recurring (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    department TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    expected_output TEXT NOT NULL DEFAULT '',
    funded INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'normal' CHECK (kind IN ('normal', 'meeting')),
    seq INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS recurring_officers (
    recurring_id INTEGER NOT NULL REFERENCES recurring(id) ON DELETE CASCADE,
    officer_id INTEGER NOT NULL REFERENCES officers(id) ON DELETE CASCADE,
    PRIMARY KEY (recurring_id, officer_id)
);
CREATE TABLE IF NOT EXISTS activities (
    id INTEGER PRIMARY KEY,
    week_id INTEGER NOT NULL REFERENCES weeks(id) ON DELETE CASCADE,
    seq REAL NOT NULL DEFAULT 0,
    title TEXT NOT NULL,
    department TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    expected_output TEXT NOT NULL DEFAULT '',
    funded INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'normal' CHECK (kind IN ('normal', 'meeting')),
    chair_id INTEGER REFERENCES officers(id),
    secretary_id INTEGER REFERENCES officers(id),
    recurring_id INTEGER REFERENCES recurring(id) ON DELETE SET NULL,
    parent_id INTEGER REFERENCES activities(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT '',
    progress TEXT NOT NULL DEFAULT '',
    done_count INTEGER,
    total_count INTEGER,
    next_action TEXT NOT NULL DEFAULT '',
    carry_forward INTEGER NOT NULL DEFAULT 0,
    report_status_text TEXT NOT NULL DEFAULT '',
    created_by INTEGER REFERENCES officers(id),
    updated_by INTEGER REFERENCES officers(id),
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_activities_week ON activities (week_id, seq);
CREATE INDEX IF NOT EXISTS ix_activities_parent ON activities (parent_id);
CREATE TABLE IF NOT EXISTS activity_officers (
    activity_id INTEGER NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
    officer_id INTEGER NOT NULL REFERENCES officers(id) ON DELETE CASCADE,
    PRIMARY KEY (activity_id, officer_id)
);
CREATE TABLE IF NOT EXISTS absences (
    week_id INTEGER NOT NULL REFERENCES weeks(id) ON DELETE CASCADE,
    officer_id INTEGER NOT NULL REFERENCES officers(id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (week_id, officer_id)
);
CREATE TABLE IF NOT EXISTS submissions (
    week_id INTEGER NOT NULL REFERENCES weeks(id) ON DELETE CASCADE,
    officer_id INTEGER NOT NULL REFERENCES officers(id) ON DELETE CASCADE,
    submitted_at TEXT NOT NULL,
    PRIMARY KEY (week_id, officer_id)
);
CREATE TABLE IF NOT EXISTS draft_rows (
    officer_id INTEGER NOT NULL REFERENCES officers(id) ON DELETE CASCADE,
    client_key TEXT NOT NULL,
    activity_id INTEGER NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
    PRIMARY KEY (officer_id, client_key)
);
CREATE TABLE IF NOT EXISTS report_files (
    id INTEGER PRIMARY KEY,
    week_id INTEGER NOT NULL REFERENCES weeks(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    uploaded_by INTEGER REFERENCES officers(id),
    uploaded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY,
    officer_id INTEGER NOT NULL REFERENCES officers(id) ON DELETE CASCADE,
    topic TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0
);
"""

FEEDBACK_TOPICS = ["My week page", "Dashboard", "Word report", "Something is broken",
                   "Idea / other"]

ACTIVITY_FIELDS = (
    "seq", "title", "department", "target", "expected_output", "funded", "kind",
    "chair_id", "secretary_id", "recurring_id", "parent_id", "status", "progress",
    "done_count", "total_count", "next_action", "carry_forward", "report_status_text",
)


# --------------------------------------------------------------------------
# Connection and setup
# --------------------------------------------------------------------------

def connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn):
    conn.executescript(SCHEMA)
    for name in DEPARTMENTS:
        ensure_department(conn, name)
    conn.commit()


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def departments(conn):
    """The first department (the default) followed by the rest A–Z."""
    return [r["name"] for r in conn.execute(
        "SELECT name FROM departments "
        "ORDER BY id != (SELECT MIN(id) FROM departments), name COLLATE NOCASE")]


def _department_keys(name):
    words = re.findall(r"[a-z0-9]+", name.lower().replace("&", " and "))
    return {"".join(words), " ".join(sorted(words))}


def ensure_department(conn, name):
    """The department's name as stored, adding it if new. Variants count as
    the same: "Macro Economic" / "Macroeconomic", "&" / "and", and the words
    in another order ("Social Surveys and Censuses")."""
    name = " ".join(name.split())
    keys = _department_keys(name)
    for row in conn.execute("SELECT name FROM departments"):
        if keys & _department_keys(row["name"]):
            return row["name"]
    conn.execute("INSERT INTO departments (name) VALUES (?)", (name,))
    return name


# --------------------------------------------------------------------------
# Dates
# --------------------------------------------------------------------------

def monday_of(d):
    return d - timedelta(days=d.weekday())


def _easter_sunday(year):
    # Anonymous Gregorian algorithm
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def uganda_public_holidays(year):
    """Fixed-date public holidays plus Good Friday and Easter Monday.

    Eid holidays move every year; adjust those weeks' dates on the dashboard.
    """
    fixed = [(1, 1), (1, 26), (2, 16), (3, 8), (5, 1), (6, 3), (6, 9), (10, 9),
             (12, 25), (12, 26)]
    days = {date(year, mo, dy) for mo, dy in fixed}
    easter = _easter_sunday(year)
    days.add(easter - timedelta(days=2))
    days.add(easter + timedelta(days=1))
    return days


def working_span(monday):
    """First and last working day of the week starting on `monday`."""
    friday = monday + timedelta(days=4)
    holidays = uganda_public_holidays(monday.year) | uganda_public_holidays(friday.year)
    start, end = monday, friday
    while start in holidays and start < end:
        start += timedelta(days=1)
    while end in holidays and end > start:
        end -= timedelta(days=1)
    return start, end


def fmt_day(d):
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def fmt_range(a, b):
    if a.year == b.year:
        return f"{a.day} {MONTHS[a.month - 1]} – {b.day} {MONTHS[b.month - 1]} {b.year}"
    return f"{fmt_day(a)} – {fmt_day(b)}"


# --------------------------------------------------------------------------
# Officers
# --------------------------------------------------------------------------

def get_officer(conn, officer_id):
    return conn.execute("SELECT * FROM officers WHERE id = ?", (officer_id,)).fetchone()


def list_officers(conn, active_only=True):
    sql = "SELECT * FROM officers"
    if active_only:
        sql += " WHERE active = 1"
    return conn.execute(sql + " ORDER BY name").fetchall()


# --------------------------------------------------------------------------
# Weeks
# --------------------------------------------------------------------------

def get_week(conn, monday):
    return conn.execute("SELECT * FROM weeks WHERE monday = ?", (monday.isoformat(),)).fetchone()


def get_week_by_id(conn, week_id):
    return conn.execute("SELECT * FROM weeks WHERE id = ?", (week_id,)).fetchone()


def week_monday(week):
    return date.fromisoformat(week["monday"])


def week_dates(week):
    return date.fromisoformat(week["start_date"]), date.fromisoformat(week["end_date"])


def ensure_week(conn, monday, with_recurring=True, start=None, end=None):
    """Return the week starting on `monday`, creating it if needed.

    A newly created week gets the active recurring activities, with the
    meeting chair and secretary taken from the rota.
    """
    week = get_week(conn, monday)
    if week:
        return week
    s, e = working_span(monday)
    conn.execute(
        "INSERT INTO weeks (monday, start_date, end_date) VALUES (?, ?, ?)",
        (monday.isoformat(), (start or s).isoformat(), (end or e).isoformat()),
    )
    week = get_week(conn, monday)
    if with_recurring:
        instantiate_recurring(conn, week)
    conn.commit()
    return week


def list_weeks(conn):
    return conn.execute("SELECT * FROM weeks ORDER BY monday DESC").fetchall()


# --------------------------------------------------------------------------
# Activities
# --------------------------------------------------------------------------

def load_activities(conn, week_id, officer_id=None):
    rows = conn.execute(
        """SELECT a.*, c.name AS chair_name, s.name AS secretary_name
           FROM activities a
           LEFT JOIN officers c ON c.id = a.chair_id
           LEFT JOIN officers s ON s.id = a.secretary_id
           WHERE a.week_id = ? ORDER BY a.seq, a.id""",
        (week_id,),
    ).fetchall()
    links = conn.execute(
        """SELECT ao.activity_id, o.id, o.name FROM activity_officers ao
           JOIN officers o ON o.id = ao.officer_id
           JOIN activities a ON a.id = ao.activity_id
           WHERE a.week_id = ? ORDER BY ao.rowid""",
        (week_id,),
    ).fetchall()
    people = {}
    for link in links:
        people.setdefault(link["activity_id"], []).append((link["id"], link["name"]))
    result = []
    for row in rows:
        a = dict(row)
        a["officer_ids"] = [pid for pid, _ in people.get(a["id"], [])]
        a["officer_names"] = [name for _, name in people.get(a["id"], [])]
        if officer_id is None or officer_id in a["officer_ids"]:
            result.append(a)
    return result


def get_activity(conn, activity_id):
    row = conn.execute("SELECT week_id FROM activities WHERE id = ?", (activity_id,)).fetchone()
    if not row:
        return None
    for a in load_activities(conn, row["week_id"]):
        if a["id"] == activity_id:
            return a
    return None


def set_activity_officers(conn, activity_id, officer_ids):
    conn.execute("DELETE FROM activity_officers WHERE activity_id = ?", (activity_id,))
    seen = set()
    for oid in officer_ids:
        if oid and oid not in seen:
            seen.add(oid)
            conn.execute(
                "INSERT INTO activity_officers (activity_id, officer_id) VALUES (?, ?)",
                (activity_id, oid),
            )


def next_seq(conn, week_id):
    """Sort position for a new activity: after the week's own activities,
    before the recurring ones."""
    rows = conn.execute(
        "SELECT seq, recurring_id FROM activities WHERE week_id = ? ORDER BY seq", (week_id,)
    ).fetchall()
    recurring = [r["seq"] for r in rows if r["recurring_id"] is not None]
    first_recurring = min(recurring) if recurring else None
    own = [r["seq"] for r in rows if r["recurring_id"] is None
           and (first_recurring is None or r["seq"] < first_recurring)]
    last_own = max(own) if own else 0
    if first_recurring is None or last_own + 1 < first_recurring:
        return last_own + 1
    return (last_own + first_recurring) / 2


def create_activity(conn, week_id, user_id=None, officer_ids=(), **fields):
    fields = {k: v for k, v in fields.items() if k in ACTIVITY_FIELDS}
    fields.setdefault("seq", next_seq(conn, week_id))
    if fields.get("kind") == "meeting":
        officer_ids = [fields.get("chair_id"), fields.get("secretary_id")]
    cols = ["week_id", "created_by", "updated_by", "updated_at"] + list(fields)
    values = [week_id, user_id, user_id, now_iso()] + list(fields.values())
    cur = conn.execute(
        f"INSERT INTO activities ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
        values,
    )
    set_activity_officers(conn, cur.lastrowid, officer_ids)
    return cur.lastrowid


def update_activity(conn, activity_id, user_id=None, **fields):
    fields = {k: v for k, v in fields.items() if k in ACTIVITY_FIELDS}
    if not fields:
        return
    fields["updated_by"] = user_id
    fields["updated_at"] = now_iso()
    assignments = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE activities SET {assignments} WHERE id = ?",
                 list(fields.values()) + [activity_id])
    row = conn.execute("SELECT kind, chair_id, secretary_id FROM activities WHERE id = ?",
                       (activity_id,)).fetchone()
    if row["kind"] == "meeting" and ("chair_id" in fields or "secretary_id" in fields):
        set_activity_officers(conn, activity_id, [row["chair_id"], row["secretary_id"]])


def delete_activity(conn, activity_id):
    conn.execute("DELETE FROM activities WHERE id = ?", (activity_id,))


def draft_row_activity(conn, officer_id, key):
    """The activity already saved for a new row on the My week page, so saving
    the row again updates it instead of adding a duplicate."""
    row = conn.execute("SELECT activity_id FROM draft_rows WHERE officer_id = ? AND client_key = ?",
                       (officer_id, key)).fetchone()
    return row["activity_id"] if row else None


def remember_draft_row(conn, officer_id, key, activity_id):
    conn.execute("INSERT INTO draft_rows (officer_id, client_key, activity_id) VALUES (?, ?, ?)",
                 (officer_id, key, activity_id))


def move_activity(conn, activity_id, direction):
    row = conn.execute("SELECT week_id FROM activities WHERE id = ?", (activity_id,)).fetchone()
    if not row:
        return
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM activities WHERE week_id = ? ORDER BY seq, id", (row["week_id"],))]
    i = ids.index(activity_id)
    j = i - 1 if direction == "up" else i + 1
    if not 0 <= j < len(ids):
        return
    ids[i], ids[j] = ids[j], ids[i]
    for pos, aid in enumerate(ids, start=1):
        conn.execute("UPDATE activities SET seq = ? WHERE id = ?", (pos, aid))


def sync_carry_forward(conn, activity_id, user_id, title="", target="", output=""):
    """Create, update or remove next week's copy of an activity that the
    officer has (or no longer has) marked "continue next week"."""
    a = get_activity(conn, activity_id)
    child = conn.execute("SELECT * FROM activities WHERE parent_id = ?", (activity_id,)).fetchone()
    if a["carry_forward"]:
        week = get_week_by_id(conn, a["week_id"])
        nxt = ensure_week(conn, week_monday(week) + timedelta(days=7))
        title = title.strip() or a["next_action"].strip() or a["title"]
        if child:
            update_activity(conn, child["id"], user_id, title=title, target=target.strip(),
                            expected_output=output.strip())
        else:
            create_activity(
                conn, nxt["id"], user_id, officer_ids=a["officer_ids"], title=title,
                department=a["department"], target=target.strip(),
                expected_output=output.strip(), funded=a["funded"], seq=a["seq"],
                parent_id=a["id"],
            )
    elif child and not child["status"] and not child["progress"].strip():
        delete_activity(conn, child["id"])


def carried_children(conn, parent_ids):
    if not parent_ids:
        return {}
    marks = ",".join("?" for _ in parent_ids)
    rows = conn.execute(f"SELECT * FROM activities WHERE parent_id IN ({marks})",
                        list(parent_ids)).fetchall()
    return {r["parent_id"]: r for r in rows}


# --------------------------------------------------------------------------
# Recurring activities and the meeting rota
# --------------------------------------------------------------------------

def recurring_templates(conn, active_only=False):
    sql = "SELECT * FROM recurring"
    if active_only:
        sql += " WHERE active = 1"
    templates = [dict(r) for r in conn.execute(sql + " ORDER BY seq, id")]
    for t in templates:
        t["officer_ids"] = [r["officer_id"] for r in conn.execute(
            "SELECT officer_id FROM recurring_officers WHERE recurring_id = ? ORDER BY rowid",
            (t["id"],))]
    return templates


def set_recurring_officers(conn, recurring_id, officer_ids):
    conn.execute("DELETE FROM recurring_officers WHERE recurring_id = ?", (recurring_id,))
    for oid in dict.fromkeys(officer_ids):
        conn.execute("INSERT INTO recurring_officers (recurring_id, officer_id) VALUES (?, ?)",
                     (recurring_id, oid))


def next_meeting_rota(conn, monday, absent_ids=()):
    rota = [r["id"] for r in conn.execute(
        "SELECT id FROM officers WHERE active = 1 AND rota_order IS NOT NULL "
        "ORDER BY rota_order, name")]
    if not rota:
        return None, None
    prev = conn.execute(
        """SELECT a.chair_id FROM activities a JOIN weeks w ON w.id = a.week_id
           WHERE a.kind = 'meeting' AND a.chair_id IS NOT NULL AND w.monday < ?
           ORDER BY w.monday DESC LIMIT 1""",
        (monday.isoformat(),),
    ).fetchone()
    start = rota.index(prev["chair_id"]) + 1 if prev and prev["chair_id"] in rota else 0
    order = [rota[(start + i) % len(rota)] for i in range(len(rota))]
    available = [o for o in order if o not in absent_ids] or order
    chair = available[0]
    secretary = available[1] if len(available) > 1 else None
    return chair, secretary


def instantiate_recurring(conn, week):
    absent = {a["officer_id"] for a in list_absences(conn, week["id"])}
    for t in recurring_templates(conn, active_only=True):
        exists = conn.execute("SELECT 1 FROM activities WHERE week_id = ? AND recurring_id = ?",
                              (week["id"], t["id"])).fetchone()
        if exists:
            continue
        fields = dict(title=t["title"], department=t["department"], target=t["target"],
                      expected_output=t["expected_output"], funded=t["funded"], kind=t["kind"],
                      recurring_id=t["id"], seq=RECURRING_SEQ_BASE + t["seq"])
        if t["kind"] == "meeting":
            fields["chair_id"], fields["secretary_id"] = next_meeting_rota(
                conn, week_monday(week), absent)
        create_activity(conn, week["id"], None, officer_ids=t["officer_ids"], **fields)


# --------------------------------------------------------------------------
# Absences and submissions
# --------------------------------------------------------------------------

def list_absences(conn, week_id):
    return [dict(r) for r in conn.execute(
        """SELECT ab.*, o.name FROM absences ab JOIN officers o ON o.id = ab.officer_id
           WHERE ab.week_id = ? ORDER BY o.name""", (week_id,))]


def get_absence(conn, week_id, officer_id):
    return conn.execute("SELECT * FROM absences WHERE week_id = ? AND officer_id = ?",
                        (week_id, officer_id)).fetchone()


def set_absence(conn, week_id, officer_id, reason, note=""):
    if reason:
        conn.execute(
            """INSERT INTO absences (week_id, officer_id, reason, note) VALUES (?, ?, ?, ?)
               ON CONFLICT (week_id, officer_id) DO UPDATE SET reason = excluded.reason,
               note = excluded.note""",
            (week_id, officer_id, reason, note.strip()),
        )
    else:
        conn.execute("DELETE FROM absences WHERE week_id = ? AND officer_id = ?",
                     (week_id, officer_id))


def absence_sentence(absence):
    phrase = ABSENCE_PHRASES.get(absence["reason"], "away")
    note = absence["note"].strip()
    if absence["reason"] == "other" and note:
        return f"{absence['name']} will be away during the week ({note})."
    return f"{absence['name']} will be {phrase} during the week."


def auto_note(conn, planning_week_id):
    return " ".join(absence_sentence(a) for a in list_absences(conn, planning_week_id))


def report_note(conn, week, planning_week):
    """Note printed under the plan. '-' on the dashboard means no note."""
    note = week["note"].strip()
    if note == "-":
        return ""
    return note or auto_note(conn, planning_week["id"])


def get_submission(conn, week_id, officer_id):
    return conn.execute("SELECT * FROM submissions WHERE week_id = ? AND officer_id = ?",
                        (week_id, officer_id)).fetchone()


def mark_submitted(conn, week_id, officer_id):
    conn.execute(
        """INSERT INTO submissions (week_id, officer_id, submitted_at) VALUES (?, ?, ?)
           ON CONFLICT (week_id, officer_id) DO UPDATE SET submitted_at = excluded.submitted_at""",
        (week_id, officer_id, now_iso()),
    )


# --------------------------------------------------------------------------
# Report wording (shared by the dashboard preview and the Word document)
# --------------------------------------------------------------------------

def officer_lines(a):
    if a["kind"] == "meeting":
        lines = []
        if a.get("chair_name"):
            lines.append(f"Chairperson: {a['chair_name']}")
        if a.get("secretary_name"):
            lines.append(f"Secretary: {a['secretary_name']}")
        return lines
    return list(a["officer_names"])


def counter_text(a):
    if a["done_count"] is not None and a["total_count"]:
        return f"{a['done_count']} of {a['total_count']}"
    return ""


def status_text(a):
    if a["report_status_text"].strip():
        return a["report_status_text"].strip()
    label = STATUS_LABELS.get(a["status"], "")
    progress = a["progress"].strip()
    counter = counter_text(a)
    if counter and counter not in progress:
        progress = f"{progress} ({counter} done)" if progress else f"{counter} done."
    if not label:
        return progress
    if not progress:
        return f"{label}."
    if progress.lower().startswith(label.lower().split()[0]):
        return progress
    return f"{label} – {progress}"


def next_action_text(a):
    text = a["next_action"].strip()
    if text:
        return text
    return "None" if (a["status"] or a["report_status_text"].strip()) else ""


def funding_text(a, section):
    if a["funded"]:
        return "Funded"
    return "Not funded" if section == "status" else "No funding required"


def is_reported(a):
    return bool(a["status"] or a["report_status_text"].strip())


def report_filename(week):
    _, end = week_dates(week)
    return f"Weekly Report {end.day}-{end.month:02d}-{end.year}.docx"


def report_context(conn, week):
    nxt = ensure_week(conn, week_monday(week) + timedelta(days=7))
    ws, we = week_dates(week)
    ns, ne = week_dates(nxt)
    status = load_activities(conn, week["id"])
    plan = load_activities(conn, nxt["id"])

    def lines(text):
        return [line for line in text.splitlines() if line.strip()] or [""]

    status_rows = [
        [[str(i)], lines(a["title"]), [a["department"]], officer_lines(a),
         lines(status_text(a)), lines(next_action_text(a)), [funding_text(a, "status")]]
        for i, a in enumerate(status, start=1)
    ]
    plan_rows = [
        [[str(i)], lines(a["title"]), [a["department"]], officer_lines(a),
         lines(a["target"]), lines(a["expected_output"]), [funding_text(a, "plan")]]
        for i, a in enumerate(plan, start=1)
    ]
    return {
        "reporting_range": fmt_range(ws, we),
        "reporting_end": fmt_day(we),
        "planning_range": fmt_range(ns, ne),
        "status_rows": status_rows,
        "plan_rows": plan_rows,
        "note": report_note(conn, week, nxt),
        "filename": report_filename(week),
    }


# --------------------------------------------------------------------------
# Dashboard checks
# --------------------------------------------------------------------------

def _short_list(titles, limit=4):
    shown = "; ".join(t.strip().rstrip(".") for t in titles[:limit])
    return shown + (f"; and {len(titles) - limit} more" if len(titles) > limit else "")


def week_warnings(conn, week, nxt):
    warnings = []
    status = load_activities(conn, week["id"])
    plan = load_activities(conn, nxt["id"])

    missing = [a["title"] for a in status if not is_reported(a)]
    if missing:
        warnings.append(f"{len(missing)} activit{'y has' if len(missing) == 1 else 'ies have'} "
                        f"no status yet: {_short_list(missing)}")
    no_target = [a["title"] for a in plan if not a["target"].strip()]
    if no_target:
        warnings.append(f"{len(no_target)} planned activit{'y has' if len(no_target) == 1 else 'ies have'} "
                        f"no target for the week: {_short_list(no_target)}")
    for ab in list_absences(conn, nxt["id"]):
        assigned = [a["title"] for a in plan if ab["officer_id"] in a["officer_ids"]]
        if assigned:
            warnings.append(f"{ab['name']} will be away next week "
                            f"({ABSENCE_LABELS.get(ab['reason'], 'away').lower()}) "
                            f"but is assigned to: {_short_list(assigned)}")
    prev = get_week(conn, week_monday(week) - timedelta(days=7))
    if prev and not prev["finalised_at"]:
        unreported = sum(1 for a in load_activities(conn, prev["id"]) if not is_reported(a))
        _, end = week_dates(prev)
        extra = f" and {unreported} activities have no status" if unreported else ""
        warnings.append(f"The report for the week ending {fmt_day(end)} was never finalised{extra}.")
    return warnings


def submission_tracker(conn, week, nxt):
    status = load_activities(conn, week["id"])
    plan = load_activities(conn, nxt["id"])
    away_now = {a["officer_id"]: a for a in list_absences(conn, week["id"])}
    rows = []
    for o in list_officers(conn):
        mine = [a for a in status if o["id"] in a["officer_ids"]]
        sub = get_submission(conn, week["id"], o["id"])
        rows.append({
            "officer": o,
            "activities": len(mine),
            "reported": sum(1 for a in mine if is_reported(a)),
            "planned": sum(1 for a in plan if o["id"] in a["officer_ids"]),
            "submitted_at": sub["submitted_at"] if sub else None,
            "away": away_now.get(o["id"]),
        })
    return rows


def status_counts(activities):
    counts = {code: 0 for code, _ in STATUSES}
    counts["none"] = 0
    for a in activities:
        if a["status"] in counts:
            counts[a["status"]] += 1
        elif not is_reported(a):
            counts["none"] += 1
    return counts


# --------------------------------------------------------------------------
# Officer home, history and the report archive
# --------------------------------------------------------------------------

# Three states used by the home chart and the history filter.
STATE_GROUPS = [("done", "Completed"), ("progress", "In progress"), ("missed", "Not done")]
STATE_GROUP_LABELS = dict(STATE_GROUPS)
_GROUP_OF = {"completed": "done", "ongoing": "progress", "partial": "progress",
             "not_started": "progress", "not_undertaken": "missed"}


def state_group(a):
    """done / progress / missed. An activity with no update counts as missed."""
    return _GROUP_OF.get(a["status"], "missed")


def officer_weeks(conn, officer_id, upto_monday, limit=None):
    """The officer's weeks (newest first) up to `upto_monday`, each with their
    activities, a count per state group and when they submitted."""
    out = []
    for w in conn.execute("SELECT * FROM weeks WHERE monday <= ? ORDER BY monday DESC",
                          (upto_monday.isoformat(),)):
        mine = load_activities(conn, w["id"], officer_id=officer_id)
        if not mine:
            continue
        groups = {code: 0 for code, _ in STATE_GROUPS}
        for a in mine:
            groups[state_group(a)] += 1
        sub = get_submission(conn, w["id"], officer_id)
        out.append({"week": w, "activities": mine, "groups": groups,
                    "submitted_at": sub["submitted_at"] if sub else None})
        if limit and len(out) >= limit:
            break
    return out


def officer_overview(conn, officer_id, monday):
    """Everything the officer's home page shows: this week, next week, recent
    weeks and a few headline numbers."""
    week = ensure_week(conn, monday)
    nxt = ensure_week(conn, monday + timedelta(days=7))
    now = load_activities(conn, week["id"], officer_id=officer_id)
    plan = load_activities(conn, nxt["id"], officer_id=officer_id)
    recent = officer_weeks(conn, officer_id, monday - timedelta(days=7), limit=6)
    sub = get_submission(conn, week["id"], officer_id)
    return {
        "week": week, "nxt": nxt,
        "now": now, "plan": plan, "recent": recent,
        "reported": sum(1 for a in now if is_reported(a)),
        "submitted_at": sub["submitted_at"] if sub else None,
        "carried": sum(1 for a in plan if a["parent_id"]),
        "completed_4w": sum(r["groups"]["done"] for r in recent[:4]),
        "away": get_absence(conn, nxt["id"], officer_id),
        "chart_max": max([sum(r["groups"].values()) for r in recent] or [1]),
    }


def report_archive(conn, upto_monday):
    """Weeks that have a report, newest first, with how complete each one is."""
    officers = len(list_officers(conn))
    rows = []
    for w in conn.execute("SELECT * FROM weeks WHERE monday <= ? ORDER BY monday DESC",
                          (upto_monday.isoformat(),)):
        acts = load_activities(conn, w["id"])
        if not acts:
            continue
        subs = conn.execute("SELECT COUNT(*) FROM submissions WHERE week_id = ?",
                            (w["id"],)).fetchone()[0]
        original = conn.execute("SELECT * FROM report_files WHERE week_id = ? "
                                "ORDER BY id DESC LIMIT 1", (w["id"],)).fetchone()
        rows.append({"week": w, "activities": len(acts),
                     "reported": sum(1 for a in acts if is_reported(a)),
                     "submissions": subs, "officers": officers,
                     "filename": report_filename(w), "original": original})
    return rows
