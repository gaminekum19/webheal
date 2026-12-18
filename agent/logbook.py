"""LOG: a machine-readable log (logs/heal_log.jsonl) and a human one (logs/HEAL_LOG.md)."""
import json
import time

from . import settings

JSONL = settings.LOGS / "heal_log.jsonl"
MD = settings.LOGS / "HEAL_LOG.md"


def _append_md(text):
    new = not MD.exists()
    with open(MD, "a", encoding="utf-8") as f:
        if new:
            f.write("# WebHeal log\n\nEvery problem the agent found on the BrightSmile site, what it changed, and whether the fix held.\n")
        f.write(text)


def write_jsonl(entry):
    with open(JSONL, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def cycle_start(cycle_id, obs, incidents):
    write_jsonl({"type": "check", "cycle": cycle_id, "time": obs["time"], "reachable": obs["reachable"],
                 "pages": len(obs.get("pages", {})), "mode": obs.get("mode"), "seconds": obs.get("seconds"),
                 "incidents": [i["signature"] for i in incidents]})
    if incidents:
        _append_md(f"\n---\n\n## Check {cycle_id} · {obs['time']}\n\n"
                   f"Crawled {len(obs.get('pages', {}))} pages"
                   f"{' in ' + str(obs.get('seconds')) + ' s' if obs.get('seconds') else ''}"
                   f"{'' if obs['reachable'] else ' (site unreachable)'}. Found {len(incidents)} problem(s):\n\n" +
                   "".join(f"- **{i['kind']}**: {i['title']}\n" for i in incidents))


def incident(cycle_id, inc, outcome):
    """outcome: {status: fixed|failed|skipped, strategy, attempts:[...], root_cause, diff, verify, seconds}"""
    entry = {"type": "incident", "cycle": cycle_id, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
             "kind": inc["kind"], "signature": inc["signature"], "title": inc["title"],
             "evidence": inc["evidence"], "affected": inc["affected"], **outcome}
    write_jsonl(entry)
    badge = {"fixed": "✅ FIXED", "failed": "❌ NOT FIXED", "skipped": "⏭ SKIPPED"}[outcome["status"]]
    lines = [f"\n### {badge} · {inc['kind']} · {inc['title']}\n"]
    lines.append("\n**What broke**\n\n" + "".join(f"- {e}\n" for e in inc["evidence"][:8]))
    for n, att in enumerate(outcome.get("attempts", []), 1):
        mark = "worked" if att["ok"] else "did not work"
        lines.append(f"\n**Attempt {n}: `{att['strategy']}`, {mark}**\n\n")
        if att.get("root_cause"):
            lines.append(f"Root cause: {att['root_cause']}\n\n")
        for note in att.get("notes", []):
            lines.append(f"- {note}\n")
        if att.get("diff"):
            diff = att["diff"] if len(att["diff"]) < 6000 else att["diff"][:6000] + "\n… (diff truncated)\n"
            lines.append(f"\n```diff\n{diff.rstrip()}\n```\n")
        if att.get("verify"):
            lines.append(f"\nRecheck: {att['verify']}\n")
        if att.get("error"):
            lines.append(f"\nError: {att['error']}\n")
        if not att["ok"] and att.get("rolled_back"):
            lines.append("Rolled back.\n")
    if outcome["status"] == "failed":
        lines.append("\n**Needs a human.** The site was left as it was before the agent touched it.\n")
    if outcome["status"] == "skipped":
        lines.append(f"\n{outcome.get('reason', '')}\n")
    _append_md("".join(lines))


def cycle_end(cycle_id, summary):
    write_jsonl({"type": "summary", "cycle": cycle_id, "time": time.strftime("%Y-%m-%d %H:%M:%S"), **summary})
    if summary["found"]:
        _append_md(f"\n**Check {cycle_id} result:** {summary['fixed']} fixed "
                   f"({summary['from_memory']} from memory, {summary['by_rules']} by rules, {summary['by_llm']} by Claude), "
                   f"{summary['failed']} not fixed. Final recheck: {summary['final']}. Took {summary['seconds']} s.\n")
