"""End-to-end test of one weekly cycle: officers report and plan, the senior
officer reviews and downloads the Word report.

Run from the app folder:  python -m unittest discover tests
"""
import io
import os
import re
import sys
import tempfile
import unittest
from argparse import Namespace
from datetime import date

from docx import Document

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP_DIR)

import models as m  # noqa: E402
from app import create_app  # noqa: E402
from importer import Importer, import_reports, parse_range, read_report  # noqa: E402
from manage import cmd_init  # noqa: E402
from report import build_report  # noqa: E402

TEMPLATE = os.path.join(APP_DIR, "report_template.docx")


PASSWORD = "Example-start-1"


def table_rows(doc, index):
    rows = []
    for row in doc.tables[index].rows[1:]:
        cells, seen = [], set()
        for cell in row.cells:
            if id(cell._tc) not in seen:
                seen.add(id(cell._tc))
                cells.append(cell.text)
        rows.append(cells)
    return rows


class AppTestCase(unittest.TestCase):
    TODAY = date(2026, 10, 6)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db = os.path.join(self.tmp.name, "test.db")
        self.app = create_app({"DATABASE": db, "TESTING": True, "TODAY": self.TODAY})
        self.app.instance_path = self.tmp.name   # uploads go here, not the real instance
        conn = m.connect(db)
        cmd_init(conn, Namespace(password=PASSWORD))
        conn.close()
        self.db = db

    def tearDown(self):
        self.tmp.cleanup()

    # -- helpers ----------------------------------------------------------
    def csrf(self, client, path):
        html = client.get(path).get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def login(self, username, new_password="Example-changed-1"):
        client = self.app.test_client()
        token = self.csrf(client, "/login")
        r = client.post("/login", data={"csrf_token": token, "username": username,
                                        "password": PASSWORD})
        self.assertEqual(r.status_code, 302)
        r = client.get("/my")
        self.assertIn("/password", r.headers["Location"], "first sign-in must change password")
        token = self.csrf(client, "/password")
        r = client.post("/password", data={"csrf_token": token, "current": PASSWORD,
                                           "new": new_password, "confirm": new_password})
        self.assertEqual(r.status_code, 302)
        return client

    def conn(self):
        return m.connect(self.db)


