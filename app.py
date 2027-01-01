"""Weekly status report app for a small office.

Officers fill in what they did and what they plan; the senior officer reviews
everything on the dashboard and downloads the finished Word report.
"""
import io
import json
import os
import re
import secrets
import shutil
import time
from datetime import date, timedelta
from functools import wraps

from flask import (Blueprint, Flask, abort, current_app, flash, g, jsonify, redirect,
                   render_template, request, send_file, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import models as m
from importer import ReportError, apply_reports, keep_originals, preview_reports, read_report
from report import build_report, template_layout

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
bp = Blueprint("main", __name__)

LOGIN_LIMIT = 5            # failed attempts allowed ...
LOGIN_WINDOW = 15 * 60     # ... per 15 minutes per username and address
_failed_logins = {}

UPLOAD_MB = 20             # largest upload, all files together
UPLOAD_FILES = 60          # most reports in one upload
PENDING_HOURS = 24         # unconfirmed uploads are deleted after this


def create_app(test_config=None):
    app = Flask(__name__, instance_path=os.path.join(BASE_DIR, "instance"))
    os.makedirs(app.instance_path, exist_ok=True)
    app.config.from_mapping(
        DATABASE=os.environ.get("WR_DATABASE",
                                os.path.join(app.instance_path, "weekly_reports.db")),
        REPORT_TEMPLATE=os.path.join(BASE_DIR, "report_template.docx"),
        REPORT_LOGO=os.path.join(BASE_DIR, "static", "logo.png"),
        OFFICE_NAME=os.environ.get("WR_OFFICE_NAME", "Regional Office"),
        ORG_NAME=os.environ.get("WR_ORG_NAME", "Your Organisation"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("WR_SECURE_COOKIES") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(days=14),
        MAX_CONTENT_LENGTH=UPLOAD_MB * 1024 * 1024,
        TODAY=None,
    )
    app.config["SECRET_KEY"] = os.environ.get("WR_SECRET_KEY") or _load_secret(app.instance_path)
    if test_config:
        app.config.update(test_config)

    app.register_blueprint(bp)
    app.teardown_appcontext(_close_db)
    app.jinja_env.globals.update(
        status_text=m.status_text, next_action_text=m.next_action_text,
        funding_text=m.funding_text, officer_lines=m.officer_lines,
        fmt_range=m.fmt_range, fmt_day=m.fmt_day, week_dates=m.week_dates,
        STATUSES=m.STATUSES, STATUS_LABELS=m.STATUS_LABELS,
        ABSENCE_REASONS=m.ABSENCE_REASONS, ABSENCE_LABELS=m.ABSENCE_LABELS,
        STATE_GROUPS=m.STATE_GROUPS, STATE_GROUP_LABELS=m.STATE_GROUP_LABELS,
        state_group=m.state_group, is_reported=m.is_reported, week_monday=m.week_monday,
        csrf_token=_csrf_token,
    )
    with app.app_context():
        m.init_db(get_db())
    return app


def _load_secret(instance_path):
    path = os.path.join(instance_path, "secret_key")
    if not os.path.exists(path):
        with open(path, "w") as fh:
            fh.write(secrets.token_hex(32))
    with open(path) as fh:
        return fh.read().strip()


# --------------------------------------------------------------------------
# Request plumbing
# --------------------------------------------------------------------------

def get_db():
    if "db" not in g:
        g.db = m.connect(current_app.config["DATABASE"])
    return g.db


def _close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@bp.before_app_request
def _before_request():
    if request.method == "POST":
        token = session.get("csrf")
        if not token or not secrets.compare_digest(token, request.form.get("csrf_token", "")):
            abort(400, "The form expired. Go back, reload the page and try again.")
    g.user = None
    uid = session.get("uid")
    if uid:
        user = m.get_officer(get_db(), uid)
        if user and user["active"]:
            g.user = user
        else:
            session.clear()
    if (g.user and g.user["must_change_pw"]
            and request.endpoint not in ("main.password", "main.logout", "static")):
        return redirect(url_for("main.password"))


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("main.login", next=request.full_path))
        return view(*args, **kwargs)
    return wrapped


def senior_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if g.user["role"] != "senior":
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def today():
    return current_app.config["TODAY"] or date.today()


def selected_monday(value=None):
    value = value or request.args.get("week")
    try:
        return m.monday_of(date.fromisoformat(value)) if value else m.monday_of(today())
    except ValueError:
        return m.monday_of(today())


def _int(value):
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


def _officer_ids(values):
    valid = {o["id"] for o in m.list_officers(get_db())}
    return [i for i in (_int(v) for v in values) if i in valid]


def _department(value, fallback=None):
    names = m.departments(get_db())
    return value if value in names else (fallback or names[0])


def _common_context():
    conn = get_db()
    return {"departments": m.departments(conn), "all_officers": m.list_officers(conn)}


# --------------------------------------------------------------------------
# Sign-in
# --------------------------------------------------------------------------

@bp.route("/")
def index():
    if g.user is None:
        return redirect(url_for("main.login"))
    return redirect(url_for("main.home"))


def _greeting():
    hour = time.localtime().tm_hour
    return "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"


@bp.route("/home")
@login_required
def home():
    conn = get_db()
    monday = m.monday_of(today())
    ov = m.officer_overview(conn, g.user["id"], monday)
    office = None
    if g.user["role"] == "senior":
        tracker = m.submission_tracker(conn, ov["week"], ov["nxt"])
        office = {
            "submitted": sum(1 for t in tracker if t["submitted_at"]),
            "officers": len(tracker),
            "warnings": m.week_warnings(conn, ov["week"], ov["nxt"]),
        }
    conn.commit()
    return render_template("home.html", ov=ov, office=office, greeting=_greeting(),
                           monday=monday)


@bp.route("/history")
@login_required
def history():
    conn = get_db()
    state = request.args.get("state", "")
    weeks = m.officer_weeks(conn, g.user["id"], m.monday_of(today()))
    if state in m.STATE_GROUP_LABELS:
        for w in weeks:
            w["activities"] = [a for a in w["activities"] if m.state_group(a) == state]
        weeks = [w for w in weeks if w["activities"]]
    return render_template("history.html", weeks=weeks, state=state)


@bp.route("/reports")
@senior_required
def reports():
    conn = get_db()
    return render_template("reports.html",
                           rows=m.report_archive(conn, m.monday_of(today())),
                           current=m.monday_of(today()).isoformat())


def _uploads(*parts):
    return os.path.join(current_app.instance_path, "uploads", *parts)


def _clear_old_pending():
    root = _uploads("pending")
    if not os.path.isdir(root):
        return
    for name in os.listdir(root):
        path = os.path.join(root, name)
        if time.time() - os.path.getmtime(path) > PENDING_HOURS * 3600:
            shutil.rmtree(path, ignore_errors=True)


def _pending_reports(folder):
    with open(os.path.join(folder, "names.json"), encoding="utf-8") as fh:
        names = json.load(fh)
    return [read_report(os.path.join(folder, f"{i}.docx"), name) for i, name in names.items()]


@bp.route("/reports/upload", methods=["GET", "POST"])
@senior_required
def upload_reports():
    """Step 1: read the uploaded reports and show what importing them would
    change. Nothing is saved until the senior officer confirms."""
    _clear_old_pending()
    if request.method == "GET":
        return render_template("upload.html", errors=[], limit_mb=UPLOAD_MB)
    files = [f for f in request.files.getlist("files") if f.filename]
    if not files:
        flash("Choose one or more Word reports to upload.", "error")
        return redirect(url_for("main.upload_reports"))
    if len(files) > UPLOAD_FILES:
        flash(f"Upload at most {UPLOAD_FILES} reports at a time.", "error")
        return redirect(url_for("main.upload_reports"))

    token = secrets.token_hex(16)
    folder = _uploads("pending", token)
    os.makedirs(folder)
    names, reports, errors = {}, [], []
    for i, f in enumerate(files):
        name = os.path.basename(f.filename.replace("\\", "/"))
        path = os.path.join(folder, f"{i}.docx")
        f.save(path)
        try:
            reports.append(read_report(path, name))
            names[str(i)] = name
        except ReportError as e:
            errors.append(str(e))
            os.remove(path)
    if not reports:
        shutil.rmtree(folder, ignore_errors=True)
        return render_template("upload.html", errors=errors, limit_mb=UPLOAD_MB), 400
    with open(os.path.join(folder, "names.json"), "w", encoding="utf-8") as fh:
        json.dump(names, fh)
    return render_template("upload_preview.html", token=token, errors=errors,
                           summaries=preview_reports(get_db(), reports, g.user["id"]))


@bp.route("/reports/upload/<token>", methods=["POST"])
@senior_required
def confirm_upload(token):
    """Step 2: apply the checked reports and keep the original files."""
    folder = _uploads("pending", token)
    if not re.fullmatch(r"[0-9a-f]{32}", token) or not os.path.isdir(folder):
        flash("That upload has expired. Upload the reports again.", "error")
        return redirect(url_for("main.upload_reports"))
    conn = get_db()
    summaries = apply_reports(conn, _pending_reports(folder), log=lambda *_: None,
                              user_id=g.user["id"])
    keep_originals(conn, summaries, _uploads("reports"), g.user["id"], move=True)
    shutil.rmtree(folder, ignore_errors=True)
    n = len(summaries)
    flash(f"Imported {n} report{'s' if n != 1 else ''}. The original files are kept with "
          "each week.", "ok")
    return redirect(url_for("main.reports"))


@bp.route("/reports/original/<int:file_id>")
@senior_required
def report_original(file_id):
    row = get_db().execute("SELECT * FROM report_files WHERE id = ?", (file_id,)).fetchone()
    if not row or not os.path.exists(_uploads("reports", row["stored_name"])):
        abort(404)
    return send_file(_uploads("reports", row["stored_name"]), as_attachment=True,
                     download_name=row["filename"])


def _client_ip():
    # Behind a Cloudflare Tunnel every request comes from localhost; the
    # visitor's address is then in CF-Connecting-IP.
    if request.remote_addr in ("127.0.0.1", "::1"):
        return request.headers.get("CF-Connecting-IP", request.remote_addr)
    return request.remote_addr


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        key = (username, _client_ip())
        attempts = [t for t in _failed_logins.get(key, []) if time.time() - t < LOGIN_WINDOW]
        if len(attempts) >= LOGIN_LIMIT:
            flash("Too many failed attempts. Wait 15 minutes and try again.", "error")
            return render_template("login.html"), 429
        user = get_db().execute("SELECT * FROM officers WHERE username = ? AND active = 1",
                                (username,)).fetchone()
        if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
            _failed_logins.pop(key, None)
            session.clear()
            session.permanent = True
            session["uid"] = user["id"]
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//")
                            else url_for("main.home"))
        _failed_logins[key] = attempts + [time.time()]
        flash("Wrong username or password.", "error")
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("main.login"))


