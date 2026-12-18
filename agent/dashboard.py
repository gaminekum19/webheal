"""WebHeal dashboard: the healing history on one page, plus buttons for the demo."""
import contextlib
import io
import json
import re
import sys
import threading
import time

from flask import Flask, jsonify, request

from . import settings
from .logbook import JSONL

sys.path.insert(0, str(settings.ROOT))
import break_site  # noqa: E402
import sitectl  # noqa: E402

app = Flask(__name__)
STATE = {"running": None, "output": "", "started": None}
SCHEDULE = {"every": 0, "next": None}
LOCK = threading.Lock()
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class _Tee(io.TextIOBase):
    def write(self, s):
        STATE["output"] += ANSI.sub("", s)
        return len(s)


def _run(label, fn):
    with LOCK:
        if STATE["running"]:
            return False
        STATE.update(running=label, output="", started=time.time())

    def work():
        try:
            with contextlib.redirect_stdout(_Tee()):
                fn()
        except Exception as exc:  # show it on the page instead of dying quietly
            STATE["output"] += f"\nERROR: {exc}\n"
        finally:
            STATE["running"] = None
    threading.Thread(target=work, daemon=True).start()
    return True


def _scheduler():
    """Run a check every SCHEDULE['every'] seconds."""
    from .loop import run_cycle
    SCHEDULE["next"] = time.time() + 5
    while True:
        time.sleep(1)
        if time.time() < SCHEDULE["next"]:
            continue
        prev = STATE["output"]
        if _run("scheduled check running", lambda: run_cycle(trigger="scheduled")):
            while STATE["running"]:
                time.sleep(1)
            if prev and "done: 0 found" in STATE["output"]:
                STATE["output"] = prev.rstrip() + f"\n{time.strftime('%H:%M:%S')} scheduled check: site healthy\n"
            SCHEDULE["next"] = time.time() + SCHEDULE["every"]
        else:
            SCHEDULE["next"] = time.time() + 5


def read_history():
    cycles = {}
    if not JSONL.exists():
        return []
    for line in JSONL.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        cid = str(e.get("cycle", "")).split(".")[0]
        c = cycles.setdefault(cid, {"id": cid, "time": e.get("time"), "incidents": [], "summary": None, "pages": 0})
        if e["type"] == "incident":
            c["incidents"].append(e)
        elif e["type"] == "summary":
            c["summary"] = e
        elif e["type"] == "check":
            c["pages"] = max(c["pages"], e.get("pages") or 0)
    ordered = sorted(cycles.values(), key=lambda c: c["id"])
    last_skipped = set()
    for c in ordered:
        sm = c["summary"] or {}
        skipped = sorted(i["signature"] for i in c["incidents"] if i["status"] == "skipped")
        c["repeat"] = (sm.get("trigger") == "scheduled" and bool(skipped) and len(skipped) == len(c["incidents"])
                       and set(skipped) <= last_skipped)
        if c["incidents"]:
            last_skipped = set(skipped)
    return ordered[::-1]


LABELS = {
    "services_json": "one missing comma → 14 pages crash",
    "booking_config": "renamed config key → booking crashes",
    "booking_code": "bad date-format edit → booking crashes",
    "random_edit": "a random typo in a template or app.py, no rule knows it",
    "reviews_cache": "half-written file → reviews vanish, page still 200",
    "renamed_page": "page renamed → links 404 everywhere",
    "images": "photo renamed, image deleted, alt text wiped",
    "seo": "bulk edit → 15 duplicate titles",
    "site_down": "server process killed",
}


@app.route("/font.woff2")
def font():
    from flask import send_file
    return send_file(settings.SITE / "static/fonts/schibsted-grotesk-latin.woff2", mimetype="font/woff2")


@app.route("/api/state")
def api_state():
    history = read_history()
    incidents = [i for c in history for i in c["incidents"]]
    fixed = [i for i in incidents if i["status"] == "fixed"]
    return jsonify(
        site=sitectl.status(),
        running=STATE["running"], output=STATE["output"][-8000:],
        totals={
            "checks": len(history), "found": len(incidents), "fixed": len(fixed),
            "memory": sum(1 for i in fixed if i.get("strategy") == "memory"),
            "claude": sum(1 for i in fixed if str(i.get("strategy", "")).startswith("llm")),
            "avg_seconds": round(sum(i.get("seconds", 0) for i in fixed) / len(fixed), 1) if fixed else 0,
        },
        history=history[:80],
        scenarios={name: " ".join(fn.__doc__.split()) for name, fn in break_site.SCENARIOS.items()},
        claude=bool(settings.USE_LLM),
        schedule={"every": SCHEDULE["every"],
                  "next_in": max(0, round(SCHEDULE["next"] - time.time())) if SCHEDULE["next"] else None},
        labels=LABELS,
        learned=learned(),
    )


