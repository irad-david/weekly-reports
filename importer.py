"""Reads the office's weekly report .docx files into the database.

Each report holds the status of one week and the plan for the next. Applying a
report makes the database match it: the reporting week's activities take the
report's status table, and the planning week's activities take its plan
(unless that week already has its own status, which then wins). Activities are
matched by title, so applying a report again, or a corrected copy of it,
updates the week instead of adding duplicates. The same code serves
`manage.py import` and the upload page.
"""
import difflib
import os
import re
import secrets
import shutil
import sqlite3
from datetime import date, timedelta

from docx import Document
from werkzeug.security import generate_password_hash

import models as m

_MONTHS = {name.lower(): i for i, name in enumerate(m.MONTHS, start=1)}
_MONTHS.update({name[:3].lower(): i for i, name in enumerate(m.MONTHS, start=1)})
_MONTHS["sept"] = 9

_DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
RANGE_RE = re.compile(
    _DAY + r"(?:\s+([A-Za-z]+)\.?,?)?(?:\s+(\d{4}))?\s*(?:[–—-]+|to)\s*"
    + _DAY + r"\s+([A-Za-z]+)\.?,?\s+(\d{4})", re.I)
DAY_RE = re.compile(_DAY + r"\s+([A-Za-z]+)\.?,?\s+(\d{4})", re.I)

# Header words that identify a column, checked in this order ("Funding
# Status" is the funding column, not the status one).
_COLUMN_WORDS = [
    ("funding", ("fund",)),
    ("title", ("activit",)),
    ("department", ("depart", "directorate")),
    ("officers", ("officer", "responsib")),
    ("col5", ("pending", "next", "output")),
    ("col4", ("status", "progress", "target")),
]
_DEFAULT_COLUMNS = {"title": 1, "department": 2, "officers": 3, "col4": 4, "col5": 5,
                    "funding": 6}


class ReportError(ValueError):
    """A report that cannot be read. The message is shown to the user."""


def _month(name):
    try:
        return _MONTHS[name.lower()]
    except KeyError:
        raise ReportError(f"Unknown month '{name}'") from None


def parse_range(text):
    match = RANGE_RE.search(text)
    if not match:
        raise ReportError(f"No date range found in '{text.strip()}'")
    d1, mon1, y1, d2, mon2, y2 = match.groups()
    m2, y2 = _month(mon2), int(y2)
    m1 = _month(mon1) if mon1 else m2
    y1 = int(y1) if y1 else (y2 if m1 <= m2 else y2 - 1)
    try:
        return date(y1, m1, int(d1)), date(y2, m2, int(d2))
    except ValueError:
        raise ReportError(f"'{match.group(0)}' is not a valid date range") from None


def parse_day(text):
    match = DAY_RE.search(text)
    if not match:
        raise ReportError(f"No date found in '{text.strip()}'")
    d, mon, y = match.groups()
    try:
        return date(int(y), _month(mon), int(d))
    except ValueError:
        raise ReportError(f"'{match.group(0)}' is not a valid date") from None


def _cell_lines(cell):
    return [p.text.strip() for p in cell.paragraphs if p.text.strip()]


def _cells(row):
    cells, seen = [], set()
    for cell in row.cells:
        if id(cell._tc) not in seen:
            seen.add(id(cell._tc))
            cells.append(_cell_lines(cell))
    return cells


def _column(label):
    label = label.lower()
    for key, words in _COLUMN_WORDS:
        if any(w in label for w in words):
            return key
    return None


def _table_rows(table):
    """The table's activities as dicts. Columns are found by their header, so
    a report with a column added, dropped or moved still reads correctly."""
    rows = [_cells(r) for r in table.rows]
    if not rows:
        return []
    header = rows[0]
    cols = {}
    for i, lines in enumerate(header):
        key = _column(" ".join(lines))
        if key and key not in cols:
            cols[key] = i
    if "title" not in cols:
        cols = _DEFAULT_COLUMNS
    out = []
    for cells in rows[1:]:
        if len(cells) == 1 or cells == header:   # section label or repeated header
            continue

        def get(key):
            i = cols.get(key)
            return cells[i] if i is not None and i < len(cells) else []

        title = " ".join(get("title"))
        if not title.strip() or _norm(title) == "no activities recorded":
            continue
        out.append({
            "title": title,
            "department": " ".join(get("department")),
            "officers": get("officers"),
            "col4": "\n".join(get("col4")),
            "col5": "\n".join(get("col5")),
            "funding": " ".join(get("funding")),
        })
    return out