@bp.route("/password", methods=["GET", "POST"])
@login_required
def password():
    if request.method == "POST":
        current = request.form.get("current", "")
        new = request.form.get("new", "")
        if not check_password_hash(g.user["password_hash"], current):
            flash("Your current password is not correct.", "error")
        elif len(new) < 8:
            flash("Choose a password of at least 8 characters.", "error")
        elif new != request.form.get("confirm", ""):
            flash("The two new passwords do not match.", "error")
        else:
            conn = get_db()
            conn.execute("UPDATE officers SET password_hash = ?, must_change_pw = 0 WHERE id = ?",
                         (generate_password_hash(new), g.user["id"]))
            conn.commit()
            flash("Password changed.", "ok")
            return redirect(url_for("main.home"))
    return render_template("password.html")


# --------------------------------------------------------------------------
# Officer: my week
# --------------------------------------------------------------------------

@bp.route("/my", methods=["GET", "POST"])
@login_required
def my_week():
    conn = get_db()
    uid = g.user["id"]
    monday = selected_monday()
    week = m.ensure_week(conn, monday)
    nxt = m.ensure_week(conn, monday + timedelta(days=7))
    locked = bool(week["finalised_at"])
    plan_tab = request.args.get("tab") == "plan"

    if request.method == "POST":
        if locked:
            flash("This week's report has been finalised. Ask the senior officer to reopen it.",
                  "error")
            return redirect(url_for("main.my_week", week=monday.isoformat()))
        missing = _save_my_week(conn, uid, week, nxt)
        if request.form.get("action") == "submit":
            if missing:
                flash("Saved, but not submitted yet. Choose a status for: " + "; ".join(missing),
                      "error")
                plan_tab = False    # those activities are on the first tab
            else:
                m.mark_submitted(conn, week["id"], uid)
                flash("Submitted. Thank you!", "ok")
        else:
            flash("Draft saved.", "ok")
        conn.commit()
        return redirect(url_for("main.my_week", week=monday.isoformat(),
                                tab="plan" if plan_tab else None))

    status_items = m.load_activities(conn, week["id"], officer_id=uid)
    children = m.carried_children(conn, [a["id"] for a in status_items])
    child_ids = {c["id"] for c in children.values()}
    plan_items = [a for a in m.load_activities(conn, nxt["id"], officer_id=uid)
                  if a["id"] not in child_ids]
    return render_template(
        "my_week.html", week=week, nxt=nxt, monday=monday, locked=locked, plan_tab=plan_tab,
        status_items=status_items, children=children, plan_items=plan_items,
        absence=m.get_absence(conn, nxt["id"], uid),
        submission=m.get_submission(conn, week["id"], uid),
        prev_monday=monday - timedelta(days=7), next_monday=monday + timedelta(days=7),
        is_current=monday == m.monday_of(today()),
        **_common_context(),
    )


