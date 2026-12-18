"""PLAN: ways to fix each kind of incident."""
import difflib
import json
import re
from pathlib import Path

import yaml

from . import llm, settings
from .memory import load_baseline

SITE = settings.SITE


def _rel(p):
    return str(Path(p).relative_to(SITE))


def _words(text):
    return set(re.findall(r"[a-z]{3,}", (text or "").lower()))


def _jaccard(a, b):
    a, b = _words(a), _words(b)
    return len(a & b) / max(1, len(a | b))


def _unique_line_edit(text, line_no, new_line):
    """Build a `replace` op for one changed line, adding neighbouring lines until it is unique."""
    lines = text.split("\n")
    for radius in range(0, 8):
        lo, hi = max(0, line_no - radius), min(len(lines), line_no + radius + 1)
        old = "\n".join(lines[lo:hi])
        if text.count(old) == 1:
            break
    new_block = lines[lo:hi]
    new_block[line_no - lo] = new_line
    return {"op": "replace", "file": None, "old": old, "new": "\n".join(new_block)}



def json_repair(inc, ctx):
    """A data file no longer parses."""
    if inc["data"].get("exc") != "JSONDecodeError":
        return None
    msg = inc["data"]["message"]
    culprits = []
    for f in sorted((SITE / "data").rglob("*.json")):
        try:
            json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            culprits.append((f, exc))
    if not culprits:
        return None
    culprits.sort(key=lambda c: str(c[1]) not in msg)  # the one whose error matches the log first
    path, err = culprits[0]
    original = text = path.read_text(encoding="utf-8")
    steps = []
    for _ in range(5):
        try:
            json.loads(text)
            break
        except json.JSONDecodeError as e:
            before = text[:e.pos].rstrip()
            after = text[e.pos:].lstrip()
            if e.msg.startswith("Expecting ',' delimiter"):
                cut = len(before)
                text = text[:cut] + "," + text[cut:]
                steps.append(f"line {e.lineno}: inserted the missing comma")
            elif e.msg.startswith(("Expecting property name", "Expecting value")) and before.endswith(",") and after[:1] in "}]":
                cut = len(before) - 1
                text = text[:cut] + text[cut + 1:]
                steps.append(f"line {e.lineno}: removed a trailing comma")
            else:
                return None  # not a mechanical slip; let Claude look at it
    else:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if isinstance(data, list) and data and all(isinstance(x, dict) for x in data):
        keys = [set(x) for x in data]
        common = set.intersection(*keys)
        odd = [i for i, k in enumerate(keys) if k != keys[0]]
        if odd and len(common) < len(keys[0]) * 0.8:
            return None  # repair produced records with a different shape; not safe
    old_lines, new_lines = original.split("\n"), text.split("\n")
    ops = []
    for i, (a, b) in enumerate(zip(old_lines, new_lines)):
        if a != b:
            op = _unique_line_edit(original, i, b)
            op["file"] = _rel(path)
            ops.append(op)
    if len(old_lines) != len(new_lines) or not ops:
        return None
    bad_line = old_lines[err.lineno - 2 if err.msg.startswith("Expecting ','") else err.lineno - 1].strip()
    return {
        "root_cause": f"{_rel(path)} is not valid JSON ({err.msg} at line {err.lineno}, column {err.colno}). "
                      f"Every page that loads this file crashed. Offending area: `{bad_line}`.",
        "ops": ops, "notes": steps,
    }