def _report_weeks(texts, name):
    """(reporting range, planning range) from the line under the title, or
    failing that from the section headings or the file name."""
    subtitle = next((t for t in texts if re.search(r"reporting\s+week", t, re.I)), "")
    parts = re.split(r"planning\s+week", subtitle, maxsplit=1, flags=re.I)
    if len(parts) == 2:
        return parse_range(parts[0]), parse_range(parts[1])
    ending = next((t for t in texts if re.search(r"week\s+ending", t, re.I)), "")
    file_date = re.search(r"(\d{1,2})-(\d{1,2})-(\d{4})", name)
    if ending:
        end = parse_day(ending[re.search(r"week\s+ending", ending, re.I).end():])
    elif file_date:
        d, mo, y = (int(x) for x in file_date.groups())
        end = date(y, mo, d)
    else:
        raise ReportError("Could not find the reporting week. The report needs the line "
                          "'Reporting Week: … | Planning Week: …' under its title.")
    reporting = (m.working_span(m.monday_of(end))[0], end)
    planned = next((t for t in texts if re.search(r"planned\s+activities\s+for", t, re.I)), "")
    planning = (parse_range(planned) if RANGE_RE.search(planned)
                else m.working_span(m.monday_of(end) + timedelta(days=7)))
    return reporting, planning


def read_report(path, name=None):
    """Read one report. Raises ReportError, naming the file, if it cannot."""
    name = name or os.path.basename(str(path))
    try:
        doc = Document(path)
    except Exception:
        raise ReportError(f"{name}: not a Word .docx file. Open it in Word and save it "
                          "as a Word Document (.docx).") from None
    if len(doc.tables) < 2:
        raise ReportError(f"{name}: expected two tables (the status report and the planned "
                          f"activities) but found {len(doc.tables)}.")
    texts = [p.text for p in doc.paragraphs]
    try:
        reporting, planning = _report_weeks(texts, name)
    except ReportError as e:
        raise ReportError(f"{name}: {e}") from None
    for label, (start, end) in (("reporting", reporting), ("planning", planning)):
        if start > end or m.monday_of(start) != m.monday_of(end):
            raise ReportError(f"{name}: the {label} week ({m.fmt_range(start, end)}) must "
                              "start and end within one Monday-to-Sunday week.")
    note = next((t.strip() for t in texts if t.strip().lower().startswith("note:")), "")
    return {
        "path": str(path),
        "name": name,
        "reporting": reporting,
        "planning": planning,
        "status_rows": _table_rows(doc.tables[0]),
        "plan_rows": _table_rows(doc.tables[1]),
        "note": note[len("note:"):].strip(),
    }


def _norm(text):
    return " ".join(text.lower().replace("–", "-").split()).rstrip(".")


def _is_meeting(row):
    return bool(re.search(r"chair", "\n".join(row["officers"]), re.I))


def _pair(rows, activities):
    """Match report rows to a week's activities by title: {row index: activity}.
    The closest titles are paired first and each activity is used once."""
    scored = []
    for i, row in enumerate(rows):
        for a in activities:
            ratio = difflib.SequenceMatcher(None, _norm(row["title"]), _norm(a["title"])).ratio()
            if _is_meeting(row) and a["kind"] == "meeting":
                ratio = max(ratio, 0.9)
            if ratio >= 0.6:
                scored.append((ratio, i, a))
    pairs, used = {}, set()
    for _, i, a in sorted(scored, key=lambda s: -s[0]):
        if i not in pairs and a["id"] not in used:
            pairs[i] = a
            used.add(a["id"])
    return pairs


