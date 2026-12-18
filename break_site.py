"""Break the BrightSmile site in realistic ways, so the agent has something to heal.

    python break_site.py list                 # show scenarios
    python break_site.py services_json seo    # apply one or more
    python break_site.py all                  # apply every scenario
    python break_site.py random 3             # apply 3 random scenarios
    python break_site.py restore              # put the site back to the pristine copy
    python break_site.py snapshot             # (re)save the current site as pristine

Each scenario imitates a mistake that happens on real small-business sites.
The breaker never tells the agent what it did: it only prints to this terminal.
"""
import json
import os
import random
import re
import shutil
import signal
import sys
import time
from pathlib import Path

import sitectl

ROOT = Path(__file__).resolve().parent
SITE = ROOT / "site"
PRISTINE = ROOT / ".pristine"
SKIP = {"logs", "run", "clinic.db", "__pycache__"}


def _ignore(_dir, names):
    return [n for n in names if n in SKIP]


def snapshot():
    if PRISTINE.exists():
        shutil.rmtree(PRISTINE)
    shutil.copytree(SITE, PRISTINE / "site", ignore=_ignore)
    print(f"pristine copy saved to {PRISTINE.relative_to(ROOT)}/")


def ensure_snapshot():
    if not PRISTINE.exists():
        snapshot()


def restore():
    if not PRISTINE.exists():
        sys.exit("no pristine copy yet: run `python break_site.py snapshot` on a healthy site first")
    for item in SITE.iterdir():
        if item.name in SKIP:
            continue
        shutil.rmtree(item) if item.is_dir() else item.unlink()
    for item in (PRISTINE / "site").iterdir():
        if item.name in SKIP:
            continue
        dest = SITE / item.name
        if item.is_dir():
            shutil.copytree(item, dest, ignore=_ignore, dirs_exist_ok=True)
        else:
            shutil.copy2(item, dest)
    print("site restored from pristine copy; restarting")
    print("restarted" if sitectl.restart() else "restart FAILED")


def _edit(rel, fn):
    path = SITE / rel
    text = path.read_text(encoding="utf-8")
    new = fn(text)
    if new == text:
        raise RuntimeError(f"scenario made no change to {rel} (already broken?)")
    path.write_text(new, encoding="utf-8")



def services_json():
    """A hand edit to services.json drops one comma. Every treatment page (and the
    home page) now returns 500 with a JSONDecodeError in the server log."""
    def fn(text):
        lines = text.split("\n")
        hits = [i for i, l in enumerate(lines) if re.search(r'"price_from": \d+,$', l)]
        i = hits[2]  # the third treatment: someone was updating root canal prices
        lines[i] = lines[i].rstrip(",").replace("6500", "7000")
        return "\n".join(lines)
    _edit("data/services.json", fn)
    return "removed a comma in data/services.json (root canal price edit)"


def booking_config():
    """Someone 'tidies' config.yaml and renames a key the booking code still reads.
    /book and /api/slots crash with KeyError after the restart."""
    _edit("config.yaml", lambda t: t.replace("slot_minutes:", "slot_length_minutes:", 1))
    sitectl.restart()
    return "renamed booking.slot_minutes -> slot_length_minutes in config.yaml and redeployed"


def booking_code():
    """A 'fix' for Indian date format lands in the booking code. Every date the
    form sends (ISO yyyy-mm-dd) now fails to parse: /book returns 500."""
    _edit("booking.py", lambda t: t.replace('strptime(day_str, "%Y-%m-%d")', 'strptime(day_str, "%d-%m-%Y")', 1))
    sitectl.restart()
    return "changed the date format in booking.parse_day and redeployed"


def reviews_cache():
    """The nightly reviews sync is killed halfway through writing its cache file.
    /api/reviews still returns 200, but the JSON is cut off: the home page loads,
    the reviews section stays empty and the browser console shows an error."""
    path = SITE / "data/cache/reviews_feed.json"
    data = path.read_bytes()
    path.write_bytes(data[: int(len(data) * 0.58)])
    return "truncated data/cache/reviews_feed.json at 58%"


def renamed_page():
    """Marketing renames 'Emergency care' to 'Urgent dental care' in the CMS, which
    changes its URL. Nav, footer and four blog posts still link to the old URL."""
    def fn(text):
        pages = json.loads(text)
        for p in pages:
            if p["slug"] == "emergency-care":
                p["slug"], p["title"] = "urgent-dental-care", "Urgent Dental Care"
        return json.dumps(pages, indent=2, ensure_ascii=False) + "\n"
    _edit("data/pages.json", fn)
    return "renamed /emergency-care to /urgent-dental-care (links not updated)"