def config_key(inc, ctx):
    """Code reads a config key that no longer exists, most likely because the key was renamed."""
    if inc["data"].get("exc") != "KeyError":
        return None
    m = re.search(r"KeyError: ['\"]?([\w.-]+)['\"]?", inc["data"]["message"])
    if not m:
        return None
    missing = m.group(1)
    code = " ".join(f["code"] for f in inc["data"]["site_frames"])
    chain = re.findall(r"\[[\"'](\w+)[\"']\]", code)
    if missing not in chain:
        return None
    parents = chain[:chain.index(missing)]
    cfg_text = (SITE / "config.yaml").read_text()
    cfg = yaml.safe_load(cfg_text)
    node = cfg
    for key in parents:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    if not isinstance(node, dict) or missing in node:
        return None
    candidates = difflib.get_close_matches(missing, list(node), n=1, cutoff=0.6)
    if not candidates:
        tokens = set(missing.split("_"))
        candidates = [k for k in node if tokens <= set(k.split("_"))]
    if not candidates:
        return None
    renamed = candidates[0]
    line = next((l for l in cfg_text.split("\n") if re.match(rf"\s+{re.escape(renamed)}:", l)), None)
    if not line or cfg_text.count(line) != 1:
        return None
    section = ".".join(parents) or "(top level)"
    return {
        "root_cause": f"The code reads config `{section}.{missing}` "
                      f"({inc['data']['site_frames'][-1]['file']}:{inc['data']['site_frames'][-1]['line']}), but config.yaml "
                      f"now calls it `{renamed}`. Renaming the key back is the smallest change; the code is the contract.",
        "ops": [{"op": "replace", "file": "config.yaml", "old": line, "new": line.replace(f"{renamed}:", f"{missing}:", 1)}],
        "notes": [f"closest existing key to '{missing}' is '{renamed}'"],
    }



def restart(inc, ctx):
    import sitectl
    st = sitectl.status()
    why = "the site process is not running" if not st["process_alive"] else "the process is alive but not answering"
    stale = " (stale pid file left behind)" if st["pid"] and not st["process_alive"] else ""
    return {"root_cause": f"{inc['evidence'][0]}: {why}{stale}.", "ops": [{"op": "restart"}], "notes": []}



def rebuild_derived(inc, ctx):
    rb = yaml.safe_load((SITE / "ops.yaml").read_text())
    entry = next((d for d in rb.get("derived", []) if d["endpoint"] == inc["data"]["endpoint"]), None)
    if not entry:
        return None
    try:
        json.loads((SITE / entry["source"]).read_text())
    except (json.JSONDecodeError, FileNotFoundError):
        return None  # the source is broken too; rebuilding would not help
    try:
        size = (SITE / entry["file"]).stat().st_size
    except FileNotFoundError:
        size = 0
    return {
        "root_cause": f"{entry['endpoint']} serves the pre-built file {entry['file']} ({size} bytes), which is cut off "
                      f"mid-way (an interrupted sync). The source {entry['source']} is intact, so rebuild the file.",
        "ops": [{"op": "run", "cmd": entry["rebuild"]}], "notes": [],
    }



def relink(inc, ctx):
    """A page moved."""
    old = inc["data"]["target"]
    pages = ctx["obs"]["pages"]
    baseline = load_baseline()
    live = {p: r for p, r in pages.items() if r["status"] == 200 and r["final_path"] == p and p != old}
    target, how = None, None
    if old in baseline:
        scored = sorted(((_jaccard(baseline[old]["text"], r["text"]), p) for p, r in live.items()), reverse=True)
        if scored and scored[0][0] >= 0.6:
            target, how = scored[0][1], f"its content matches the last healthy copy of {old} ({scored[0][0]:.0%} word overlap)"
    if not target:
        # Which live page's title, heading and URL contain the words of the link text?
        stop = {"the", "and", "for", "you", "our", "what", "who", "here", "call"}
        scores = []
        for p, r in live.items():
            page_words = _words(f"{r['title']} {r['h1']} {p.replace('-', ' ').replace('/', ' ')}")
            s = 0
            for a in inc["data"]["anchors"]:
                words = _words(a) - stop
                if words:
                    s = max(s, len(words & page_words) / len(words))
            scores.append((s, p))
        scores.sort(reverse=True)
        if scores and scores[0][0] >= 0.99 and (len(scores) == 1 or scores[1][0] < 0.99):
            target, how = scores[0][1], f"it is the only page whose title, heading and URL contain all the words of the link text {inc['data']['anchors']}"
    if not target and llm.available():
        cands = [{"path": p, "title": r["title"], "h1": r["h1"]} for p, r in live.items()]
        pick, meta = llm.pick_link_target(old, inc["data"]["anchors"], cands)
        ctx.setdefault("llm_calls", []).append(meta)
        if pick in live:
            target, how = pick, f"Claude ({settings.MODEL_FAST}) matched it from link text and page titles"
    if not target:
        return None
    pattern = r"(href=\\?[\"'])" + re.escape(old) + r"(?=\\?[\"'#?])"
    ops = []
    for f in sorted(list((SITE / "templates").rglob("*.html")) + list((SITE / "data").glob("*.json"))):
        if f.name == "redirects.json":
            continue
        if re.search(pattern, f.read_text(encoding="utf-8")):
            ops.append({"op": "sub", "file": _rel(f), "pattern": pattern, "repl": r"\g<1>" + target})
    ops.append({"op": "json_set", "file": "data/redirects.json", "path": [old], "value": target})
    return {
        "root_cause": f"{old} was renamed to {target} ({how}), but {len(inc['affected'])} page(s) still link to the old URL.",
        "ops": ops, "notes": [f"links updated in {len(ops) - 1} file(s); 301 redirect added for old bookmarks"],
    }