@bp.route("/my/autosave", methods=["POST"])
def autosave_my_week():
    """Background save from My week as the officer types. Only the activities
    they changed since the last save are sent, so a colleague's update on a
    shared activity is not overwritten."""
    if g.user is None:
        return jsonify(ok=False, error="signed-out"), 401
    conn = get_db()
    monday = selected_monday()
    week = m.ensure_week(conn, monday)
    nxt = m.ensure_week(conn, monday + timedelta(days=7))
    if week["finalised_at"]:
        return jsonify(ok=False, error="locked"), 409
    _save_my_week(conn, g.user["id"], week, nxt, partial=True)
    conn.commit()
    return jsonify(ok=True)


def _save_my_week(conn, uid, week, nxt, partial=False):
    """Apply the officer's form, or with `partial` the part of it the autosave
    sent. Returns titles of their activities still without a status."""
    form = request.form
    status_codes = {code for code, _ in m.STATUSES}
    # One save at a time, so a retried save cannot add a new row twice.
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")

    for a in m.load_activities(conn, week["id"], officer_id=uid):
        p = f"s-{a['id']}-"
        if p + "progress" not in form:
            continue
        status = form.get(p + "status", "")
        # The full form includes every row. One the officer left blank must
        # not wipe what a colleague has entered on a shared activity.
        if not (partial or status or form.get(p + "progress", "").strip()
                or form.get(p + "next", "").strip()):
            continue
        carry = bool(form.get(p + "carry")) and a["recurring_id"] is None and a["kind"] != "meeting"
        m.update_activity(
            conn, a["id"], uid,
            status=status if status in status_codes else "",
            progress=form.get(p + "progress", "").strip(),
            done_count=_int(form.get(p + "done")), total_count=_int(form.get(p + "total")),
            next_action=form.get(p + "next", "").strip(), carry_forward=int(carry),
            report_status_text="",
        )
        m.sync_carry_forward(conn, a["id"], uid, form.get(p + "ctitle", ""),
                             form.get(p + "ctarget", ""), form.get(p + "coutput", ""))

    for a in m.load_activities(conn, nxt["id"], officer_id=uid):
        p = f"p-{a['id']}-"
        # Removal waits for Save draft or Submit, so unticking the box undoes it.
        if form.get(p + "delete") and not partial:
            m.delete_activity(conn, a["id"])
            continue
        if p + "title" not in form or a["kind"] == "meeting":
            continue
        m.update_activity(
            conn, a["id"], uid,
            title=form.get(p + "title", "").strip() or a["title"],
            department=_department(form.get(p + "dept"), a["department"]),
            target=form.get(p + "target", "").strip(),
            expected_output=form.get(p + "output", "").strip(),
            funded=int(form.get(p + "funded") == "1"),
        )
        chosen = set(_officer_ids(form.getlist(p + "with"))) | {uid}
        ordered = [o for o in a["officer_ids"] if o in chosen]
        ordered += [o for o in _officer_ids(form.getlist(p + "with")) if o not in ordered]
        if uid not in ordered:
            ordered.append(uid)
        m.set_activity_officers(conn, a["id"], ordered)

    new_keys = sorted({int(k) for k in re.findall(r"new-(\d+)-title", " ".join(form.keys()))})
    for k in new_keys:
        p = f"new-{k}-"
        title = form.get(p + "title", "").strip()
        if not title:
            continue
        section = form.get(p + "section")
        fields = dict(
            title=title, department=_department(form.get(p + "dept")),
            target=form.get(p + "target", "").strip(),
            expected_output=form.get(p + "output", "").strip(),
            funded=int(form.get(p + "funded") == "1"),
        )
        if section == "status":
            status = form.get(p + "status", "")
            fields.update(status=status if status in status_codes else "",
                          progress=form.get(p + "progress", "").strip(),
                          next_action=form.get(p + "next", "").strip())
        officer_ids = [uid] + _officer_ids(form.getlist(p + "with"))
        key = form.get(p + "key", "")[:64]
        saved = m.draft_row_activity(conn, uid, key) if key else None
        if saved:
            m.update_activity(conn, saved, uid, **fields)
            m.set_activity_officers(conn, saved, officer_ids)
        else:
            saved = m.create_activity(conn, (week if section == "status" else nxt)["id"], uid,
                                      officer_ids=officer_ids, **fields)
            if key:
                m.remember_draft_row(conn, uid, key, saved)

    for key in form.getlist("removed_row"):
        saved = m.draft_row_activity(conn, uid, key[:64])
        if saved:
            m.delete_activity(conn, saved)

    if not partial or form.get("away_section"):
        reason = form.get("away_reason", "") if form.get("away") else ""
        m.set_absence(conn, nxt["id"], uid, reason if reason in m.ABSENCE_LABELS else None,
                      form.get("away_note", ""))

    return [a["title"] for a in m.load_activities(conn, week["id"], officer_id=uid)
            if not m.is_reported(a)]