class WeeklyCycleTest(AppTestCase):
    def setUp(self):
        super().setUp()
        conn = self.conn()
        import_reports(conn, sample_reports(self.tmp.name), log=lambda *_: None)
        conn.close()

    def test_weekly_cycle(self):
        conn = self.conn()
        chris = conn.execute("SELECT id FROM officers WHERE username='chris'").fetchone()["id"]
        week = m.get_week(conn, date(2026, 10, 5))
        self.assertEqual((week["start_date"], week["end_date"]), ("2026-10-05", "2026-10-08"),
                         "9 October (Independence Day) is not a working day")
        mine = m.load_activities(conn, week["id"], officer_id=chris)
        conn.close()
        self.assertEqual(len(mine), 5)

        # Officer fills in the week.
        client = self.login("chris")
        page = client.get("/my").get_data(as_text=True)
        self.assertIn("Complete Household Survey data collection", page)
        fish = next(a for a in mine if a["title"].startswith("Complete Household"))
        others = [a for a in mine if a is not fish]
        data = {"csrf_token": self.csrf(client, "/my"), "action": "submit"}
        for a in others:
            data[f"s-{a['id']}-status"] = "completed"
            data[f"s-{a['id']}-progress"] = "Done as planned."
            data[f"s-{a['id']}-next"] = ""
        data.update({
            f"s-{fish['id']}-status": "ongoing",
            f"s-{fish['id']}-progress": "Data collected in Riverside.",
            f"s-{fish['id']}-done": "4", f"s-{fish['id']}-total": "5",
            f"s-{fish['id']}-next": "Collect data from the last district.",
            f"s-{fish['id']}-carry": "1",
            f"s-{fish['id']}-ctitle": "",
            f"s-{fish['id']}-ctarget": "Collect data from Meadow.",
            f"s-{fish['id']}-coutput": "Complete Household Survey returns.",
            "new-0-section": "plan", "new-0-title": "Review Riverside District Annual Statistical Abstract.",
            "new-0-dept": "Local Government Statistics", "new-0-funded": "0",
            "new-0-target": "Complete the review and consolidate comments.",
            "new-0-output": "Reviewed abstract with consolidated comments.",
            "away": "1", "away_reason": "leave", "away_note": "",
        })
        r = client.post("/my", data=data, follow_redirects=True)
        self.assertIn("Submitted. Thank you!", r.get_data(as_text=True))

        # Officers cannot open the dashboard.
        self.assertEqual(client.get("/dashboard").status_code, 403)
        # Forms without the CSRF token are refused.
        self.assertEqual(client.post("/my", data={"action": "save"}).status_code, 400)

        # Senior officer reviews and downloads.
        senior = self.login("alex")
        dash = senior.get("/dashboard").get_data(as_text=True)
        self.assertIn("Carter Chris will be on official leave during the week.", dash)
        self.assertIn("Carter Chris will be away next week", dash)
        preview = senior.get("/week/2026-10-05/preview").get_data(as_text=True)
        self.assertIn("1. Status Report for the Week Ending 8 October 2026", preview)
        self.assertIn("Ongoing – Data collected in Riverside. (4 of 5 done)", preview)
        self.assertIn("Funding<br>Status", preview)          # header read from the template
        self.assertIn("Note:</strong> <strong>Carter Chris will be on official leave", preview)
        self.assertEqual(client.get("/week/2026-10-05/preview").status_code, 403)

        r = senior.get("/week/2026-10-05/report.docx")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Weekly Report 8-10-2026.docx",
                      r.headers["Content-Disposition"])
        doc = Document(io.BytesIO(r.data))
        anchors = doc.element.body.findall(".//{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}anchor")
        self.assertEqual(len(anchors), 1, "Logo floats top left")
        self.assertIn('class="doc-logo"', preview)
        text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("Reporting Week: 5 October – 8 October 2026", text)
        self.assertIn("Planning Week: 12 October – 16 October 2026", text)
        self.assertIn("1. Status Report for the Week Ending 8 October 2026", text)
        self.assertIn("Note: Carter Chris will be on official leave during the week.", text)

        status = table_rows(doc, 0)
        fish_row = next(r for r in status if r[1].startswith("Complete Household"))
        self.assertEqual(fish_row[4], "Ongoing – Data collected in Riverside. (4 of 5 done)")
        self.assertEqual(fish_row[5], "Collect data from the last district.")

        plan = table_rows(doc, 1)
        titles = [r[1] for r in plan]
        self.assertEqual(titles[0], "Collect data from the last district.")   # carried over
        self.assertIn("Review Riverside District Annual Statistical Abstract.", titles)
        self.assertEqual(titles[-1], "Coordinate Regional Office activities to support timely "
                                     "implementation of planned programmes.")
        meeting = next(r for r in plan if "meeting" in r[1])
        # Dana chaired last; Alex is next on the rota, then Fran.
        self.assertEqual(meeting[3], "Chairperson: Archer Alex\nSecretary: Foster Fran")

        # Finalising locks the week for officers.
        token = self.csrf(senior, "/dashboard")
        senior.post("/week/2026-10-05/settings", data={"csrf_token": token, "action": "finalise"})
        r = client.post("/my", data={"csrf_token": self.csrf(client, "/my"), "action": "save"},
                        follow_redirects=True)
        self.assertIn("has been finalised", r.get_data(as_text=True))

        # Unticking "continue" removes the carried-over row (when reopened).
        senior.post("/week/2026-10-05/settings",
                    data={"csrf_token": self.csrf(senior, "/dashboard"), "action": "reopen"})
        data["csrf_token"] = self.csrf(client, "/my")
        data["action"] = "save"
        del data[f"s-{fish['id']}-carry"]
        for key in [k for k in data if k.startswith("new-")]:
            del data[key]
        client.post("/my", data=data)
        conn = self.conn()
        self.assertIsNone(conn.execute("SELECT 1 FROM activities WHERE parent_id = ?",
                                       (fish["id"],)).fetchone())
        conn.close()

        # Feedback: officers send, seniors see everything and can tick it off.
        client.post("/feedback", data={"csrf_token": self.csrf(client, "/feedback"),
                                       "topic": "My week page", "message": "Add a copy-last-week button."})
        self.assertIn("Add a copy-last-week button.", senior.get("/feedback").get_data(as_text=True))

        # Home leads with this week and next week; history and the archive work.
        home = client.get("/home").get_data(as_text=True)
        self.assertIn("This week, 5 October – 8 October 2026", home)
        self.assertIn("Next week, 12 October – 16 October 2026", home)
        self.assertIn("My last", home)                      # personal weekly chart
        self.assertEqual(client.get("/").headers["Location"], "/home")
        hist = client.get("/history").get_data(as_text=True)
        self.assertIn("Complete Household Survey data collection", hist)
        self.assertIn("Week ending 25 September 2026", hist)  # imported history
        done_only = client.get("/history?state=done").get_data(as_text=True)
        self.assertNotIn("Complete Household Survey data collection", done_only)
        self.assertEqual(client.get("/reports").status_code, 403)
        archive = senior.get("/reports").get_data(as_text=True)
        self.assertIn("Weekly Report 25-09-2026.docx", archive)
        self.assertIn("The office this week", senior.get("/home").get_data(as_text=True))

        # The other pages render.
        for path in ("/admin", "/dashboard?week=2026-09-21", "/my?week=2026-09-28",
                     f"/activity/{fish['id']}", "/week/2026-10-05/add?section=plan",
                     "/feedback", "/history", "/password"):
            self.assertEqual(senior.get(path).status_code, 200, path)


