"""The healing loop: observe -> diagnose -> plan -> act -> verify -> log -> learn."""
import time

from . import llm, logbook, settings
from .actions import Changeset, PlanError
from .diagnose import diagnose
from . import known_good
from .memory import Memory, save_baseline
from .observe import check_reachable, merge, observe
from .strategies import FUNCS, STRATEGIES

C = {"dim": "\033[2m", "red": "\033[31m", "green": "\033[32m", "yellow": "\033[33m", "bold": "\033[1m", "end": "\033[0m"}


def say(msg, colour=None, indent=0):
    pre = C.get(colour, "") if colour else ""
    print(" " * indent + pre + msg + (C["end"] if colour else ""), flush=True)


def _still_broken(inc, before_obs, cycle_known):
    """Re-check only the pages this incident touched. Returns (fixed?, explanation, merged observation)."""
    if inc["kind"] == "site_down":
        ok, why = check_reachable(before_obs.get("base") or "")
        if not ok:
            return False, why, before_obs
        fresh = observe(only=["/"], quiet=True)
        status = fresh["pages"].get("/", {}).get("status")
        extra = "" if status == 200 else f" (home page returns {status}: a separate problem, checked next)"
        return True, f"site process is up and the health check passes{extra}", fresh

    # recheck every page with this symptom, not just the original list
    pages = set(inc["affected"])
    for other in diagnose(before_obs):
        if other["signature"] == inc["signature"]:
            pages |= set(other["affected"])
    pages = sorted(p for p in pages if not p.startswith("/api/")) or ["/"]
    fresh = observe(only=pages, quiet=True)
    if not fresh["reachable"]:
        return False, "the site went down after the change", fresh
    merged = merge(before_obs, fresh)
    after = diagnose(merged)
    if inc["kind"] in ("seo_metadata", "js_error"):  # signatures depend on the set of pages
        same = [i for i in after if i["kind"] == inc["kind"] and set(i["affected"]) & set(inc["affected"])]
    else:
        same = [i for i in after if i["signature"] == inc["signature"]]
    # only count crashes on pages that were fine before as a regression
    was_broken = {p for p, r in before_obs["pages"].items() if r["status"] >= 500}
    new_crashes = [i for i in after if i["kind"] in ("server_error", "site_down") and i["signature"] != inc["signature"]
                   and set(i["affected"]) - was_broken - set(inc["affected"])]
    if same:
        return False, "still seen: " + "; ".join(i["title"] for i in same), merged
    if new_crashes:
        return False, "the change caused a new failure: " + "; ".join(i["title"] for i in new_crashes), merged
    ok_pages = sum(1 for p in pages if merged["pages"].get(p, {}).get("status") == 200)
    return True, f"rechecked {len(pages)} page(s): {ok_pages} return 200 and the problem is gone", merged


def heal(inc, ctx, memory, cycle_id, n):
    started = time.time()
    names = memory.rank(inc["kind"], STRATEGIES.get(inc["kind"], []))
    remembered = memory.recall(inc["signature"])
    queue = (["memory"] if remembered else []) + names
    if "llm:code_fix" in names:
        queue.append("llm:code_fix")  # one retry with feedback from the failed attempt
    attempts, ctx["previous_attempts"] = [], []
    for name in queue:
        if len([a for a in attempts if a.get("applied")]) >= settings.MAX_ATTEMPTS:
            break
        if name.startswith("llm") and not llm.available():
            continue
        if name == "memory":
            plan = {"root_cause": remembered["root_cause"], "ops": remembered["ops"],
                    "notes": [f"same failure seen before; replaying the fix learned via {remembered['learned_from']} "
                              f"({remembered['successes']} earlier success(es)), no LLM call"]}
        else:
            try:
                plan = FUNCS[name](inc, ctx)
            except Exception as exc:  # a strategy bug must not stop the agent
                plan = None
                say(f"strategy {name} errored: {exc}", "yellow", 6)
        if not plan:
            continue
        say(f"→ {name}: {plan['root_cause'][:150]}", None, 4)
        cs = Changeset(f"{cycle_id}-{n}-{len(attempts) + 1}")
        att = {"strategy": name, "root_cause": plan["root_cause"], "notes": plan.get("notes", []), "applied": True}
        try:
            cs.apply(plan["ops"])
        except Exception as exc:  # PlanError, or anything the OS throws while applying
            cs.rollback()
            att.update(ok=False, error=str(exc), rolled_back=True, diff=cs.diff_text())
            say(f"✗ could not apply: {exc}", "red", 6)
            memory.record(inc["kind"], name, False)
            if name == "memory":
                memory.forget_fix(inc["signature"])
            attempts.append(att)
            ctx["previous_attempts"].append({"root_cause": plan["root_cause"], "diff": "", "still_failing": str(exc)})
            continue
        att["diff"] = cs.diff_text()
        att["files"] = cs.files()
        att["notes"] = att["notes"] + cs.notes
        ok, why, merged = _still_broken(inc, ctx["obs"], ctx["known"])
        att.update(ok=ok, verify=why)
        memory.record(inc["kind"], name, ok)
        attempts.append(att)
        if ok:
            ctx["obs"] = merged
            memory.remember_fix(inc, plan, name)
            memory.add_lesson(inc["kind"], f"{plan['root_cause']} Fixed by {name}.")
            memory.save()
            say(f"✓ verified: {why}", "green", 6)
            return {"status": "fixed", "strategy": name, "root_cause": plan["root_cause"], "attempts": attempts,
                    "seconds": round(time.time() - started, 1)}
        say(f"✗ recheck failed ({why}); rolling back", "red", 6)
        cs.rollback()
        att["rolled_back"] = True
        if name == "memory":
            memory.forget_fix(inc["signature"])
        ctx["previous_attempts"].append({"root_cause": plan["root_cause"], "diff": att["diff"], "still_failing": why})
    memory.save()
    if not attempts:
        reason = "No strategy applies" + ("" if llm.available() else " (Claude is off: set ANTHROPIC_API_KEY to let it try)")
        say(f"⏭ {reason}", "yellow", 4)
        return {"status": "skipped", "reason": reason, "attempts": [], "seconds": round(time.time() - started, 1)}
    return {"status": "failed", "attempts": attempts, "seconds": round(time.time() - started, 1)}