@app.route("/log")
def plain_log():
    """The plain-English log (logs/HEAL_LOG.md) exactly as the agent wrote it."""
    from .logbook import MD
    text = MD.read_text(encoding="utf-8") if MD.exists() else "No log yet."
    return text, 200, {"Content-Type": "text/plain; charset=utf-8"}


def learned():
    from .memory import Memory
    data = Memory().summary()
    return {
        "fixes": [{"kind": f["kind"], "how": f["learned_from"], "used": f["successes"], "failed": f["failures"],
                   "root_cause": f["root_cause"][:180]} for f in data["fixes"].values()],
        "strategies": {k: {n: f"{v['ok']}/{v['ok'] + v['fail']}" for n, v in st.items()} for k, st in data["strategies"].items()},
        "lessons": len(data["lessons"]),
    }


@app.post("/api/break")
def api_break():
    names = request.json.get("scenarios") or []
    if names == ["all"]:
        # start from the clean site so the run is the same every time
        def work():
            break_site.restore()
            break_site.run(break_site.ALL_ORDER)
    else:
        def work():
            break_site.run(names)
    ok = _run("breaking the site", work)
    return jsonify(ok=ok)


@app.post("/api/check")
def api_check():
    from .loop import run_cycle
    return jsonify(ok=_run("manual check running", run_cycle))