def row(i, title, officers, col4, col5, funding="Not funded"):
    return [[str(i)], [title], ["Local Government Statistics"], officers, [col4], [col5], [funding]]


def manual_report(reporting, planning, status_rows, plan_rows, note=""):
    """A report as an officer would make it in Word from the office template."""
    return build_report(TEMPLATE, {
        "reporting_range": m.fmt_range(*reporting), "reporting_end": m.fmt_day(reporting[1]),
        "planning_range": m.fmt_range(*planning), "status_rows": status_rows,
        "plan_rows": plan_rows, "note": note,
    })


WEEK_40 = ((date(2026, 9, 28), date(2026, 10, 2)), (date(2026, 10, 5), date(2026, 10, 8)))
STATUS_40 = [
    row(1, "Clean data for Northern and Southern sub-regions.", ["Alex"],
        "Completed. Cleaned data shared with Head Office.", "None"),
    row(2, "Hold the weekly Regional Office meeting.",
        ["Chairperson: Dalton Dana", "Secretary: Carter Chris"], "Meeting was held.", "None"),
    row(3, "Visit Lakeside District.", ["Hughes Pat"], "Ongoing – 2 of 3 sub-counties visited.",
        "Visit the last sub-county."),
]
PLAN_40 = [
    row(1, "Visit the last sub-county in Lakeside.", ["Carter Chris"], "Complete the visit.",
        "Visit report.", "Funded"),
    row(2, "Conduct routine maintenance of IT equipment.", ["Baker Sam"],
        "Clean and inspect the office computers.", "Updated inspection record.",
        "No funding required"),
]


def sample_reports(folder):
    """Two made-up past reports, for the weeks before 5 October 2026."""
    chris = ["Carter Chris"]
    meeting = "Hold the weekly Regional Office internal meeting."
    week_39 = (date(2026, 9, 21), date(2026, 9, 25))
    plan_40 = [row(1, "Start Household Survey data collection.", chris,
                   "Visit three districts.", "Survey returns.", "Funded"),
               row(2, meeting, ["Chairperson: Carter Chris", "Secretary: Dalton Dana"],
                   "Review progress.", "Minutes.")]
    status_39 = [row(1, "Review Hilltop District abstract.", chris, "Completed.", "None")]
    status_40 = [row(1, "Start Household Survey data collection.", chris,
                     "Ongoing – 3 of 5 districts visited.", "Visit the last two districts.", "Funded"),
                 row(2, meeting, ["Chairperson: Carter Chris", "Secretary: Dalton Dana"],
                     "Meeting was held.", "None")]
    plan_41 = [row(1, "Complete Household Survey data collection in the remaining districts.",
                   chris, "Visit two districts.", "Survey returns.", "Funded")]
    plan_41 += [row(i, f"Review sample file {i}.", chris, "Finish the review.", "Reviewed file.")
                for i in range(2, 6)]
    plan_41.append(row(6, meeting, ["Chairperson: Dalton Dana", "Secretary: Archer Alex"],
                       "Review progress.", "Minutes."))
    paths = []
    for name, data in (
            ("Weekly Report 25-09-2026.docx", manual_report(week_39, WEEK_40[0], status_39, plan_40)),
            ("Weekly Report 2-10-2026.docx", manual_report(*WEEK_40, status_40, plan_41))):
        paths.append(os.path.join(folder, name))
        with open(paths[-1], "wb") as fh:
            fh.write(data)
    return paths