def run_cycle(max_passes=6, trigger="manual"):
    """One scheduled check."""
    memory = Memory()
    cycle_id = time.strftime("%Y%m%d-%H%M%S")
    started = time.time()
    summary = {"found": 0, "fixed": 0, "failed": 0, "skipped": 0, "from_memory": 0, "by_rules": 0, "by_llm": 0, "trigger": trigger}
    handled = {}  # signature -> times attempted this cycle (fixed ones never come back)
    say(f"\n{C['bold']}WebHeal {trigger} check {cycle_id}{C['end']}" + (f"  (Claude: {settings.MODEL_REASONING} / {settings.MODEL_FAST})"
                                                            if llm.available() else "  (Claude off: rules + memory only)"))
    final = "not run"
    outcomes = {}
    for pass_no in range(1, max_passes + 1):
        say("observing…", "dim", 2)
        obs = observe()
        summary["pages"] = len(obs["pages"])
        found = diagnose(obs)
        incidents = [i for i in found if handled.get(i["signature"], 0) < 2]
        say(f"{'crawled ' + str(len(obs['pages'])) + ' pages in ' + str(obs.get('seconds')) + ' s' if obs['reachable'] else 'site unreachable'}"
            f" · {len(found)} problem(s)" + (f", {len(found) - len(incidents)} already attempted" if len(found) > len(incidents) else ""), "dim", 2)
        if not found:
            save_baseline(obs)
            known_good.sync()
            final = "healthy"
            break
        if not incidents:
            final = f"{len(found)} problem(s) remain"
            break
        # fix crashes first, a 500 page hides everything else
        deferred = []
        if any(i["kind"] in ("site_down", "server_error") and i["signature"] not in handled for i in incidents):
            deferred = [i for i in incidents if i["kind"] not in ("site_down", "server_error", "api_malformed")]
            incidents = [i for i in incidents if i not in deferred]
            if deferred:
                say(f"fixing crashes first; {len(deferred)} other problem(s) will be re-checked after", "dim", 2)
        logbook.cycle_start(f"{cycle_id}.{pass_no}", obs, incidents)
        ctx = {"obs": obs, "known": {i["signature"] for i in incidents}, "lessons": lambda k: memory.lessons(k)}
        progress = False
        for n, inc in enumerate(incidents, 1):
            if inc["signature"] not in handled:
                summary["found"] += 1
            handled[inc["signature"]] = handled.get(inc["signature"], 0) + 1
            say(f"[{inc['kind']}] {inc['title']}", "bold", 2)
            for e in inc["evidence"][:3]:
                say(e[:160], "dim", 6)
            outcome = heal(inc, ctx, memory, cycle_id, f"{pass_no}.{n}")
            logbook.incident(cycle_id, inc, outcome)
            outcomes[inc["signature"]] = outcome["status"]
            if outcome["status"] == "fixed":
                progress = True
                s = outcome["strategy"]
                summary["from_memory" if s == "memory" else "by_llm" if s.startswith("llm") else "by_rules"] += 1
            if inc["kind"] == "site_down":
                break  # nothing else can be checked until the site is back
        if not progress and not deferred:
            final = f"{len(incidents)} problem(s) remain"
            break
    else:
        final = "stopped after max passes"
    for status in ("fixed", "failed", "skipped"):
        summary[status] = sum(1 for s in outcomes.values() if s == status)
    summary.update(final=final, seconds=round(time.time() - started, 1), llm_usage=dict(llm.USAGE))
    logbook.cycle_end(cycle_id, summary)
    colour = "green" if final == "healthy" else "yellow"
    say(f"done: {summary['found']} found, {summary['fixed']} fixed "
        f"({summary['from_memory']} memory / {summary['by_rules']} rules / {summary['by_llm']} Claude), "
        f"{summary['failed']} failed, {summary['skipped']} skipped · site {final} · {summary['seconds']} s", colour, 2)
    return summary
