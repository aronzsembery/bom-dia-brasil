# Bom Dia, Brasil

A daily Brazilian Portuguese lesson (A1–A2): an email every morning at ~07:30 Zurich time plus an
interactive lesson page, sharing one origin with Verb Passport so progress is shared.

- `generate.py`: fetches Brazilian RSS feeds, asks Claude (`claude-sonnet-5-5`) for a lesson as strict JSON,
  validates it (one retry), saves `lessons/YYYY-MM-DD.json`, updates `lessons/index.json` and `state/seen.json`,
  renders and sends the email through Resend.
- `lesson.html?date=YYYY-MM-DD`: the interactive lesson. `grader.js` does lenient, meaning-first checking of open answers.
- `index.html`: lesson archive and streak. `verb_passport.html`: Verb Passport.
- `.github/workflows/daily.yml`: the daily cron (06:10 UTC) and a manual "Run workflow" button.

## Run locally

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export ANTHROPIC_API_KEY=...            # generate
.venv/bin/python generate.py
.venv/bin/python generate.py --preview  # out/email.html
export RESEND_API_KEY=... TO_EMAIL=...  # send
.venv/bin/python generate.py --send
python3 -m http.server 8765             # then open http://127.0.0.1:8765/
```

## GitHub settings

- Secrets: `ANTHROPIC_API_KEY`, `RESEND_API_KEY`, `TO_EMAIL`.
- Optional variable: `DESTINATION` (e.g. "Salvador, Bahia") to tailor culture notes.
- Pages: Settings → Pages → Deploy from branch → `main` / root.