class UploadTest(AppTestCase):
    TODAY = date(2026, 10, 14)

    def upload(self, client, files):
        token = self.csrf(client, "/reports/upload")
        return client.post("/reports/upload", content_type="multipart/form-data", data={
            "csrf_token": token, "files": [(io.BytesIO(data), name) for name, data in files]})

    def confirm(self, client, preview):
        token = re.search(r"/reports/upload/([0-9a-f]{32})", preview.get_data(as_text=True))
        r = client.post(f"/reports/upload/{token.group(1)}",
                        data={"csrf_token": self.csrf(client, "/reports")})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["Location"], "/reports")

    def week_activities(self, monday):
        conn = self.conn()
        week = m.get_week(conn, monday)
        acts = m.load_activities(conn, week["id"]) if week else []
        conn.close()
        return week, acts

    def test_upload_preview_then_import(self):
        senior = self.login("alex")
        data = manual_report(*WEEK_40, STATUS_40, PLAN_40, note="Carter Chris will attend a training.")
        name = "Weekly Report 2-10-2026.docx"

        preview = self.upload(senior, [(name, data)])
        self.assertEqual(preview.status_code, 200)
        page = preview.get_data(as_text=True)
        self.assertIn("Check before importing", page)
        self.assertIn("Week ending 2 October 2026", page)
        self.assertIn("Will be finalised", page)
        self.assertIn("New officer: Hughes Pat", page)
        week, _ = self.week_activities(date(2026, 9, 28))
        self.assertIsNone(week, "the preview must not change the database")

        officer = self.login("chris")
        self.assertEqual(officer.get("/reports/upload").status_code, 403)

        self.confirm(senior, preview)
        week, acts = self.week_activities(date(2026, 9, 28))
        self.assertTrue(week["finalised_at"])
        self.assertEqual(week["note"], "Carter Chris will attend a training.")
        self.assertEqual([a["title"] for a in acts], [r[1][0] for r in STATUS_40])
        self.assertEqual(acts[0]["officer_names"], ["Archer Alex"])   # "Alex" recognised
        self.assertEqual(acts[0]["status"], "completed")
        self.assertEqual((acts[1]["kind"], acts[1]["chair_name"], acts[1]["secretary_name"]),
                         ("meeting", "Dalton Dana", "Carter Chris"))
        self.assertEqual(acts[2]["next_action"], "Visit the last sub-county.")

        nxt, plan = self.week_activities(date(2026, 10, 5))
        self.assertEqual((nxt["start_date"], nxt["end_date"]), ("2026-10-05", "2026-10-08"))
        self.assertEqual([a["title"] for a in plan], [r[1][0] for r in PLAN_40])
        self.assertIsNotNone(plan[1]["recurring_id"], "matched to the recurring IT activity")
        self.assertEqual(plan[0]["target"], "Complete the visit.")
        self.assertTrue(plan[0]["funded"])

        # The archive offers the original file and the regenerated report.
        archive = senior.get("/reports").get_data(as_text=True)
        original = re.search(r'href="(/reports/original/\d+)"', archive).group(1)
        with senior.get(original) as r:
            self.assertEqual(r.data, data)
        doc = Document(io.BytesIO(senior.get("/week/2026-09-28/report.docx").data))
        self.assertEqual(table_rows(doc, 0)[2][4], "Ongoing – 2 of 3 sub-counties visited.")

    def test_reupload_updates_and_older_reports_do_not_overwrite(self):
        senior = self.login("alex")
        first = manual_report(*WEEK_40, STATUS_40, PLAN_40)
        self.confirm(senior, self.upload(senior, [("first.docx", first)]))
        _, before = self.week_activities(date(2026, 9, 28))

        corrected = [row(1, "Clean data for Northern and Southern sub-regions.", ["Archer Alex"],
                         "Partially completed. Southern is still pending.", "Finish Southern."),
                     STATUS_40[1]]
        preview = self.upload(senior, [("corrected.docx",
                                        manual_report(*WEEK_40, corrected, PLAN_40))])
        page = preview.get_data(as_text=True)
        self.assertIn("Removed:</strong> Visit Lakeside District.", page)
        self.confirm(senior, preview)
        _, after = self.week_activities(date(2026, 9, 28))
        self.assertEqual(len(after), 2)
        self.assertEqual(after[0]["id"], before[0]["id"], "updated in place, not duplicated")
        self.assertEqual(after[0]["status"], "partial")

        # An older report's plan for 28 September does not replace that
        # week, which now has its own status.
        older = manual_report((date(2026, 9, 21), date(2026, 9, 25)), WEEK_40[0],
                              [row(1, "Review Hilltop District abstract.", ["Carter Chris"],
                                   "Review completed.", "None")],
                              [row(1, "Clean data for Northern and Southern sub-regions.",
                                   ["Archer Alex"], "Clean the Northern data.", "Cleaned data.")])
        preview = self.upload(senior, [("older.docx", older)])
        self.assertIn("Not replaced, because that week is finalised", preview.get_data(as_text=True))
        self.confirm(senior, preview)
        _, kept = self.week_activities(date(2026, 9, 28))
        self.assertEqual([a["id"] for a in kept], [a["id"] for a in after])
        self.assertEqual(kept[0]["target"], "Clean the Northern data.")   # missing target filled

    def test_plan_merges_into_a_week_officers_are_reporting_on(self):
        senior = self.login("alex")
        conn = self.conn()
        week = m.ensure_week(conn, date(2026, 10, 5))
        it = m.load_activities(conn, week["id"])[0]
        m.update_activity(conn, it["id"], status="completed", progress="Printers serviced.")
        conn.commit()
        conn.close()

        preview = self.upload(senior, [("w40.docx", manual_report(*WEEK_40, STATUS_40, PLAN_40))])
        self.assertIn("nothing there is changed or removed", preview.get_data(as_text=True))
        self.confirm(senior, preview)
        _, acts = self.week_activities(date(2026, 10, 5))
        by_title = {a["title"]: a for a in acts}
        self.assertEqual(len(acts), 5, "the 4 weekly activities plus the 1 new planned one")
        self.assertEqual(by_title["Visit the last sub-county in Lakeside."]["target"],
                         "Complete the visit.")
        self.assertEqual((by_title[it["title"]]["status"], by_title[it["title"]]["progress"]),
                         ("completed", "Printers serviced."))

    def test_unreadable_files_are_explained(self):
        senior = self.login("alex")
        r = self.upload(senior, [("notes.docx", b"just some text")])
        self.assertEqual(r.status_code, 400)
        self.assertIn("not a Word .docx file", r.get_data(as_text=True))

    def test_reads_reports_with_columns_moved_and_no_subtitle(self):
        doc = Document()
        doc.add_paragraph("1. Status Report for the Week Ending 2nd October 2026")
        for header, body in (
                (["Activity", "Responsible Officer(s)", "Status and Progress",
                  "Pending / Next Action", "Funding Status"],
                 ["Visit Lakeside District.", "Carter Chris", "Completed.", "None", "Funded"]),
                (["Planned Activity", "Responsible Officer(s)", "Specific Target for the Week",
                  "Expected Output", "Funding Status"],
                 ["Write the visit report.", "Carter Chris", "Draft the report.", "Report.",
                  "Not funded"])):
            table = doc.add_table(rows=2, cols=len(header))
            for cells, values in zip(table.rows, (header, body)):
                for cell, value in zip(cells.cells, values):
                    cell.text = value
        path = os.path.join(self.tmp.name, "report.docx")
        doc.save(path)
        r = read_report(path)
        self.assertEqual(r["reporting"], (date(2026, 9, 28), date(2026, 10, 2)))
        self.assertEqual(r["planning"], (date(2026, 10, 5), date(2026, 10, 8)))
        self.assertEqual(r["status_rows"][0]["col4"], "Completed.")
        self.assertEqual(r["status_rows"][0]["funding"], "Funded")
        self.assertEqual(r["plan_rows"][0]["col4"], "Draft the report.")
        self.assertEqual(r["plan_rows"][0]["department"], "")

    def test_officer_names_as_people_write_them(self):
        conn = self.conn()
        importer = Importer(conn, log=lambda *_: None)
        kind, ids, _, _ = importer.parse_people(
            ["Dalton Dana & Baker Sam", "Ellis Erin &", "Foster Fran,",
             "Archer Alex and Carter Chris"])
        names = [m.get_officer(conn, i)["name"] for i in ids]
        self.assertEqual(kind, "normal")
        self.assertEqual(names, ["Dalton Dana", "Baker Sam", "Ellis Erin",
                                 "Foster Fran", "Archer Alex", "Carter Chris"])
        self.assertEqual(importer.new_officers, [])
        conn.close()

    def test_date_ranges_as_people_write_them(self):
        self.assertEqual(parse_range("Reporting Week: 28th Sept – 2nd Oct 2026"),
                         (date(2026, 9, 28), date(2026, 10, 2)))
        self.assertEqual(parse_range("5 – 9 October 2026"), (date(2026, 10, 5), date(2026, 10, 9)))
        self.assertEqual(parse_range("29 Dec to 2 Jan 2027"), (date(2026, 12, 29), date(2027, 1, 2)))


