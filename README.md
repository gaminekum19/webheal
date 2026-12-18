# WebHeal

A small agent that keeps a local business website running. It checks the site on a schedule, finds what's broken, fixes it, checks again, and writes down what happened. It also learns from its own log, so the second time a problem shows up it's fixed faster.

The site is **BrightSmile Dental Clinic**, a Flask app with 34 pages (treatments, dentists, clinics, blog, booking form, reviews widget).

## Run it

Needs Python 3.10+ on macOS or Linux. Free to run: no API key or account needed.

```bash
git clone https://github.com/gaminekum19/webheall.git
cd webheall
./demo.sh
```

First run sets up a venv, installs packages and headless Chromium, and creates the database.

- Site: http://127.0.0.1:5055 (the **WebHeal** button bottom left opens the dashboard)
- Dashboard: http://127.0.0.1:5056

The agent checks every 30 s. Change it with `./demo.sh --every 60`.

Optional: `export ANTHROPIC_API_KEY=...` before `./demo.sh` lets Claude fix code bugs that no rule covers.

### Try it

1. On the dashboard, click **Break everything**.
2. Reload the site. Pages crash, images are missing, links are dead.
3. Wait for the next check. The dashboard shows each problem, the fix, and the recheck.
4. Click **Break everything** again. This time the fixes come from memory.

### Without the dashboard

```bash
python sitectl.py start
python break_site.py all
python -m agent check
python -m agent memory
python break_site.py restore
```

`python -m agent watch --every 300` runs checks on a schedule in the terminal.

## What it can fix

| Failure | What you see | Fix |
|---|---|---|
| Missing comma in `services.json` | 14 pages return 500 | Finds the broken file from the trace and adds the comma |
| Config key renamed | Booking page 500 (`KeyError`) | Renames the key back to what the code reads |
| Bad edit in `booking.py` | Booking page 500 | Claude repairs it, or without a key the file is put back |
| Random typo in a template or `app.py` | Pages using it return 500 | Same as above |
| Reviews cache half-written | Page is 200 but reviews are empty | Rebuilds the cache from `reviews.json` |
| Page renamed | Dead links on every page | Finds the new page, updates links, adds a redirect |
| Photo renamed / image deleted / alt text wiped | Broken images, no alt text | Moves the file back, generates a replacement, restores alt text |
| Bad bulk SEO edit | 15 duplicate titles | Removes the bad overrides |
| Server killed | Nothing loads | Restarts it |

`break_site.py` makes each of these happen. It doesn't tell the agent anything.

## How it works

```
every N seconds:
  observe -> diagnose -> plan -> apply -> recheck -> log -> learn
                                    ^          |
                                    +-- rollback and try next (max 3)
```

- **observe.py**: crawls every page with headless Chromium. Records status codes, console errors, links, images, alt text, titles, API responses, and new lines in the server log.
- **diagnose.py**: groups symptoms by root cause. 14 crashes from the same line = 1 incident.
- **strategies.py**: picks a fix in this order:
  1. memory (same problem fixed before)
  2. rules, ordered by past success
  3. Claude, if a key is set
  4. revert: put back the files that changed since the last healthy check
- **actions.py**: applies the fix with backups so it can be rolled back exactly.
- **loop.py**: rechecks the affected pages. If the problem is still there, or something else broke, it rolls back and tries the next option.
- **logbook.py**: writes `logs/HEAL_LOG.md` (readable) and `logs/heal_log.jsonl`.
- **memory.py**: `agent_state/memory.json` keeps fixes that worked, success rates per rule, and lessons from failed attempts.
- **dashboard.py**: runs the scheduled checks and shows the history.

The agent only knows the site through `site/ops.yaml` (how to start it, where the log is, which files are generated from which) and what it can see by crawling.

## Models

| Model | Used for | Why |
|---|---|---|
| `claude-sonnet-5-5` | Reading stack traces and fixing code | Needs proper reasoning but runs on a schedule, so speed and cost matter |
| `claude-haiku-5-5` | Alt text, SEO titles, picking a link target | Short text, cheap and fast |

Both return JSON through structured outputs. Claude is called only after memory and rules fail, and a fix that works is remembered so it isn't paid for twice. Models can be changed with `WEBHEAL_MODEL_REASONING` and `WEBHEAL_MODEL_FAST`.

## Limitations

- Only catches problems that show up as an error. Wrong text, a wrong price or a CSS change go unnoticed.
- Without a key, an unknown code bug is fixed by undoing the edit, not repairing it. The log says so.
- Rules are written for this kind of site (JSON data, YAML config, Jinja templates).
- It edits files in place. A real setup should open a pull request instead.

## With one more week

1. Send fixes as pull requests, auto-merge only the ones from memory.
2. Screenshot diffs to catch visual breakage.
3. Run a real booking and contact form submission on every check.
4. Turn repeated Claude fixes into new rules.
5. Alerts (Slack/email) when something can't be fixed.
6. More failure types: timeouts, full disk, bad dependency upgrade, mobile-only bugs.
7. Measure fix rate and cost per model on repeated breaker runs.