# --------------------------------------------------------------------------
# Senior officer: dashboard, review and report
# --------------------------------------------------------------------------

@bp.route("/dashboard")
@senior_required
def dashboard():
    conn = get_db()
    monday = selected_monday()
    week = m.ensure_week(conn, monday)
    nxt = m.ensure_week(conn, monday + timedelta(days=7))
    status = m.load_activities(conn, week["id"])
    plan = m.load_activities(conn, nxt["id"])
    return render_template(
        "dashboard.html", week=week, nxt=nxt, monday=monday, status=status, plan=plan,
        tracker=m.submission_tracker(conn, week, nxt),
        warnings=m.week_warnings(conn, week, nxt),
        counts=m.status_counts(status),
        auto_note=m.auto_note(conn, nxt["id"]),
        final_note=m.report_note(conn, week, nxt),
        filename=m.report_filename(week),
        weeks=m.list_weeks(conn),
        prev_monday=monday - timedelta(days=7), next_monday=monday + timedelta(days=7),
        is_current=monday == m.monday_of(today()),
    )


def _parse_day(value, monday):
    try:
        d = date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return d if monday <= d <= monday + timedelta(days=6) else None


@bp.route("/week/<monday>/settings", methods=["POST"])
@senior_required
def week_settings(monday):
    conn = get_db()
    monday = selected_monday(monday)
    week = m.ensure_week(conn, monday)
    nxt = m.ensure_week(conn, monday + timedelta(days=7))
    form = request.form
    action = form.get("action", "save")

    for w, prefix in ((week, ""), (nxt, "plan_")):
        wm = m.week_monday(w)
        start = _parse_day(form.get(prefix + "start"), wm)
        end = _parse_day(form.get(prefix + "end"), wm)
        if start and end and start <= end:
            conn.execute("UPDATE weeks SET start_date = ?, end_date = ? WHERE id = ?",
                         (start.isoformat(), end.isoformat(), w["id"]))
        elif form.get(prefix + "start") or form.get(prefix + "end"):
            flash("Week dates must fall inside the week, with the start before the end.", "error")
    conn.execute("UPDATE weeks SET note = ? WHERE id = ?", (form.get("note", "").strip(), week["id"]))
    if action == "finalise":
        conn.execute("UPDATE weeks SET finalised_at = ?, finalised_by = ? WHERE id = ?",
                     (m.now_iso(), g.user["id"], week["id"]))
        flash("Week finalised. Officers can no longer change this week's report.", "ok")
    elif action == "reopen":
        conn.execute("UPDATE weeks SET finalised_at = NULL, finalised_by = NULL WHERE id = ?",
                     (week["id"],))
        flash("Week reopened for officers.", "ok")
    else:
        flash("Saved.", "ok")
    conn.commit()
    return redirect(url_for("main.dashboard", week=monday.isoformat()))


