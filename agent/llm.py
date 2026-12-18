"""Thin wrapper around the Anthropic SDK."""
import json
import time

from . import settings

_client = None
USAGE = {"calls": 0, "input_tokens": 0, "output_tokens": 0}


def available():
    return settings.USE_LLM


def _get_client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic()
    return _client


def _json_call(model, system, prompt, schema, max_tokens=4000, effort="medium"):
    """One request whose answer is JSON matching `schema`. Returns (data, meta) or (None, meta)."""
    if not available():
        return None, {"skipped": "no ANTHROPIC_API_KEY"}
    import anthropic
    started = time.time()
    try:
        resp = _get_client().messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        )
    except anthropic.APIStatusError as exc:
        return None, {"model": model, "error": f"API {exc.status_code}: {exc.message}"}
    except anthropic.APIConnectionError as exc:
        return None, {"model": model, "error": f"connection: {exc}"}
    USAGE["calls"] += 1
    USAGE["input_tokens"] += resp.usage.input_tokens
    USAGE["output_tokens"] += resp.usage.output_tokens
    meta = {"model": model, "seconds": round(time.time() - started, 1),
            "input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens}
    if resp.stop_reason == "refusal":
        meta["error"] = "refused"
        return None, meta
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return json.loads(text), meta
    except json.JSONDecodeError:
        meta["error"] = "invalid JSON from model"
        return None, meta



FIX_SCHEMA = {
    "type": "object",
    "properties": {
        "root_cause": {"type": "string", "description": "One or two sentences: what is wrong and where."},
        "confidence": {"type": "number"},
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string", "description": "Path relative to the site folder"},
                    "old": {"type": "string", "description": "Exact text currently in the file (must match once)"},
                    "new": {"type": "string", "description": "Replacement text"},
                },
                "required": ["file", "old", "new"],
                "additionalProperties": False,
            },
        },
        "commands": {"type": "array", "items": {"type": "string"},
                     "description": "Runbook commands to run after the edits (only ones listed in ops.yaml)"},
        "restart": {"type": "boolean", "description": "True if the site process must restart for the fix to apply"},
    },
    "required": ["root_cause", "confidence", "edits", "commands", "restart"],
    "additionalProperties": False,
}

FIX_SYSTEM = """You are the on-call engineer for a small Flask website (a dental clinic in Pune).
An automated monitor found a problem. You get the symptoms, server log excerpts and the
relevant source files. Find the root cause and propose the SMALLEST edit that fixes it.

Rules:
- Fix the cause, not the symptom. Do not wrap code in try/except to hide errors.
- Prefer restoring the intended behaviour that the rest of the code expects.
- `old` must be copied exactly from the file shown (including indentation) and be unique in it.
- Only edit files you were shown. Never delete content you don't understand.
- If you are not confident, say so with a low confidence and no edits."""


def propose_fix(incident, files, lessons, previous_attempts):
    parts = [f"## Incident\nkind: {incident['kind']}\nsummary: {incident['title']}\n"]
    parts.append("## Evidence\n" + "\n".join(f"- {e}" for e in incident["evidence"][:25]))
    if incident.get("data", {}).get("traceback"):
        parts.append("## Server log (stack trace)\n```\n" + incident["data"]["traceback"][-4000:] + "\n```")
    if incident.get("data", {}).get("log_tail"):
        parts.append("## Server log tail\n```\n" + incident["data"]["log_tail"][-3000:] + "\n```")
    for name, content in files.items():
        parts.append(f"## File: {name}\n```\n{content}\n```")
    if lessons:
        parts.append("## Lessons from earlier incidents on this site\n" + "\n".join(f"- {l}" for l in lessons))
    for i, att in enumerate(previous_attempts, 1):
        parts.append(f"## Previous attempt {i} FAILED verification\nroot cause guessed: {att.get('root_cause')}\n"
                     f"diff:\n{att.get('diff', '')[:2000]}\nstill seen after the fix: {att.get('still_failing')}")
    data, meta = _json_call(settings.MODEL_REASONING, FIX_SYSTEM, "\n\n".join(parts), FIX_SCHEMA,
                            max_tokens=8000, effort="medium")
    return data, meta



SEO_SCHEMA = {
    "type": "object",
    "properties": {
        "pages": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                },
                "required": ["path", "title", "description"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["pages"],
    "additionalProperties": False,
}


def write_seo(pages):
    """pages: [{path, h1, text}] -> {path: {title, description}}"""
    prompt = ("Write an SEO <title> (45-60 characters, ends with '| BrightSmile') and a meta description "
              "(130-155 characters, plain, specific, no hype, mention Pune where natural) for each page. "
              "Every title and description must be unique.\n\n" +
              json.dumps(pages, ensure_ascii=False, indent=1))
    data, meta = _json_call(settings.MODEL_FAST, "You write concise, factual web copy for a dental clinic.",
                            prompt, SEO_SCHEMA, max_tokens=4000, effort="low")
    if not data:
        return None, meta
    return {p["path"]: {"title": p["title"], "description": p["description"]} for p in data["pages"]}, meta


ALT_SCHEMA = {"type": "object", "properties": {"alt": {"type": "string"}}, "required": ["alt"], "additionalProperties": False}


def write_alt(context):
    prompt = ("Write alt text (under 120 characters) for an image on a dental clinic website. Describe what a "
              "visitor would see, not the file. No 'image of'. Context:\n" + json.dumps(context, ensure_ascii=False))
    data, meta = _json_call(settings.MODEL_FAST, "You write accessible alt text.", prompt, ALT_SCHEMA,
                            max_tokens=400, effort="low")
    return (data or {}).get("alt"), meta


PICK_SCHEMA = {"type": "object", "properties": {"path": {"type": "string"}, "reason": {"type": "string"}},
               "required": ["path", "reason"], "additionalProperties": False}


def pick_link_target(dead_path, anchors, candidates):
    prompt = (f"Links to {dead_path} now return 404. Link texts used: {anchors}. Which of these live pages is the "
              f"same content under a new URL? Answer with its path, or an empty string if none fits.\n" +
              json.dumps(candidates, ensure_ascii=False, indent=1))
    data, meta = _json_call(settings.MODEL_FAST, "You maintain a website's internal links.", prompt, PICK_SCHEMA,
                            max_tokens=400, effort="low")
    return (data or {}).get("path") or None, meta