def infer_status(text):
    t = text.lower()
    if not t.strip():
        return ""
    if "not undertaken" in t or "no further" in t or "not conducted" in t:
        return "not_undertaken"
    if "partially" in t:
        return "partial"
    if "ongoing" in t or "in progress" in t or "pending" in t:
        return "ongoing"
    if "completed" in t or "was held" in t or t.startswith(("held", "convened", "supervised")):
        return "completed"
    return "ongoing"


def _is_funded(text):
    t = text.lower()
    return "fund" in t and "not" not in t and "no fund" not in t


def _changes():
    return {"updated": [], "added": [], "removed": [], "unreported": []}


class Importer:
    def __init__(self, conn, log=print, user_id=None):
        self.conn = conn
        self.log = log
        self.user_id = user_id
        self.new_officers = []

    def officer_id(self, name):
        name = " ".join(name.split()).strip(" .")
        words = {w.strip(".").lower() for w in name.split()}
        officers = self.conn.execute("SELECT id, name FROM officers").fetchall()
        for o in officers:
            if set(o["name"].lower().split()) == words:
                return o["id"]
        # "Alex" or "Baker S." still find the one officer they fit.
        full = {w for w in words if len(w) > 2}
        hits = [o for o in officers if full and full <= set(o["name"].lower().split())]
        if len(hits) == 1:
            return hits[0]["id"]
        base = re.sub(r"[^a-z0-9]", "", name.split()[-1].lower()) or "officer"
        username, n = base, 1
        while self.conn.execute("SELECT 1 FROM officers WHERE username = ?", (username,)).fetchone():
            n += 1
            username = f"{base}{n}"
        cur = self.conn.execute(
            "INSERT INTO officers (name, username, password_hash) VALUES (?, ?, ?)",
            (name, username, generate_password_hash(secrets.token_urlsafe(16))),
        )
        self.new_officers.append(name)
        self.log(f"  added officer '{name}' (username '{username}'); "
                 "set a password from the Admin page")
        return cur.lastrowid

    def parse_people(self, lines):
        text = "\n".join(lines)
        if re.search(r"chair", text, re.I):
            chair = re.search(r"Chair(?:person)?\s*:\s*([^\n/;]+)", text, re.I)
            sec = re.search(r"Secretary\s*:\s*([^\n/;]+)", text, re.I)
            chair_id = self.officer_id(chair.group(1)) if chair else None
            sec_id = self.officer_id(sec.group(1)) if sec else None
            return "meeting", [chair_id, sec_id], chair_id, sec_id
        names = [p.strip() for p in re.split(r"[;,/&\n]|\band\b", text) if p.strip(" .")]
        return "normal", [self.officer_id(n) for n in names], None, None

    def _row_fields(self, row):
        """(officer ids, activity fields) shared by both tables."""
        kind, ids, chair_id, sec_id = self.parse_people(row["officers"])
        return ids, dict(
            title=row["title"], kind=kind, chair_id=chair_id, secretary_id=sec_id,
            department=m.ensure_department(self.conn, row["department"] or m.DEPARTMENTS[0]),
            funded=int(_is_funded(row["funding"])),
        )

    def _sync(self, week, rows, section):
        """Make the week's activities match the report's rows."""
        existing = m.load_activities(self.conn, week["id"])
        pairs = _pair(rows, existing)
        changes = _changes()
        for i, row in enumerate(rows):
            ids, fields = self._row_fields(row)
            fields["seq"] = i + 1
            kind, title = fields["kind"], fields["title"]
            a = pairs.get(i)
            if section == "plan":
                fields.update(target=row["col4"], expected_output=row["col5"])
            else:
                status_raw, next_raw = row["col4"], row["col5"]
                # A status cell that just repeats the plan's target means the
                # status was never filled in.
                if a and a["target"].strip() and _norm(status_raw) == _norm(a["target"]):
                    changes["unreported"].append(title)
                    status_raw = next_raw = ""
                next_action = next_raw.strip()
                if next_action.lower() in ("none", "n/a", "-"):
                    next_action = ""
                fields.update(status=infer_status(status_raw), progress=status_raw,
                              report_status_text=status_raw, next_action=next_action)
            if a:
                m.update_activity(self.conn, a["id"], self.user_id, **fields)
                if kind != "meeting":
                    m.set_activity_officers(self.conn, a["id"], ids)
                changes["updated"].append(title)
            else:
                m.create_activity(self.conn, week["id"], self.user_id, officer_ids=ids, **fields)
                changes["added"].append(title)
        matched = {a["id"] for a in pairs.values()}
        for a in existing:
            if a["id"] not in matched:
                m.delete_activity(self.conn, a["id"])
                changes["removed"].append(a["title"])
        return changes

    def _merge_plan(self, week, rows, add):
        """For a week that already has status: keep every activity and what was
        reported on it, only filling in missing targets and expected outputs,
        and (if `add`) add the planned activities that are not there yet."""
        existing = m.load_activities(self.conn, week["id"])
        pairs = _pair(rows, existing)
        changes = _changes()
        for i, row in enumerate(rows):
            a = pairs.get(i)
            if a:
                fields = {}
                if not a["target"].strip() and row["col4"].strip():
                    fields["target"] = row["col4"]
                if not a["expected_output"].strip() and row["col5"].strip():
                    fields["expected_output"] = row["col5"]
                if fields:
                    m.update_activity(self.conn, a["id"], self.user_id, **fields)
                    changes["updated"].append(a["title"])
            elif add:
                ids, fields = self._row_fields(row)
                m.create_activity(self.conn, week["id"], self.user_id, officer_ids=ids,
                                  target=row["col4"], expected_output=row["col5"], **fields)
                changes["added"].append(row["title"])
        return changes

    def apply(self, report):
        """Apply one report and return a summary of what changed."""
        self.new_officers = []
        (rs, re_), (ps, pe) = report["reporting"], report["planning"]
        monday, plan_monday = m.monday_of(rs), m.monday_of(ps)
        summary = {"name": report["name"], "path": report["path"], "monday": monday,
                   "reporting": (rs, re_), "planning": (ps, pe), "status": None,
                   "plan": None, "plan_mode": None, "finalised": False, "warnings": []}
        warn = summary["warnings"].append
        if plan_monday != monday + timedelta(days=7):
            warn(f"The planning week ({m.fmt_range(ps, pe)}) is not the week after the "
                 "reporting week.")

        week = m.ensure_week(self.conn, monday)
        self.conn.execute("UPDATE weeks SET start_date = ?, end_date = ?, note = ? WHERE id = ?",
                          (rs.isoformat(), re_.isoformat(), report["note"], week["id"]))
        if report["status_rows"]:
            summary["status"] = self._sync(week, report["status_rows"], "status")
            if summary["status"]["unreported"]:
                n = len(summary["status"]["unreported"])
                warn(f"{n} status row{'s repeat' if n > 1 else ' repeats'} the plan's target "
                     "instead of reporting progress, so the week is left open for officers "
                     "to fill in.")
        else:
            warn("The status table is empty, so the week's activities were left as they are.")
        unreported = [a for a in m.load_activities(self.conn, week["id"]) if not m.is_reported(a)]
        if report["status_rows"] and not unreported:
            self.conn.execute(
                "UPDATE weeks SET finalised_at = COALESCE(finalised_at, ?), "
                "finalised_by = COALESCE(finalised_by, ?) WHERE id = ?",
                (m.now_iso(), self.user_id, week["id"]))
            summary["finalised"] = True

        # The planning week is replaced by the plan, unless it already has
        # status: then a finalised week only gets missing targets, and a week
        # officers are still reporting on also gets the missing activities.
        nxt = m.ensure_week(self.conn, plan_monday)
        has_status = any(m.is_reported(a) for a in m.load_activities(self.conn, nxt["id"]))
        if not report["plan_rows"]:
            warn("The plan table is empty, so the next week was left as it is.")
        elif nxt["finalised_at"]:
            summary["plan_mode"] = "fill"
            summary["plan"] = self._merge_plan(nxt, report["plan_rows"], add=False)
        elif has_status:
            summary["plan_mode"] = "merge"
            summary["plan"] = self._merge_plan(nxt, report["plan_rows"], add=True)
        else:
            summary["plan_mode"] = "replace"
            self.conn.execute("UPDATE weeks SET start_date = ?, end_date = ? WHERE id = ?",
                              (ps.isoformat(), pe.isoformat(), nxt["id"]))
            summary["plan"] = self._sync(nxt, report["plan_rows"], "plan")
        summary["new_officers"] = list(self.new_officers)
        return summary