def _norm(name):
    stem = Path(name).stem.lower()
    stem = re.sub(r"\(\d+\)|\bcopy\b|\bfinal\b|\bedited\b|\bimg_\d+\b", " ", stem)
    return re.sub(r"[^a-z0-9]+", "-", stem).strip("-")


def _referenced_images():
    refs = set()
    for f in list((SITE / "templates").rglob("*.html")) + list((SITE / "data").glob("*.json")) + [SITE / "config.yaml"]:
        refs |= set(re.findall(r"/static/img/[^\"'\s)]+", f.read_text(encoding="utf-8")))
    return refs


def find_renamed(inc, ctx):
    src = inc["data"]["src"]
    want = SITE / src.lstrip("/")
    refs = _referenced_images()
    orphans = [p for p in (SITE / "static/img").rglob("*") if p.is_file() and "/" + _rel(p) not in refs]
    best = (0, None)
    for p in orphans:
        s = difflib.SequenceMatcher(None, _norm(want.name), _norm(p.name)).ratio() + (0.05 if p.parent == want.parent else 0)
        best = max(best, (s, p), key=lambda x: x[0])
    if best[0] < 0.85:
        return None
    found = best[1]
    return {
        "root_cause": f"{src} is referenced by the site but the file was re-uploaded as '{_rel(found)}'. "
                      f"Moving it back keeps every existing reference working.",
        "ops": [{"op": "rename", "src": _rel(found), "dst": src.lstrip("/")}],
        "notes": [f"name similarity {best[0]:.0%}"],
    }


def regenerate_image(inc, ctx):
    from PIL import Image
    src = inc["data"]["src"]
    want = SITE / src.lstrip("/")
    siblings = [p for p in want.parent.glob("*") if p.is_file() and p != want] if want.parent.exists() else []
    size = Image.open(siblings[0]).size if siblings else (800, 560)
    import sys
    sys.path.insert(0, str(settings.ROOT / "tools"))
    from generate_images import motif_for
    kind = motif_for(src)
    return {
        "root_cause": f"{src} is gone from the server and no similarly named file exists. "
                      f"Generated a replacement in the site's style at the same size as its neighbours ({size[0]}x{size[1]}).",
        "ops": [{"op": "image", "file": src.lstrip("/"), "size": list(size), "kind": kind}],
        "notes": ["placeholder artwork: flag for a real photo"],
    }