class AutosaveTest(AppTestCase):
    TODAY = date(2026, 10, 14)
    WEEK = "2026-10-12"

    def setUp(self):
        super().setUp()
        self.client = self.login("chris")
        conn = self.conn()
        ids = {o["username"]: o["id"] for o in m.list_officers(conn)}
        self.chris, self.dana = ids["chris"], ids["dana"]
        week = m.ensure_week(conn, date(2026, 10, 12))
        nxt = m.ensure_week(conn, date(2026, 10, 19))
        dept = "Local Government Statistics"
        self.shared = m.create_activity(conn, week["id"], None, [self.chris, self.dana],
                                        title="Shared review", department=dept)
        self.mine = m.create_activity(conn, week["id"], None, [self.chris],
                                      title="My own work", department=dept)
        self.plan = m.create_activity(conn, nxt["id"], None, [self.chris],
                                      title="Planned work", department=dept, target="Old target")
        self.nxt_id = nxt["id"]
        conn.commit()
        conn.close()

    def autosave(self, fields, client=None):
        client = client or self.client
        return client.post(f"/my/autosave?week={self.WEEK}",
                           data={"csrf_token": self.csrf(client, "/my"), **fields})

    def save_draft(self, fields):
        return self.client.post(f"/my?week={self.WEEK}", data={
            "csrf_token": self.csrf(self.client, "/my"), "action": "save", **fields})

    def activity(self, activity_id):
        conn = self.conn()
        a = m.get_activity(conn, activity_id)
        conn.close()
        return a

    def titles(self, week_id):
        conn = self.conn()
        rows = [r["title"] for r in conn.execute(
            "SELECT title FROM activities WHERE week_id = ? ORDER BY id", (week_id,))]
        conn.close()
        return rows

    def new_row(self, key, title, section="plan"):
        return {"new-0-section": section, "new-0-key": key, "new-0-title": title,
                "new-0-dept": "Local Government Statistics", "new-0-funded": "0"}

    def test_a_note_saves_before_any_status_is_chosen(self):
        r = self.autosave({f"s-{self.mine}-progress": "Half done.", f"s-{self.mine}-next": ""})
        self.assertEqual(r.get_json(), {"ok": True})
        a = self.activity(self.mine)
        self.assertEqual((a["progress"], a["status"]), ("Half done.", ""))

    def test_only_the_rows_sent_are_changed(self):
        conn = self.conn()
        m.update_activity(conn, self.shared, self.dana, status="completed",
                          progress="Dana finished it.")
        m.set_absence(conn, self.nxt_id, self.chris, "leave")
        conn.commit()
        conn.close()
        self.autosave({f"s-{self.mine}-progress": "Mine.", f"s-{self.mine}-status": "ongoing"})
        a = self.activity(self.shared)
        self.assertEqual((a["status"], a["progress"]), ("completed", "Dana finished it."))
        conn = self.conn()
        self.assertTrue(m.get_absence(conn, self.nxt_id, self.chris), "absence left alone")
        conn.close()

    def test_save_draft_keeps_a_note_and_leaves_blank_rows_alone(self):
        conn = self.conn()
        m.update_activity(conn, self.shared, self.dana, status="completed",
                          progress="Dana finished it.")
        conn.commit()
        conn.close()
        # Chris's page was loaded before Dana's update: the shared row is blank.
        self.save_draft({f"s-{self.mine}-progress": "Typed, no status yet.",
                         f"s-{self.shared}-progress": "", f"s-{self.shared}-next": ""})
        self.assertEqual(self.activity(self.mine)["progress"], "Typed, no status yet.")
        self.assertEqual(self.activity(self.shared)["progress"], "Dana finished it.")

    def test_a_new_row_is_saved_once_however_often_it_is_sent(self):
        before = self.titles(self.nxt_id)
        self.autosave(self.new_row("k1", "Wri"))
        self.autosave(self.new_row("k1", "Write the report"))
        self.autosave(self.new_row("k1", "Write the report"))   # reply was lost, so a retry
        self.assertEqual(self.titles(self.nxt_id), before + ["Write the report"])
        self.save_draft(self.new_row("k1", "Write the final report"))
        self.assertEqual(self.titles(self.nxt_id), before + ["Write the final report"])

        # The same key from another officer is their own row.
        dana = self.login("dana")
        self.autosave(self.new_row("k1", "Dana's row"), client=dana)
        self.assertEqual(self.titles(self.nxt_id),
                         before + ["Write the final report", "Dana's row"])

        self.autosave({"removed_row": "k1"})
        self.assertEqual(self.titles(self.nxt_id), before + ["Dana's row"])

    def test_remove_from_plan_waits_for_save_draft(self):
        fields = {f"p-{self.plan}-title": "Planned work", f"p-{self.plan}-delete": "1"}
        self.autosave(fields)
        self.assertIsNotNone(self.activity(self.plan), "unticking the box must undo it")
        self.save_draft(fields)
        self.assertIsNone(self.activity(self.plan))

    def test_absence_only_changes_when_its_section_is_sent(self):
        self.autosave({"away_section": "1", "away": "1", "away_reason": "leave"})
        conn = self.conn()
        self.assertEqual(m.get_absence(conn, self.nxt_id, self.chris)["reason"], "leave")
        conn.close()
        self.autosave({"away_section": "1"})
        conn = self.conn()
        self.assertIsNone(m.get_absence(conn, self.nxt_id, self.chris))
        conn.close()

    def test_a_finalised_week_refuses_the_save(self):
        conn = self.conn()
        conn.execute("UPDATE weeks SET finalised_at = ? WHERE monday = ?", (m.now_iso(), self.WEEK))
        conn.commit()
        conn.close()
        r = self.autosave({f"s-{self.mine}-progress": "Too late."})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.activity(self.mine)["progress"], "")

    def test_signed_out_and_forged_saves_are_refused(self):
        client = self.app.test_client()
        token = self.csrf(client, "/login")
        r = client.post(f"/my/autosave?week={self.WEEK}", data={
            "csrf_token": token, f"s-{self.mine}-progress": "Not signed in."})
        self.assertEqual(r.status_code, 401)
        r = self.client.post(f"/my/autosave?week={self.WEEK}",
                             data={f"s-{self.mine}-progress": "No token."})
        self.assertEqual(r.status_code, 400)
        # An officer cannot write to someone else's activity.
        dana = self.login("dana")
        self.autosave({f"s-{self.mine}-progress": "Not my row."}, client=dana)
        self.assertEqual(self.activity(self.mine)["progress"], "")