def summary_lines(s):
    """A summary from Importer.apply as lines of text, for the command line."""
    def counts(c):
        return (f"{len(c['updated'])} updated, {len(c['added'])} added, "
                f"{len(c['removed'])} removed")
    lines = [f"Week ending {m.fmt_day(s['reporting'][1])} ({s['name']})"]
    if s["status"]:
        lines.append(f"  status: {counts(s['status'])}"
                     + ("; finalised" if s["finalised"] else ""))
    plan = s["plan"]
    if s["plan_mode"] == "replace":
        lines.append(f"  plan for {m.fmt_range(*s['planning'])}: {counts(plan)}")
    elif s["plan_mode"] == "merge":
        lines.append(f"  plan for {m.fmt_range(*s['planning'])}: officers are reporting on that "
                     f"week, so nothing there is changed or removed; {len(plan['added'])} "
                     f"planned activities added, {len(plan['updated'])} missing targets filled in")
    elif s["plan_mode"] == "fill":
        lines.append(f"  plan for {m.fmt_range(*s['planning'])}: that week is finalised; "
                     f"{len(plan['updated'])} missing targets filled in")
    for c in (s["status"], s["plan"]):
        for title in (c or {}).get("removed", []):
            lines.append(f"    removed: {title}")
    lines += [f"  new officer: {name}" for name in s["new_officers"]]
    lines += [f"  WARNING: {w}" for w in s["warnings"]]
    return lines


