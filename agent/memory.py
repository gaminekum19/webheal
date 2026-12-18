"""LEARN: what the agent remembers between runs (agent_state/memory.json)."""
import json
import time

from . import settings

PATH = settings.STATE / "memory.json"
BASELINE = settings.STATE / "baseline.json"


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Memory:
    def __init__(self):
        if PATH.exists():
            self.data = json.loads(PATH.read_text())
        else:
            self.data = {"fixes": {}, "strategies": {}, "lessons": []}

    def save(self):
        tmp = PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False))
        tmp.replace(PATH)

    def recall(self, signature):
        fix = self.data["fixes"].get(signature)
        if fix and fix["failures"] < 2:
            return fix
        return None

    def remember_fix(self, incident, plan, via):
        sig = incident["signature"]
        if via == "rule:revert_recent":
            return
        entry = self.data["fixes"].get(sig)
        if entry is None:
            entry = self.data["fixes"][sig] = {
                "kind": incident["kind"], "root_cause": plan["root_cause"], "ops": plan["ops"],
                "learned_from": via, "learned_at": _now(), "successes": 0, "failures": 0,
            }
        entry["successes"] += 1
        entry["last_used"] = _now()
        if not via.startswith("memory"):
            entry["ops"], entry["root_cause"], entry["learned_from"] = plan["ops"], plan["root_cause"], via

    def forget_fix(self, signature):
        entry = self.data["fixes"].get(signature)
        if entry:
            entry["failures"] += 1

    def record(self, kind, strategy, ok):
        s = self.data["strategies"].setdefault(kind, {}).setdefault(strategy, {"ok": 0, "fail": 0})
        s["ok" if ok else "fail"] += 1

    def rank(self, kind, names):
        """Order strategies by past success rate (Laplace-smoothed), keeping the default order for ties."""
        stats = self.data["strategies"].get(kind, {})

        def score(item):
            i, name = item
            s = stats.get(name, {"ok": 0, "fail": 0})
            rate = (s["ok"] + 1) / (s["ok"] + s["fail"] + 2)
            # rules, then claude, then the revert fallback
            return (2 if name == "rule:revert_recent" else 1 if name.startswith("llm") else 0, -rate, i)

        return [n for _, n in sorted(enumerate(names), key=score)]

    def add_lesson(self, kind, text):
        lessons = self.data["lessons"]
        if not any(l["text"] == text for l in lessons):
            lessons.append({"kind": kind, "text": text, "at": _now()})
            del lessons[:-40]

    def lessons(self, kind=None, n=8):
        rows = [l for l in self.data["lessons"] if kind is None or l["kind"] == kind]
        return [l["text"] for l in rows[-n:]]

    def summary(self):
        return self.data


def load_baseline():
    return json.loads(BASELINE.read_text()) if BASELINE.exists() else {}


def save_baseline(obs):
    """Remember healthy pages (title, h1, text) so moved pages can be recognised later."""
    base = load_baseline()
    for path, rec in obs["pages"].items():
        if rec["status"] == 200 and rec["final_path"] == path:
            base[path] = {"title": rec["title"], "h1": rec["h1"], "text": rec["text"][:1500], "seen": _now(),
                          "alts": {i["src"]: i["alt"] for i in rec["images"] if (i["alt"] or "").strip()}}
    BASELINE.write_text(json.dumps(base, indent=1, ensure_ascii=False))