class MyWeekTabsTest(AppTestCase):
    """My week keeps what happened and next week's plan on separate tabs."""
    WEEK = "2026-10-12"

    def setUp(self):
        super().setUp()
        self.client = self.login("chris")
        conn = self.conn()
        chris = next(o["id"] for o in m.list_officers(conn) if o["username"] == "chris")
        week = m.ensure_week(conn, date(2026, 10, 12))
        m.ensure_week(conn, date(2026, 10, 19))
        self.work = m.create_activity(conn, week["id"], None, [chris], title="Unfinished work",
                                      department="Local Government Statistics")
        conn.commit()
        conn.close()

    def page(self, tab=""):
        return self.client.get(f"/my?week={self.WEEK}{tab}").get_data(as_text=True)

    def test_the_first_tab_opens_and_the_plan_has_its_own_address(self):
        page = self.page()
        self.assertRegex(page, r'id="status" data-panel\s*>')
        self.assertRegex(page, r'id="plan" data-panel hidden')
        page = self.page("&tab=plan")
        self.assertRegex(page, r'id="status" data-panel hidden')
        self.assertRegex(page, r'id="plan" data-panel\s*>')
        self.assertIn("/my?tab=plan", self.client.get("/home").get_data(as_text=True))

    def test_saving_stays_on_the_tab_in_use(self):
        token = self.csrf(self.client, "/my")
        r = self.client.post(f"/my?week={self.WEEK}&tab=plan",
                             data={"csrf_token": token, "action": "save"})
        self.assertIn("tab=plan", r.headers["Location"])
        r = self.client.post(f"/my?week={self.WEEK}", data={"csrf_token": token, "action": "save"})
        self.assertNotIn("tab=plan", r.headers["Location"])

    def test_missing_statuses_send_the_officer_back_to_the_first_tab(self):
        r = self.client.post(f"/my?week={self.WEEK}&tab=plan", data={
            "csrf_token": self.csrf(self.client, "/my"), "action": "submit"})
        self.assertNotIn("tab=plan", r.headers["Location"])

    def test_carried_work_is_edited_on_the_plan_tab(self):
        p = f"s-{self.work}-"
        page = self.page()
        self.assertGreater(page.index(p + "ctarget"), page.index('id="plan"'))
        self.assertRegex(page, rf'id="carry-{self.work}" hidden')

        self.client.post(f"/my/autosave?week={self.WEEK}", data={
            "csrf_token": self.csrf(self.client, "/my"), p + "progress": "Half done.",
            p + "carry": "1", p + "ctarget": "Finish the rest."})
        page = self.page("&tab=plan")
        self.assertIn('value="Finish the rest."', page)
        self.assertNotRegex(page, rf'id="carry-{self.work}" hidden')
        self.assertIn("2 planned", page)     # the carried work and the weekly meeting

    def test_a_finalised_week_can_still_be_read_on_both_tabs(self):
        conn = self.conn()
        conn.execute("UPDATE weeks SET finalised_at = ? WHERE monday = ?", (m.now_iso(), self.WEEK))
        conn.commit()
        conn.close()
        page = self.page("&tab=plan")
        # Inside the disabled fieldset the tabs could not be used.
        self.assertLess(page.index('class="week-tabs"'), page.index("<fieldset"))
        self.assertRegex(page, r'id="plan" data-panel\s*>')