def apply_reports(conn, reports, log=print, user_id=None):
    """Apply reports oldest first, so each week's plan is in place before its
    status arrives. Returns one summary per report."""
    importer = Importer(conn, log, user_id)
    summaries, seen = [], set()
    for report in sorted(reports, key=lambda r: r["reporting"][0]):
        summary = importer.apply(report)
        conn.commit()
        if summary["monday"] in seen:
            summary["warnings"].append("Another report in this upload is for the same week; "
                                       "this one comes later in the list, so it wins.")
        seen.add(summary["monday"])
        for line in summary_lines(summary):
            log(line)
        summaries.append(summary)
    return summaries


def preview_reports(conn, reports, user_id=None):
    """What apply_reports would change, worked out on a copy of the database."""
    copy = sqlite3.connect(":memory:")
    try:
        conn.backup(copy)
        copy.row_factory = sqlite3.Row
        copy.execute("PRAGMA foreign_keys = ON")
        return apply_reports(copy, reports, log=lambda *_: None, user_id=user_id)
    finally:
        copy.close()


def keep_originals(conn, summaries, folder, user_id=None, move=False):
    """Store each applied report's file with its week, for the Reports page."""
    os.makedirs(folder, exist_ok=True)
    for s in summaries:
        stored = f"{s['monday'].isoformat()}-{secrets.token_hex(4)}.docx"
        (shutil.move if move else shutil.copyfile)(s["path"], os.path.join(folder, stored))
        conn.execute("INSERT INTO report_files (week_id, filename, stored_name, uploaded_by, "
                     "uploaded_at) VALUES (?, ?, ?, ?, ?)",
                     (m.get_week(conn, s["monday"])["id"], s["name"], stored, user_id,
                      m.now_iso()))
    conn.commit()


def import_reports(conn, paths, log=print, user_id=None):
    return apply_reports(conn, [read_report(p) for p in paths], log, user_id)