def images():
    """A content editor re-uploads a doctor's photo under a new file name and
    clears its alt text, and a blog image is deleted from the server."""
    src = SITE / "static/img/doctors/dr-ananya-rao.jpg"
    src.rename(src.with_name("Dr Ananya Rao (1).JPG"))
    (SITE / "static/img/blog/soft-food.jpg").unlink()

    def fn(text):
        docs = json.loads(text)
        for d in docs:
            if d["slug"] == "dr-ananya-rao":
                d["photo_alt"] = ""
        return json.dumps(docs, indent=2, ensure_ascii=False) + "\n"
    _edit("data/doctors.json", fn)

    def fn2(text):
        svcs = json.loads(text)
        for s in svcs:
            if s["slug"] == "gum-treatment":
                s["image_alt"] = ""
        return json.dumps(svcs, indent=2, ensure_ascii=False) + "\n"
    _edit("data/services.json", fn2)
    return "renamed Dr. Ananya Rao's photo, deleted a blog image, blanked two alt texts"


def seo():
    """A bulk edit in the SEO plugin overwrites titles and descriptions on every
    treatment and doctor page with the same generic text."""
    seo_data = json.loads((SITE / "data/seo.json").read_text())
    for s in json.loads((SITE / "data/services.json").read_text()):
        seo_data[f"/services/{s['slug']}"] = {"title": "BrightSmile Dental Clinic", "description": ""}
    for d in json.loads((SITE / "data/doctors.json").read_text()):
        seo_data[f"/doctors/{d['slug']}"] = {"title": "BrightSmile Dental Clinic", "description": ""}
    seo_data["/"] = {"description": ""}
    (SITE / "data/seo.json").write_text(json.dumps(seo_data, indent=2) + "\n")
    return "overwrote SEO titles/descriptions on 15 pages"


def site_down():
    """The server process dies (out-of-memory kill) and leaves a stale pid file."""
    pid = sitectl.read_pid()
    if not sitectl.pid_alive(pid):
        raise RuntimeError("site is not running")
    os.killpg(pid, signal.SIGKILL)
    time.sleep(0.5)
    return f"killed the site process (pid {pid}) with SIGKILL"


def random_edit():
    """Someone edits a file by hand and makes a typo that no rule knows about:
    a template tag left unclosed, or a misspelt function name in app.py. The
    exact file and spot are picked at random each time."""
    if random.random() < 0.6:
        templates = [t for t in sorted((SITE / "templates").glob("*.html"))
                     if re.search(r"\{%\s*(if|for)\b[^%]*%\}", t.read_text())]
        tpl = random.choice(templates)
        tags = list(re.finditer(r"\{%\s*(if|for)\b[^%]*%\}", tpl.read_text()))
        tag = random.choice(tags).group(0)
        rel = f"templates/{tpl.name}"
        _edit(rel, lambda t: t.replace(tag, tag[:-2].rstrip(), 1))
        return f"removed the closing '%}}' from `{tag}` in {rel}"
    calls = re.findall(r"render_template\(\"([a-z_]+\.html)\"", (SITE / "app.py").read_text())
    target = random.choice(calls)
    _edit("app.py", lambda t: t.replace(f'render_template("{target}"', f'render_templte("{target}"', 1))
    sitectl.restart()
    return f"misspelt render_template when rendering {target} in app.py and redeployed"


SCENARIOS = {f.__name__: f for f in
             (services_json, booking_config, booking_code, reviews_cache, renamed_page, images, seo, site_down,
              random_edit)}
# booking_config and booking_code both break /book; `all` uses the code bug, which needs the LLM.
# Scenarios that parse services.json run before the one that corrupts it.
ALL_ORDER = ["images", "seo", "renamed_page", "reviews_cache", "booking_code", "services_json", "site_down"]


def run(names):
    ensure_snapshot()
    for name in names:
        if name not in SCENARIOS:
            sys.exit(f"unknown scenario {name!r}; try `python break_site.py list`")
        try:
            print(f"  ✗ {name}: {SCENARIOS[name]()}")
        except Exception as exc:  # keep going with the others
            print(f"  ! {name}: skipped ({exc})")


def main(argv):
    if not argv or argv[0] in {"-h", "--help", "help"}:
        print(__doc__)
    elif argv[0] == "list":
        for name, fn in SCENARIOS.items():
            print(f"{name:15} {' '.join(fn.__doc__.split())}")
    elif argv[0] == "snapshot":
        snapshot()
    elif argv[0] == "restore":
        restore()
    elif argv[0] == "all":
        run(ALL_ORDER)
    elif argv[0] == "random":
        n = int(argv[1]) if len(argv) > 1 else 2
        pool = [s for s in ALL_ORDER if s != "site_down"]
        picks = random.sample(pool, min(n, len(pool)))
        picks.sort(key=ALL_ORDER.index)
        if random.random() < 0.3:
            picks.append("site_down")
        run(picks)
    else:
        run(argv)


if __name__ == "__main__":
    main(sys.argv[1:])