@app.post("/api/restore")
def api_restore():
    return jsonify(ok=_run("restoring the pristine site", break_site.restore))


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>WebHeal · healing log</title>
<style>
@font-face{font-family:"Schibsted Grotesk";font-weight:400 700;src:url(/font.woff2) format("woff2")}
:root{--paper:#f5f3ee;--ink:#232826;--ink2:#5b625e;--line:#d9d4ca;--sage:#5e7464;--ok:#2f6b4f;--bad:#a4472e;--warn:#9a6a12}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.5 "Schibsted Grotesk",Helvetica,Arial,sans-serif}
.wrap{max-width:1240px;margin:0 auto;padding:28px 40px 80px}
header{display:flex;justify-content:space-between;align-items:baseline;border-bottom:1px solid var(--ink);padding-bottom:14px}
h1{font-weight:500;letter-spacing:-.03em;margin:0;font-size:2rem}h2{font-weight:500;font-size:1.25rem;margin:0}
.muted{color:var(--ink2)}a{color:inherit}
.stats{display:grid;grid-template-columns:repeat(6,1fr);border-bottom:1px solid var(--line)}
.stat{padding:18px 0}.stat b{display:block;font-size:2rem;font-weight:500;letter-spacing:-.03em;font-variant-numeric:tabular-nums}
.stat span{font-size:.8rem;letter-spacing:.08em;text-transform:uppercase;color:var(--ink2)}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px}
.grid{display:grid;grid-template-columns:330px 1fr;gap:40px;margin-top:28px}
.panel h3{font-size:.78rem;letter-spacing:.1em;text-transform:uppercase;color:var(--ink2);font-weight:500;margin:0 0 10px;border-top:1px solid var(--ink);padding-top:10px}
button{font:inherit;cursor:pointer;border:1px solid var(--ink);background:none;color:var(--ink);padding:8px 12px;border-radius:2px;text-align:left}
button:hover{background:var(--ink);color:var(--paper)}button:disabled{opacity:.4;cursor:default}
.primary{background:var(--ink);color:var(--paper)}.primary:hover{background:var(--sage)}
.scen{display:grid;gap:6px;margin-bottom:22px}.scen button{display:grid;gap:2px}
.scen small{color:var(--ink2);font-size:.75rem}.scen button:hover small{color:#cfd3ce}
.actions{display:grid;grid-template-columns:1fr 1fr;gap:6px;margin-bottom:22px}
pre.out{background:var(--ink);color:#dfe3dd;padding:14px;font:12px/1.5 ui-monospace,Menlo,monospace;white-space:pre-wrap;max-height:420px;overflow:auto;margin:0;border-radius:2px}
.cycle{border-top:1px solid var(--ink);padding-top:12px;margin-bottom:34px}
.cycle-head{display:flex;justify-content:space-between;gap:16px;margin-bottom:10px}
.inc{border:1px solid var(--line);background:#fbfaf7;margin-bottom:10px;border-radius:2px}
.inc summary{list-style:none;cursor:pointer;display:grid;grid-template-columns:110px 130px 1fr auto;gap:14px;align-items:center;padding:12px 14px}
.inc summary::-webkit-details-marker{display:none}
.badge{font-size:.72rem;letter-spacing:.06em;text-transform:uppercase;padding:3px 8px;border-radius:2px;font-weight:600;text-align:center}
.fixed{background:#dfeadf;color:var(--ok)}.failed{background:#f3dfd8;color:var(--bad)}.skipped{background:#f1e8d2;color:var(--warn)}
.kind{font-size:.8rem;color:var(--ink2)}.how{font-size:.8rem;color:var(--ink2);white-space:nowrap}
.body{padding:2px 14px 16px;border-top:1px solid var(--line)}
.body dt{font-size:.75rem;letter-spacing:.08em;text-transform:uppercase;color:var(--ink2);margin-top:12px}.body dd{margin:4px 0 0}
.pages a{display:inline-block;margin:2px 6px 2px 0;font-size:.85rem}
.diff{font:12px/1.45 ui-monospace,Menlo,monospace;background:#fff;border:1px solid var(--line);padding:10px;white-space:pre;overflow:auto;max-height:340px}
.diff span{display:block}.diff .a{color:var(--ok);background:#eef5ee}.diff .r{color:var(--bad);background:#faeeea}
.attempt{border-left:3px solid var(--line);padding-left:10px;margin-top:10px}.attempt.ok{border-color:var(--ok)}.attempt.no{border-color:var(--bad)}
.empty{padding:40px 0;color:var(--ink2)}
.latest{border:1px solid var(--line);background:#fff;padding:16px 18px;margin:0 0 22px}
.latest.ok{border-left:4px solid var(--ok)}.latest.bad{border-left:4px solid var(--bad)}.latest.busy{border-left:4px solid var(--warn)}
.latest h4{margin:0 0 6px;font-size:1.05rem;font-weight:600}.latest ul{margin:8px 0 0;padding:0;list-style:none}
.latest li{padding:5px 0;border-top:1px solid var(--line);display:flex;gap:10px;align-items:baseline;font-size:.92rem}
.latest li .badge{flex:none}
.quiet{padding:10px 0;border-top:1px solid var(--line);color:var(--ink2);font-size:.9rem}
.sched{margin:0 0 12px;padding:12px 14px;border:1px solid var(--line);background:#fff}.sched b{font-variant-numeric:tabular-nums}
.learned{font-size:.88rem}.learned .fx{border-top:1px solid var(--line);padding:8px 0}.learned .fx b{font-weight:600}
.learned .rc{color:var(--ink2);display:block;margin-top:2px}
.trig{font-size:.72rem;letter-spacing:.08em;text-transform:uppercase;color:var(--sage);margin-right:6px}
</style></head><body><div class="wrap">
<header><div><h1>WebHeal</h1><span class="muted">Self-healing agent for <a href="__SITE__" target="_blank">BrightSmile Dental Clinic</a></span></div>
<div style="text-align:right"><div id="site"></div><a href="/log" target="_blank" class="muted" style="font-size:.85rem">Open the plain log (logs/HEAL_LOG.md) ↗</a></div></header>
<div class="stats" id="stats"></div>
<div class="grid">
 <div class="panel">
  <h3>1 · Simulate a failure (demo only)</h3><div class="scen" id="scen"></div>
  <h3>2 · The agent heals it on its own</h3>
  <p class="sched" id="sched"></p>
  <div class="actions"><button onclick="post('/api/restore')">Restore pristine site</button></div>
  <h3>Agent output <span id="running" class="muted"></span></h3><pre class="out" id="out">Nothing running.</pre>
  <h3>3 · What it learned (agent_state/memory.json)</h3><div id="learned" class="learned"></div>
 </div>
 <div><div id="latest" class="latest"></div><h3 style="font-size:.78rem;letter-spacing:.1em;text-transform:uppercase;color:var(--ink2);font-weight:500;margin:0 0 10px">Healing history: newest first</h3><div id="history"></div></div>
</div></div>
<script>
const SITE = "__SITE__";
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const open = new Set();
async function post(url, body){ await fetch(url,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body||{})}); refresh(); }
function diff(t){ return t.replace(/\n$/,"").split("\n").map(l => `<span class="${l.startsWith("+")&&!l.startsWith("+++")?"a":l.startsWith("-")&&!l.startsWith("---")?"r":""}">${esc(l)||" "}</span>`).join(""); }
function how(s){ if(!s) return ""; if(s==="memory") return "from memory · no LLM"; if(s.startsWith("llm")) return "by Claude"; if(s==="rule:revert_recent") return "undid the recent edit"; return "by rule " + s.replace("rule:",""); }
function incident(i, key){
  const pages = (i.affected||[]).filter(p=>p.startsWith("/")&&!p.startsWith("/api")).slice(0,12).map(p=>`<a href="${SITE}${p}" target="_blank">${esc(p)}</a>`).join("");
  const more = (i.affected||[]).length>12 ? ` <span class="muted">+${i.affected.length-12} more</span>` : "";
  const attempts = (i.attempts||[]).map((a,n)=>`<div class="attempt ${a.ok?"ok":"no"}"><b>Attempt ${n+1}: ${esc(a.strategy)}</b> ${a.ok?"✓ worked":"✗ did not work, rolled back"}
     ${a.root_cause?`<dl><dt>Root cause</dt><dd>${esc(a.root_cause)}</dd></dl>`:""}
     ${(a.notes||[]).length?`<dd class="muted">${a.notes.map(esc).join("<br>")}</dd>`:""}
     ${a.diff?`<dl><dt>What changed</dt><dd><div class="diff">${diff(a.diff)}</div></dd></dl>`:""}
     ${a.verify?`<dl><dt>Recheck</dt><dd>${esc(a.verify)}</dd></dl>`:""}${a.error?`<dl><dt>Error</dt><dd>${esc(a.error)}</dd></dl>`:""}</div>`).join("");
  return `<details class="inc" data-key="${key}" ${open.has(key)?"open":""}><summary><span class="badge ${i.status}">${i.status}</span><span class="kind">${esc(i.kind.replace("_"," "))}</span><span>${esc(i.title)}</span><span class="how">${how(i.strategy)}${i.seconds?` · ${i.seconds}s`:""}</span></summary>
    <div class="body"><dl><dt>What broke</dt><dd>${(i.evidence||[]).slice(0,6).map(esc).join("<br>")}</dd><dt>Where</dt><dd class="pages">${pages||"—"}${more}</dd></dl>${attempts||`<dl><dt>Result</dt><dd>${esc(i.reason||"")}</dd></dl>`}</div></details>`;
}
async function refresh(){
  const s = await (await fetch("/api/state")).json();
  const up = s.site.healthy;
  document.getElementById("site").innerHTML = `<span class="dot" style="background:${up?"#4f9a6a":"#a4472e"}"></span>Site ${up?"up":"down"} · Claude ${s.claude?"on":"off (no API key)"}`;
  const t = s.totals;
  document.getElementById("stats").innerHTML = [["Checks run",t.checks],["Problems found",t.found],["Fixed",t.fixed],["From memory",t.memory],["Fixed by Claude",t.claude],["Avg time to heal",t.avg_seconds+"s"]].map(([k,v])=>`<div class="stat"><b>${v}</b><span>${k}</span></div>`).join("");
  const sc = document.getElementById("scen");
  if(!sc.dataset.done){ sc.innerHTML = `<button class="primary" onclick="post('/api/break',{scenarios:['all']})">Break everything <small>7 failures at once</small></button>` + Object.entries(s.scenarios).map(([k,v])=>`<button title="${esc(v)}" onclick="post('/api/break',{scenarios:['${k}']})">${k.replace("_"," ")} <small>${esc(s.labels[k]||"")}</small></button>`).join(""); sc.dataset.done=1; }
  document.querySelectorAll("button").forEach(b=>b.disabled=!!s.running);
  const sch = s.schedule, se = document.getElementById("sched");
  se.innerHTML = !sch.every ? "Scheduled checks are off (start with --every 30)." :
     s.running && s.running.startsWith("scheduled") ? `Scheduled check running now (every ${sch.every}s).` :
     `Scheduled check every ${sch.every}s · next in <b>${sch.next_in ?? "–"}s</b>. No clicks needed.`;
  document.getElementById("running").textContent = s.running ? "· " + s.running + "…" : "";
  const out = document.getElementById("out"); if(s.output){ out.textContent = s.output; out.scrollTop = out.scrollHeight; }
  document.querySelectorAll("details.inc").forEach(d=>{ d.open ? open.add(d.dataset.key) : open.delete(d.dataset.key); });
  const L = s.learned;
  document.getElementById("learned").innerHTML = L.fixes.length ?
     `<p class="muted" style="margin:0 0 6px">${L.fixes.length} remembered fix(es). Next time the same problem appears it is replayed from memory, with no rule search and no Claude call.</p>` +
     L.fixes.map(f=>`<div class="fx"><b>${esc(f.kind.replace("_"," "))}</b> · learned via ${esc(f.how)} · worked ${f.used}x${f.failed?`, failed ${f.failed}x`:""}<span class="rc">${esc(f.root_cause)}</span></div>`).join("") +
     `<div class="fx"><b>Rule track record</b> (rules that work get tried first)<span class="rc">${Object.entries(L.strategies).map(([k,v])=>esc(k.replace("_"," "))+": "+Object.entries(v).map(([n,r])=>esc(n)+" "+r).join(", ")).join("<br>")}</span></div>` +
     (L.lessons?`<div class="fx"><b>${L.lessons} lesson(s)</b> from failed attempts, passed to Claude next time</div>`:"")
     : '<p class="muted">Nothing learned yet. Fixes that work get saved here.</p>';
  // every check is listed; runs of quiet checks (healthy, or only the same unfixable problem again) are folded into one line
  const LC = s.history.find(c=>c.summary), le = document.getElementById("latest");
  if(s.running && s.running.startsWith("scheduled")){ le.className="latest busy"; le.innerHTML = `<h4>Checking the site now…</h4><span class="muted">Crawling every page, links, images, APIs and the server log.</span>`; }
  else if(!LC){ le.className="latest"; le.innerHTML = `<h4>Waiting for the first check…</h4>`; }
  else if(!LC.incidents.length){ le.className="latest ok"; le.innerHTML = `<h4>✓ No bugs found in the latest check</h4><span class="muted">${esc(LC.time)} · ${LC.summary.pages||LC.pages} pages checked · site healthy</span>`; }
  else { const sm = LC.summary, fixedAll = sm.final==="healthy";
     le.className = "latest " + (fixedAll ? "ok" : "bad");
     le.innerHTML = `<h4>Latest check found ${LC.incidents.length} problem${LC.incidents.length>1?"s":""}${fixedAll?", all fixed":`, ${sm.fixed} fixed`}</h4><span class="muted">${esc(LC.time)} · site ${esc(sm.final)}</span><ul>` +
       LC.incidents.map(i=>`<li><span class="badge ${i.status}">${i.status}</span><span>${esc(i.title)}</span><span class="muted" style="margin-left:auto;white-space:nowrap">${how(i.strategy)}</span></li>`).join("") + `</ul>`; }
  const quiet = c => c.summary && (c.repeat || !c.incidents.length);
  const rows = []; let run = [];
  const flush = () => { if(!run.length) return; const a = run[run.length-1], b = run[0];
     const what = run.every(c=>!c.incidents.length) ? "site healthy" : "same problem still waiting (needs Claude)";
     rows.push(`<div class="quiet">✓ ${run.length} ${esc(b.summary.trigger||"")} check${run.length>1?"s":""} · ${what} · ${esc(a.time)}${run.length>1?" to "+esc(b.time):""}</div>`); run = []; };
  for(const c of s.history){
     if(quiet(c)){ run.push(c); continue; }
     flush();
     const sm = c.summary; const head = sm ? `${sm.found} found · ${sm.fixed} fixed (${sm.from_memory} memory, ${sm.by_rules} rules, ${sm.by_llm} Claude) · ${sm.failed} failed · site ${esc(sm.final)} · ${sm.seconds}s` : "in progress…";
     rows.push(`<section class="cycle"><div class="cycle-head"><h2><span class="trig">${esc((sm&&sm.trigger)||"")}</span>Check ${esc(c.time||c.id)}</h2><span class="muted">${head}</span></div>${c.incidents.map((i,n)=>incident(i,c.id+"-"+n)).join("")}</section>`);
  }
  flush();
  document.getElementById("history").innerHTML = rows.length ? rows.join("") : '<p class="empty">No checks yet. The first scheduled check runs in a few seconds.</p>';
}
refresh(); setInterval(refresh, 2000);
</script></body></html>"""


@app.route("/")
def index():
    return PAGE.replace("__SITE__", sitectl.base_url())


def serve(port=5056, every=30):
    print(f"WebHeal dashboard on http://127.0.0.1:{port}  (Ctrl+C to stop)")
    if every > 0:
        SCHEDULE["every"] = every
        threading.Thread(target=_scheduler, daemon=True).start()
        print(f"Scheduled checks every {every} s")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