class DepartmentsTest(AppTestCase):
    def test_departments(self):
        conn = self.conn()
        names = m.departments(conn)
        self.assertEqual(len(names), len(m.DEPARTMENTS))
        self.assertEqual(names[0], "Local Government Statistics")      # the default
        self.assertEqual(names[1:], sorted(names[1:], key=str.lower))
        self.assertEqual(m.ensure_department(conn, "Macro Economic Statistics"),
                         "Macroeconomic Statistics")
        self.assertEqual(m.ensure_department(conn, "Projects and  Methodology"),
                         "Projects & Methodology")
        self.assertEqual(m.ensure_department(conn, "Social Surveys and Censuses"),
                         "Social Censuses and Surveys")
        self.assertEqual(len(m.departments(conn)), len(m.DEPARTMENTS), "no near-duplicates")
        conn.close()


class DatesTest(unittest.TestCase):
    def test_holidays_shorten_the_week(self):
        self.assertEqual(m.working_span(date(2026, 10, 5)), (date(2026, 10, 5), date(2026, 10, 8)))
        # Good Friday 2027 is 26 March; Easter Monday is 29 March.
        self.assertEqual(m.working_span(date(2027, 3, 22)), (date(2027, 3, 22), date(2027, 3, 25)))
        self.assertEqual(m.working_span(date(2027, 3, 29)), (date(2027, 3, 30), date(2027, 4, 2)))

    def test_range_format(self):
        self.assertEqual(m.fmt_range(date(2026, 9, 28), date(2026, 10, 2)),
                         "28 September – 2 October 2026")
        self.assertEqual(m.fmt_range(date(2026, 12, 28), date(2027, 1, 1)),
                         "28 December 2026 – 1 January 2027")


if __name__ == "__main__":
    unittest.main()