@bp.route("/week/<monday>/preview")
@senior_required
def preview_report(monday):
    conn = get_db()
    monday = selected_monday(monday)
    week = m.ensure_week(conn, monday)
    nxt = m.ensure_week(conn, monday + timedelta(days=7))
    return render_template(
        "report_preview.html", ctx=m.report_context(conn, week), monday=monday, week=week,
        layout=template_layout(current_app.config["REPORT_TEMPLATE"]),
        warnings=m.week_warnings(conn, week, nxt),
        show_logo=os.path.exists(current_app.config["REPORT_LOGO"] or ""),
    )


@bp.route("/week/<monday>/report.docx")
@senior_required
def download_report(monday):
    conn = get_db()
    week = m.ensure_week(conn, selected_monday(monday))
    ctx = m.report_context(conn, week)
    logo = current_app.config["REPORT_LOGO"]
    data = build_report(current_app.config["REPORT_TEMPLATE"], ctx, author=g.user["name"],
                        logo_path=logo if logo and os.path.exists(logo) else None)
    return send_file(
        io.BytesIO(data), as_attachment=True, download_name=ctx["filename"],
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


@bp.route("/week/<monday>/add", methods=["GET", "POST"])
@bp.route("/activity/<int:activity_id>", methods=["GET", "POST"])
@senior_required
def edit_activity(activity_id=None, monday=None):
    conn = get_db()
    if activity_id:
        a = m.get_activity(conn, activity_id)
        if not a:
            abort(404)
        week = m.get_week_by_id(conn, a["week_id"])
    else:
        a = None
        week = m.ensure_week(conn, selected_monday(monday))
    back_monday = m.week_monday(week)
    section = request.args.get("section", "status")
    if a is None and section == "plan":
        target_week = m.ensure_week(conn, back_monday + timedelta(days=7))
    else:
        target_week = week
    # A plan row is shown on the dashboard of the week before it, so links
    # pass ?back= to return to the right dashboard.
    report_week = selected_monday(request.args.get("back") or back_monday.isoformat()).isoformat()

    if request.method == "POST":
        form = request.form
        kind = "meeting" if form.get("kind") == "meeting" else "normal"
        status = form.get("status", "")
        fields = dict(
            title=form.get("title", "").strip(),
            department=_department(form.get("department")),
            target=form.get("target", "").strip(),
            expected_output=form.get("expected_output", "").strip(),
            funded=int(form.get("funded") == "1"), kind=kind,
            chair_id=(_officer_ids([form.get("chair_id")]) or [None])[0] if kind == "meeting" else None,
            secretary_id=(_officer_ids([form.get("secretary_id")]) or [None])[0] if kind == "meeting" else None,
            status=status if status in m.STATUS_LABELS else "",
            progress=form.get("progress", "").strip(),
            done_count=_int(form.get("done")), total_count=_int(form.get("total")),
            next_action=form.get("next_action", "").strip(),
            report_status_text=form.get("report_status_text", "").strip(),
        )
        if not fields["title"]:
            flash("The activity needs a title.", "error")
        else:
            officer_ids = _officer_ids(form.getlist("officers"))
            if a:
                m.update_activity(conn, a["id"], g.user["id"], **fields)
                if kind != "meeting":
                    m.set_activity_officers(conn, a["id"], officer_ids)
            else:
                m.create_activity(conn, target_week["id"], g.user["id"],
                                  officer_ids=officer_ids, **fields)
            conn.commit()
            flash("Activity saved.", "ok")
            return redirect(url_for("main.dashboard", week=report_week))

    return render_template("activity_edit.html", a=a, week=target_week, section=section,
                           report_week=report_week, **_common_context())


@bp.route("/activity/<int:activity_id>/move", methods=["POST"])
@senior_required
def move_activity(activity_id):
    conn = get_db()
    m.move_activity(conn, activity_id, request.form.get("direction"))
    conn.commit()
    return redirect(url_for("main.dashboard", week=request.form.get("week")) + "#" +
                    request.form.get("anchor", ""))


@bp.route("/activity/<int:activity_id>/delete", methods=["POST"])
@senior_required
def delete_activity(activity_id):
    conn = get_db()
    m.delete_activity(conn, activity_id)
    conn.commit()
    flash("Activity removed.", "ok")
    return redirect(url_for("main.dashboard", week=request.form.get("week")))


# --------------------------------------------------------------------------
# Admin: officers, recurring activities, departments
# --------------------------------------------------------------------------

@bp.route("/admin")
@senior_required
def admin():
    conn = get_db()
    return render_template("admin.html", officers=m.list_officers(conn, active_only=False),
                           recurring=m.recurring_templates(conn), **_common_context())


@bp.route("/admin/officers", methods=["POST"])
@bp.route("/admin/officers/<int:officer_id>", methods=["POST"])
@senior_required
def save_officer(officer_id=None):
    conn = get_db()
    form = request.form
    name = " ".join(form.get("name", "").split())
    username = form.get("username", "").strip().lower()
    role = "senior" if form.get("role") == "senior" else "officer"
    active = int(bool(form.get("active"))) if officer_id else 1
    if not name or not re.fullmatch(r"[a-z0-9._-]{2,32}", username):
        flash("Give a name and a username of 2-32 letters, digits, dots or dashes.", "error")
        return redirect(url_for("main.admin"))
    if officer_id == g.user["id"] and (role != "senior" or not active):
        flash("You cannot remove your own senior access or deactivate yourself.", "error")
        return redirect(url_for("main.admin"))
    values = (name, username, form.get("email", "").strip(), role,
              _int(form.get("rota_order")), active)
    try:
        if officer_id:
            conn.execute("UPDATE officers SET name = ?, username = ?, email = ?, role = ?, "
                         "rota_order = ?, active = ? WHERE id = ?", values + (officer_id,))
            flash(f"Saved {name}.", "ok")
        else:
            temp = secrets.token_urlsafe(8)
            conn.execute("INSERT INTO officers (name, username, email, role, rota_order, active, "
                         "password_hash) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         values + (generate_password_hash(temp),))
            flash(f"Added {name}. Temporary password: {temp} (they will be asked to change it).",
                  "ok")
        conn.commit()
    except m.sqlite3.IntegrityError:
        flash("That name or username is already used.", "error")
    return redirect(url_for("main.admin"))


@bp.route("/admin/officers/<int:officer_id>/reset", methods=["POST"])
@senior_required
def reset_password(officer_id):
    conn = get_db()
    temp = secrets.token_urlsafe(8)
    conn.execute("UPDATE officers SET password_hash = ?, must_change_pw = 1 WHERE id = ?",
                 (generate_password_hash(temp), officer_id))
    conn.commit()
    officer = m.get_officer(conn, officer_id)
    flash(f"New temporary password for {officer['name']}: {temp}", "ok")
    return redirect(url_for("main.admin"))


@bp.route("/admin/recurring", methods=["POST"])
@bp.route("/admin/recurring/<int:recurring_id>", methods=["POST"])
@senior_required
def save_recurring(recurring_id=None):
    conn = get_db()
    form = request.form
    if recurring_id and form.get("action") == "delete":
        conn.execute("DELETE FROM recurring WHERE id = ?", (recurring_id,))
        conn.commit()
        flash("Recurring activity removed.", "ok")
        return redirect(url_for("main.admin"))
    title = form.get("title", "").strip()
    if not title:
        flash("The recurring activity needs a title.", "error")
        return redirect(url_for("main.admin"))
    kind = "meeting" if form.get("kind") == "meeting" else "normal"
    values = (title, _department(form.get("department")), form.get("target", "").strip(),
              form.get("expected_output", "").strip(), int(form.get("funded") == "1"), kind,
              _int(form.get("seq")) or 0, int(bool(form.get("active"))) if recurring_id else 1)
    if recurring_id:
        conn.execute("UPDATE recurring SET title = ?, department = ?, target = ?, "
                     "expected_output = ?, funded = ?, kind = ?, seq = ?, active = ? WHERE id = ?",
                     values + (recurring_id,))
    else:
        recurring_id = conn.execute(
            "INSERT INTO recurring (title, department, target, expected_output, funded, kind, "
            "seq, active) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", values).lastrowid
    m.set_recurring_officers(conn, recurring_id,
                             [] if kind == "meeting" else _officer_ids(form.getlist("officers")))
    conn.commit()
    flash("Recurring activity saved. It will appear in weeks created from now on.", "ok")
    return redirect(url_for("main.admin"))


@bp.route("/admin/departments", methods=["POST"])
@senior_required
def add_department():
    conn = get_db()
    name = request.form.get("name", "").strip()
    if name:
        existing = set(m.departments(conn))
        stored = m.ensure_department(conn, name)
        conn.commit()
        if stored in existing:
            flash(f"{stored} is already in the list.", "info")
        else:
            flash(f"Added department {stored}.", "ok")
    return redirect(url_for("main.admin"))


# --------------------------------------------------------------------------
# Feedback during the pilot
# --------------------------------------------------------------------------

@bp.route("/feedback", methods=["GET", "POST"])
@login_required
def feedback():
    conn = get_db()
    if request.method == "POST":
        if request.form.get("done_id") and g.user["role"] == "senior":
            conn.execute("UPDATE feedback SET done = 1 - done WHERE id = ?",
                         (_int(request.form["done_id"]),))
            conn.commit()
            return redirect(url_for("main.feedback"))
        message = request.form.get("message", "").strip()
        topic = request.form.get("topic", "")
        if message:
            conn.execute(
                "INSERT INTO feedback (officer_id, topic, message, created_at) VALUES (?, ?, ?, ?)",
                (g.user["id"], topic if topic in m.FEEDBACK_TOPICS else m.FEEDBACK_TOPICS[-1],
                 message[:4000], m.now_iso()))
            conn.commit()
            flash("Thank you! Your feedback was sent.", "ok")
        return redirect(url_for("main.feedback"))
    if g.user["role"] == "senior":
        items = conn.execute("SELECT f.*, o.name FROM feedback f JOIN officers o ON o.id = "
                             "f.officer_id ORDER BY f.done, f.created_at DESC").fetchall()
    else:
        items = conn.execute("SELECT f.*, o.name FROM feedback f JOIN officers o ON o.id = "
                             "f.officer_id WHERE f.officer_id = ? ORDER BY f.created_at DESC",
                             (g.user["id"],)).fetchall()
    return render_template("feedback.html", items=items, topics=m.FEEDBACK_TOPICS)


@bp.app_errorhandler(403)
def forbidden(_e):
    return render_template("error.html", message="Only the senior officer can open this page."), 403


@bp.app_errorhandler(404)
def not_found(_e):
    return render_template("error.html", message="That page does not exist."), 404


@bp.app_errorhandler(400)
def bad_request(e):
    return render_template("error.html", message=e.description), 400


@bp.app_errorhandler(413)
def too_large(_e):
    return render_template("error.html", message=f"That upload is too large. Upload at most "
                           f"{UPLOAD_MB} MB at a time, for example fewer reports at once."), 413


if __name__ == "__main__":
    create_app().run(debug=True)
