"""Command-line tasks: set up the database, import old reports, reset
passwords, send reminders and run the server.

    python manage.py init [--password TEXT]
    python manage.py import [--dry-run] "../Weekly Report *.docx"
    python manage.py reset-password USERNAME
    python manage.py remind [--dry-run]
    python manage.py serve [--host 0.0.0.0] [--port 8000]
"""
import argparse
import glob
import os
import secrets
import smtplib
import sys
from datetime import date
from email.message import EmailMessage

from werkzeug.security import generate_password_hash

import models as m
from app import create_app
from importer import (ReportError, apply_reports, keep_originals, preview_reports, read_report,
                      summary_lines)

# name, username, role, meeting rota position
SEED_OFFICERS = [
    ("Archer Alex", "alex", "senior", 5),
    ("Baker Sam", "sam", "senior", 2),
    ("Carter Chris", "chris", "officer", 3),
    ("Dalton Dana", "dana", "officer", 4),
    ("Ellis Erin", "erin", "officer", 1),
    ("Foster Fran", "fran", "officer", 6),
]

# title, department, target, expected output, kind, officer usernames
SEED_RECURRING = [
    ("Conduct routine maintenance of IT equipment.", "Local Government Statistics",
     "Clean and inspect office IT equipment and document any faults.",
     "Updated IT equipment inspection and fault record.", "normal", ["sam"]),
    ("Retrieve and process additional data dumps.", "Local Government Statistics",
     "Retrieve outstanding files and process, validate and store all files received.",
     "Validated datasets and an updated processing record.", "normal", ["sam"]),
    ("Hold the weekly Regional Office internal meeting.", "Local Government Statistics",
     "Convene the meeting, record key decisions and assign action points.",
     "Signed meeting minutes and documented action matrix.", "meeting", []),
    ("Coordinate Regional Office activities to support timely implementation of planned "
     "programmes.", "Local Government Statistics",
     "Monitor the weekly work plan and compile the status update.",
     "Weekly activity update compiled and uploaded to the shared drive.", "normal",
     ["alex"]),
]


def cmd_init(conn, args):
    m.init_db(conn)
    if conn.execute("SELECT 1 FROM officers").fetchone():
        print("Database already has officers; nothing seeded.")
        return
    print("Officers created (each must change the password at first sign-in):")
    ids = {}
    for name, username, role, rota in SEED_OFFICERS:
        pw = args.password or secrets.token_urlsafe(8)
        ids[username] = conn.execute(
            "INSERT INTO officers (name, username, password_hash, role, rota_order) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, username, generate_password_hash(pw), role, rota)).lastrowid
        print(f"  {name:<22} username: {username:<10} password: {pw}   ({role})")
    for seq, (title, dept, target, output, kind, users) in enumerate(SEED_RECURRING, start=1):
        rid = conn.execute(
            "INSERT INTO recurring (title, department, target, expected_output, kind, seq) "
            "VALUES (?, ?, ?, ?, ?, ?)", (title, dept, target, output, kind, seq)).lastrowid
        m.set_recurring_officers(conn, rid, [ids[u] for u in users])
    conn.commit()
    print(f"{len(SEED_RECURRING)} recurring activities created.")


def cmd_import(conn, args):
    paths = sorted({p for pattern in args.files for p in glob.glob(pattern)} or set(args.files))
    missing = [p for p in paths if not os.path.exists(p)]
    if missing:
        sys.exit(f"Not found: {', '.join(missing)}")
    try:
        reports = [read_report(p) for p in paths]
    except ReportError as e:
        sys.exit(str(e))
    if args.dry_run:
        for summary in preview_reports(conn, reports):
            print("\n".join(summary_lines(summary)))
        print("Dry run: nothing was changed.")
    else:
        summaries = apply_reports(conn, reports)
        keep_originals(conn, summaries, os.path.join(args.instance, "uploads", "reports"))


def cmd_reset_password(conn, args):
    officer = conn.execute("SELECT * FROM officers WHERE username = ?", (args.username,)).fetchone()
    if not officer:
        sys.exit(f"No officer with username '{args.username}'.")
    pw = args.password or secrets.token_urlsafe(8)
    conn.execute("UPDATE officers SET password_hash = ?, must_change_pw = 1 WHERE id = ?",
                 (generate_password_hash(pw), officer["id"]))
    conn.commit()
    print(f"Temporary password for {officer['name']}: {pw}")


def cmd_remind(conn, args):
    """Email officers who have not yet submitted this week's update.
    Schedule it (e.g. Windows Task Scheduler, Thursday 14:00)."""
    week = m.ensure_week(conn, m.monday_of(date.today()))
    ws, we = m.week_dates(week)
    app_url = os.environ.get("WR_APP_URL", "http://localhost:8000")
    pending = [o for o in m.list_officers(conn)
               if not m.get_submission(conn, week["id"], o["id"])]
    if not pending:
        print("Everyone has submitted.")
        return
    smtp = None
    if not args.dry_run:
        host = os.environ.get("WR_SMTP_HOST")
        if not host:
            sys.exit("Set WR_SMTP_HOST (and WR_SMTP_PORT, WR_SMTP_USER, WR_SMTP_PASSWORD, "
                     "WR_SMTP_FROM) or use --dry-run.")
        smtp = smtplib.SMTP(host, int(os.environ.get("WR_SMTP_PORT", "587")), timeout=30)
        smtp.starttls()
        if os.environ.get("WR_SMTP_USER"):
            smtp.login(os.environ["WR_SMTP_USER"], os.environ.get("WR_SMTP_PASSWORD", ""))
    for o in pending:
        if not o["email"]:
            print(f"  {o['name']}: no email address on file")
            continue
        msg = EmailMessage()
        msg["Subject"] = f"Weekly update due: {m.fmt_range(ws, we)}"
        msg["From"] = os.environ.get("WR_SMTP_FROM", "weekly-reports@localhost")
        msg["To"] = o["email"]
        msg.set_content(
            f"Hello {o['name'].split()[-1]},\n\n"
            f"Please fill in your weekly update for {m.fmt_range(ws, we)} and next week's plan:\n"
            f"{app_url}/my\n\nIt takes about five minutes.\n")
        if smtp:
            smtp.send_message(msg)
            print(f"  reminded {o['name']} <{o['email']}>")
        else:
            print(f"  would remind {o['name']} <{o['email']}>")
    if smtp:
        smtp.quit()


def cmd_serve(_conn, args):
    app = create_app()
    try:
        from waitress import serve
    except ImportError:
        print("waitress is not installed; using Flask's development server.")
        app.run(host=args.host, port=args.port)
        return
    print(f"Serving on http://{args.host}:{args.port}")
    serve(app, host=args.host, port=args.port)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("init", help="create the database with the office's officers")
    p.add_argument("--password", help="same first-time password for everyone (default: random)")
    p = sub.add_parser("import", help="import (or re-import) weekly report .docx files")
    p.add_argument("files", nargs="+")
    p.add_argument("--dry-run", action="store_true", help="show what would change, change nothing")
    p = sub.add_parser("reset-password", help="give an officer a new temporary password")
    p.add_argument("username")
    p.add_argument("--password")
    p = sub.add_parser("remind", help="email officers who have not submitted this week")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("serve", help="run the web app")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    app = create_app()
    args.instance = app.instance_path
    conn = m.connect(app.config["DATABASE"])
    try:
        {"init": cmd_init, "import": cmd_import, "reset-password": cmd_reset_password,
         "remind": cmd_remind, "serve": cmd_serve}[args.command](conn, args)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
