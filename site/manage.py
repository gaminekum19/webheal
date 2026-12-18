"""Small maintenance commands for the BrightSmile site.

    python manage.py rebuild-reviews-cache   # regenerate data/cache/reviews_feed.json
    python manage.py init-db                 # create the SQLite tables
"""
import json
import sys
from pathlib import Path

import yaml

BASE = Path(__file__).resolve().parent


def rebuild_reviews_cache():
    reviews = json.loads((BASE / "data" / "reviews.json").read_text(encoding="utf-8"))
    branches = {b["slug"]: b["name"] for b in json.loads((BASE / "data" / "branches.json").read_text(encoding="utf-8"))}
    reviews = sorted(reviews, key=lambda r: r["date"], reverse=True)
    feed = {
        "average": round(sum(r["rating"] for r in reviews) / len(reviews), 1),
        "count": len(reviews),
        "source": "Google Business Profile (synced nightly)",
        "reviews": [dict(r, branch_name=branches.get(r["branch"], r["branch"])) for r in reviews[:6]],
    }
    out = BASE / "data" / "cache" / "reviews_feed.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(feed, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out)
    print(f"wrote {out.relative_to(BASE)} ({len(feed['reviews'])} reviews)")


def init_db():
    import booking
    cfg = yaml.safe_load((BASE / "config.yaml").read_text())
    booking._db(cfg).close()
    print("database ready")


COMMANDS = {"rebuild-reviews-cache": rebuild_reviews_cache, "init-db": init_db}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        sys.exit(__doc__)
    COMMANDS[sys.argv[1]]()