def alt_text(inc, ctx):
    src = inc["data"]["src"]
    baseline = load_baseline()
    remembered = next((b["alts"][src] for b in baseline.values() if src in b.get("alts", {})), None)
    for f in sorted((SITE / "data").glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            continue
        for i, rec in enumerate(data):
            if not isinstance(rec, dict):
                continue
            key = next((k for k, v in rec.items() if v == src and f"{k}_alt" in rec), None)
            if not key:
                continue
            how = "restored the last known alt text from a healthy crawl"
            alt = remembered
            if not alt and llm.available():
                context = {k: rec[k] for k in ("name", "role", "title", "short", "excerpt", "address") if k in rec}
                alt, meta = llm.write_alt(context)
                ctx.setdefault("llm_calls", []).append(meta)
                how = f"written by Claude ({settings.MODEL_FAST}) from the record's content"
            if not alt:
                if "role" in rec:
                    alt = f"Portrait of {rec['name']}, {rec['role'].split('·')[-1].strip().lower()} at BrightSmile"
                elif "title" in rec:
                    alt = f"Illustration for the article “{rec['title']}”"
                else:
                    alt = f"{rec.get('name', 'BrightSmile Dental')}, BrightSmile Dental Clinic, Pune"
                how = "built from the record's name and role"
            return {
                "root_cause": f"{_rel(f)} record '{rec.get('slug', i)}' has an empty `{key}_alt`, so screen readers get nothing for {src}.",
                "ops": [{"op": "json_set", "file": _rel(f), "path": [i, f"{key}_alt"], "value": alt}],
                "notes": [f"alt text {how}: “{alt}”"],
            }
    return None



def drop_bad_overrides(inc, ctx):
    """Drop seo.json overrides that make titles empty or duplicated."""
    overrides = json.loads((SITE / "data/seo.json").read_text())
    pages = ctx["obs"]["pages"]
    ops, touched = [], []
    for path, issues in inc["data"]["problems"].items():
        ov = overrides.get(path)
        if not ov:
            continue
        for field in ("title", "description"):
            if field in ov:
                val = ov[field]
                rendered = pages[path]["title"] if field == "title" else pages[path]["description"]
                bad = (not val) or (val == rendered and any(field in i for i in issues))
                if bad:
                    ops.append({"op": "json_del", "file": "data/seo.json", "path": [path, field]})
                    touched.append(path)
        if ov and all(any(o["path"] == [path, f] for o in ops) for f in ov):
            ops = [o for o in ops if o["path"][0] != path] + [{"op": "json_del", "file": "data/seo.json", "path": [path]}]
    if not ops:
        return None
    return {
        "root_cause": f"data/seo.json overrides (a bulk SEO edit) replace the page's own title/description with "
                      f"empty or identical text on {len(set(touched))} page(s). Removing the bad overrides restores each page's own metadata.",
        "ops": ops, "notes": [],
    }


def _sentence_cut(text, limit=155):
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return (cut[:cut.rfind(". ") + 1] if ". " in cut[60:] else cut[:cut.rfind(" ")] + "…")


def rewrite_seo(inc, ctx):
    pages = ctx["obs"]["pages"]
    targets = [{"path": p, "h1": pages[p]["h1"], "text": pages[p]["text"][:600]} for p in inc["data"]["problems"]]
    generated, how = None, "built from each page's heading and first paragraph"
    if llm.available():
        generated, meta = llm.write_seo(targets)
        ctx.setdefault("llm_calls", []).append(meta)
        how = f"written by Claude ({settings.MODEL_FAST})"
    if not generated:
        generated = {}
        for t in targets:
            rec = pages[t["path"]]
            title = f"{rec['h1'] or rec['title']} | BrightSmile"
            generated[t["path"]] = {"title": title[:65], "description": _sentence_cut(rec["first_p"] or rec["text"])}
    # make sure every title is unique across the site
    used = {r["title"] for p, r in pages.items() if p not in generated}
    for p, meta in generated.items():
        if meta["title"] in used:
            meta["title"] = meta["title"].replace(" | BrightSmile", f" · {p.rstrip('/').split('/')[-1].replace('-', ' ').title()} | BrightSmile")
        used.add(meta["title"])
    ops = [{"op": "json_set", "file": "data/seo.json", "path": [p], "value": m} for p, m in generated.items()]
    return {"root_cause": f"{len(ops)} page(s) lack a unique title/description.", "ops": ops, "notes": [f"copy {how}"]}



def _files_for(inc):
    names = []
    for f in inc.get("data", {}).get("site_frames", []):
        names.append(f["file"])
    if inc["kind"] in ("site_down",) or inc.get("data", {}).get("exc") in ("KeyError", "TypeError", "ValueError"):
        names += ["config.yaml"]
    if inc["kind"] == "site_down":
        names += ["app.py", "booking.py"]
    if inc["kind"] == "api_malformed":
        names += ["app.py", "ops.yaml"]
    if inc["kind"] == "js_error":
        names += ["static/js/site.js"]
    if inc.get("data", {}).get("exc") == "JSONDecodeError":
        for f in sorted((SITE / "data").glob("*.json")):
            try:
                json.loads(f.read_text())
            except json.JSONDecodeError:
                names.append(_rel(f))
    files = {}
    for n in dict.fromkeys(names):
        p = SITE / n
        if p.exists() and p.stat().st_size < 60_000:
            files[n] = p.read_text(encoding="utf-8")
    return files


def llm_code_fix(inc, ctx):
    from .memory import Memory  # noqa: F401  (lessons come through ctx)
    if inc["kind"] == "site_down" and not inc["data"].get("startup_traceback"):
        return None  # nothing for Claude to read yet; a plain restart comes first
    files = _files_for(inc)
    if not files:
        return None
    data, meta = llm.propose_fix(inc, files, ctx["lessons"](inc["kind"]), ctx.get("previous_attempts", []))
    ctx.setdefault("llm_calls", []).append(meta)
    if not data or not data["edits"] and not data["commands"]:
        return None
    ops = [{"op": "replace", "file": e["file"], "old": e["old"], "new": e["new"]} for e in data["edits"]]
    ops += [{"op": "run", "cmd": c} for c in data["commands"]]
    if data["restart"]:
        ops.append({"op": "restart"})
    return {"root_cause": data["root_cause"], "ops": ops,
            "notes": [f"proposed by Claude ({meta.get('model')}, confidence {data['confidence']:.0%}, "
                      f"{meta.get('input_tokens', 0)}+{meta.get('output_tokens', 0)} tokens)"]}



def revert_recent(inc, ctx):
    """Works for any failure: put back the files that changed since the last healthy check."""
    from . import known_good
    modified, deleted = known_good.changed()
    files = modified + deleted
    if not files:
        return None
    text = json.dumps(inc, default=str)
    named = [f for f in files if f in text or Path(f).name in text]
    pick = named or files
    return {
        "root_cause": f"Unknown failure. {len(files)} file(s) changed since the last healthy check "
                      f"({', '.join(files[:6])}{'…' if len(files) > 6 else ''}); "
                      + (f"the error points at {', '.join(named)}, so put that back." if named
                         else "none is named in the error, so put them all back.")
                      + " This undoes the recent edit rather than repairing it: a human should redo the intended change.",
        "ops": [{"op": "restore_file", "file": f} for f in pick],
        "notes": [f"last-resort fallback: restored {', '.join(pick)} from agent_state/known_good/"],
    }


STRATEGIES = {
    "site_down": ["rule:restart", "llm:code_fix", "rule:revert_recent"],
    "server_error": ["rule:json_repair", "rule:config_key", "llm:code_fix", "rule:revert_recent"],
    "api_malformed": ["rule:rebuild_derived", "llm:code_fix", "rule:revert_recent"],
    "broken_link": ["rule:relink", "rule:revert_recent"],
    "missing_image": ["rule:find_renamed", "rule:regenerate_image", "rule:revert_recent"],
    "missing_alt": ["rule:alt_text", "rule:revert_recent"],
    "seo_metadata": ["rule:drop_bad_overrides", "rule:rewrite_seo", "rule:revert_recent"],
    "js_error": ["llm:code_fix", "rule:revert_recent"],
}

FUNCS = {
    "rule:restart": restart, "rule:json_repair": json_repair, "rule:config_key": config_key,
    "rule:rebuild_derived": rebuild_derived, "rule:relink": relink, "rule:find_renamed": find_renamed,
    "rule:regenerate_image": regenerate_image, "rule:alt_text": alt_text,
    "rule:drop_bad_overrides": drop_bad_overrides, "rule:rewrite_seo": rewrite_seo, "llm:code_fix": llm_code_fix,
    "rule:revert_recent": revert_recent,
}
