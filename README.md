# Weekly reports

A small web app for offices that still report in Word. Officers record what they did and
what they plan from any browser or phone. The senior officer reviews everything on one
dashboard and downloads the finished Word report.

It runs on one ordinary computer with Python and SQLite. No paid services are needed.

## Features

- Weekly status and next week's plan, saved as officers type
- Unfinished work carried into the next week
- Recurring activities, and a rota for the meeting chair and secretary
- Public holidays (Uganda) and absences handled in the report
- Word report built from your own template
- Import of earlier Word reports, with a preview before anything changes

## Set up

Needs Python 3.10 or newer.

```
pip install -r requirements.txt
python manage.py init       # creates sample officers and prints first-time passwords
python manage.py serve      # http://127.0.0.1:8000
```

Everyone must change their password at first sign-in. The officers created by `init` are
made up: edit `SEED_OFFICERS` in `manage.py` before running it, or change them later on the
**Admin** page.

## Make it yours

| What | Where |
|---|---|
| Office and organisation name | `WR_OFFICE_NAME`, `WR_ORG_NAME` |
| Logo | `static/logo.png` |
| Report layout and title | `report_template.docx` (keep the two tables and the heading styles) |
| Departments | `DEPARTMENTS` in `models.py` |
| Recurring activities | Admin page, or `SEED_RECURRING` in `manage.py` |
| Public holidays | `uganda_public_holidays` in `models.py` |

## Security

- Passwords are stored as hashes. Never commit `instance/`: it holds the database, the
  secret key and logs, and `.gitignore` leaves it out.
- The secret key is created on first run. To supply your own, set `WR_SECRET_KEY`.
- Before opening the app to the internet, serve it over HTTPS and set `WR_SECURE_COOKIES=1`.

## Email reminders (optional)

Set `WR_SMTP_HOST`, `WR_SMTP_PORT`, `WR_SMTP_USER`, `WR_SMTP_PASSWORD`, `WR_SMTP_FROM` and
`WR_APP_URL`, then schedule `python manage.py remind`. Add `--dry-run` to see who would be
reminded.

## Backups

All data is in `instance/weekly_reports.db`. Back it up daily.

## Hosting

`deploy/` holds the optional Windows scripts used for a pilot: a Cloudflare quick tunnel with
a Worker in front of it.

## Tests

```
python -m unittest discover tests
```

## Licence

[MIT](LICENSE)
