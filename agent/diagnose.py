"""DIAGNOSE: turn raw symptoms into a short list of incidents, one per root cause."""
import hashlib
import re
from collections import defaultdict

ORDER = ["site_down", "server_error", "api_malformed", "broken_link", "missing_image", "missing_alt", "seo_metadata", "js_error"]
SEO_SKIP = {"/book/confirmed"}


def _short(paths, n=6):
    paths = sorted(paths)
    return ", ".join(paths[:n]) + (f" (+{len(paths) - n} more)" if len(paths) > n else "")


def _digits_out(s):
    return re.sub(r"\d+", "N", s)


def diagnose(obs):
    if not obs["reachable"]:
        tb = None
        m = re.findall(r"(Traceback \(most recent call last\):.*?)(?=\n\d{4}-\d\d-\d\d |\Z)", obs.get("log_tail", ""), re.S)
        if m:
            tb = m[-1]
        return [{
            "kind": "site_down", "signature": "site_down",
            "title": "Site is not responding",
            "evidence": [obs.get("error", "unreachable")],
            "affected": ["/"],
            "data": {"log_tail": obs.get("log_tail", "")[-3000:], "startup_traceback": tb},
        }]

    pages = obs["pages"]
    incidents = []
    broken_pages = {p for p, r in pages.items() if r["status"] >= 500}

    groups = defaultdict(list)
    for err in obs["server_errors"]:
        frame = err["site_frames"][-1] if err["site_frames"] else {"file": "?", "line": 0, "func": "?"}
        key = (err["exc"], frame["file"], frame["func"])
        groups[key].append(err)
    explained = set()
    for (exc, file, func), errs in groups.items():
        paths = sorted({e["path"] for e in errs})
        explained.update(paths)
        sample = errs[0]
        incidents.append({
            "kind": "server_error",
            "signature": f"server_error:{exc}:{file}:{func}:{_digits_out(sample['message'])[:80]}",
            "title": f"{len(paths)} page(s) crash with {exc} in {file} ({func})",
            "evidence": [f"HTTP 500 on {_short(paths)}", f"log: {sample['message']}"] +
                        [f"  at {f['file']}:{f['line']} in {f['func']}: {f['code']}" for f in sample["site_frames"]],
            "affected": paths,
            "data": {"exc": exc, "message": sample["message"], "traceback": sample["traceback"],
                     "site_frames": sample["site_frames"]},
        })
    unexplained = broken_pages - explained
    if unexplained:
        incidents.append({
            "kind": "server_error", "signature": "server_error:unlogged",
            "title": f"{len(unexplained)} page(s) return 5xx with nothing in the server log",
            "evidence": [f"HTTP 5xx on {_short(unexplained)}"], "affected": sorted(unexplained),
            "data": {"exc": None, "message": "", "traceback": "", "site_frames": []},
        })

    for ep, info in obs["apis"].items():
        if info.get("status") == 200 and not info.get("valid_json"):
            users = [p for p, r in pages.items() if ep in r["endpoints"]]
            console = sorted({c for p in users for c in pages[p]["console"] if "reviews" in c.lower() or "json" in c.lower()})
            empty = [p for p in users for w in pages[p]["widgets"] if w["endpoint"] == ep and w["state"] != "loaded"]
            incidents.append({
                "kind": "api_malformed", "signature": f"api_malformed:{ep}",
                "title": f"{ep} returns HTTP 200 but invalid JSON" + (f"; widget empty on {len(empty)} page(s)" if empty else ""),
                "evidence": [f"{ep}: {info.get('error')} ({info.get('bytes')} bytes, ends with {info.get('tail', '')[-60:]!r})"] +
                            [f"console: {c}" for c in console[:3]] + ([f"empty widget on {_short(empty)}"] if empty else []),
                "affected": [ep] + users,
                "data": {"endpoint": ep, **info},
            })

    dead = defaultdict(lambda: {"sources": set(), "texts": set()})
    for src, rec in pages.items():
        if src in broken_pages or rec["status"] >= 400:
            continue
        for link in rec["links"]:
            p = link.get("path")
            if p and obs["link_status"].get(p) == 404:
                dead[p]["sources"].add(src)
                if link["text"]:
                    dead[p]["texts"].add(link["text"])
    for target, d in dead.items():
        incidents.append({
            "kind": "broken_link", "signature": f"broken_link:{target}",
            "title": f"{target} is 404 but {len(d['sources'])} page(s) still link to it",
            "evidence": [f"linked from {_short(d['sources'])}", f"link text: {sorted(d['texts'])}"],
            "affected": sorted(d["sources"]),
            "data": {"target": target, "anchors": sorted(d["texts"])},
        })

    img_users = defaultdict(set)
    for p, rec in pages.items():
        if p in broken_pages:
            continue
        for img in rec["images"]:
            img_users[img["src"]].add(p)
    for src, status in obs["image_status"].items():
        if status == 404 and img_users.get(src):
            incidents.append({
                "kind": "missing_image", "signature": f"missing_image:{src}",
                "title": f"Image {src} is missing (404) on {len(img_users[src])} page(s)",
                "evidence": [f"GET {src} -> 404", f"shown on {_short(img_users[src])}"],
                "affected": sorted(img_users[src]),
                "data": {"src": src},
            })

    no_alt = defaultdict(set)
    for p, rec in pages.items():
        if rec["status"] != 200:
            continue
        for img in rec["images"]:
            if img["in_main"] and not (img["alt"] or "").strip():
                no_alt[img["src"]].add(p)
    for src, ps in no_alt.items():
        incidents.append({
            "kind": "missing_alt", "signature": f"missing_alt:{src}",
            "title": f"Image {src} has no alt text on {len(ps)} page(s)",
            "evidence": [f"<img src=\"{src}\" alt=\"\"> in main content of {_short(ps)}"],
            "affected": sorted(ps), "data": {"src": src},
        })

    ok_pages = {p: r for p, r in pages.items() if r["status"] == 200 and p not in SEO_SKIP and r["final_path"] == p}
    by_title, by_desc = defaultdict(list), defaultdict(list)
    for p, r in ok_pages.items():
        by_title[r["title"]].append(p)
        by_desc[r["description"] or ""].append(p)
    problems = {}
    for p, r in ok_pages.items():
        issues = []
        if not r["title"]:
            issues.append("empty title")
        elif len(by_title[r["title"]]) > 1:
            issues.append(f"title shared with {len(by_title[r['title']]) - 1} other page(s)")
        if not r["description"]:
            issues.append("empty meta description")
        elif len(by_desc[r["description"]]) > 1:
            issues.append("duplicate meta description")
        elif len(r["description"]) < 50:
            issues.append("meta description too short")
        if issues:
            problems[p] = issues
    if problems:
        key = hashlib.md5(",".join(sorted(problems)).encode()).hexdigest()[:8]
        incidents.append({
            "kind": "seo_metadata", "signature": f"seo_metadata:{key}",
            "title": f"{len(problems)} page(s) have empty or duplicate SEO titles/descriptions",
            "evidence": [f"{p}: {', '.join(i)} (title={ok_pages[p]['title']!r})" for p, i in sorted(problems.items())][:20],
            "affected": sorted(problems), "data": {"problems": problems},
        })

    explained_console = ("Failed to load resource", "[reviews]")
    js = defaultdict(set)
    for p, r in pages.items():
        if r["status"] == 200:
            for c in r["console"]:
                if not any(x in c for x in explained_console):
                    js[c[:200]].add(p)
    for msg, ps in js.items():
        incidents.append({
            "kind": "js_error", "signature": f"js_error:{_digits_out(msg)[:80]}",
            "title": f"JavaScript error on {len(ps)} page(s)", "evidence": [msg, f"on {_short(ps)}"],
            "affected": sorted(ps), "data": {"message": msg},
        })

    incidents.sort(key=lambda i: ORDER.index(i["kind"]))
    return incidents
