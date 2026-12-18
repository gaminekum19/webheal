"""ACT: apply a plan as a reversible changeset."""
import difflib
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import yaml

from . import settings

sys.path.insert(0, str(settings.ROOT))
import sitectl  # noqa: E402


class PlanError(Exception):
    """The plan can't be applied as written (e.g. the text to replace isn't there)."""


def _safe(rel):
    rel = str(rel).lstrip("/")
    path = (settings.SITE / rel).resolve()
    if settings.SITE.resolve() not in path.parents:
        raise PlanError(f"{rel} is outside the site folder")
    if not rel.startswith(settings.EDITABLE):
        raise PlanError(f"{rel} is not a file the agent may edit")
    return path


def _allowed_commands():
    rb = yaml.safe_load((settings.SITE / "ops.yaml").read_text())
    return {d["rebuild"] for d in rb.get("derived", [])}


def needs_restart(rel):
    return rel in ("config.yaml",) or rel.endswith(".py")


class Changeset:
    def __init__(self, incident_id):
        self.dir = settings.STATE / "backups" / incident_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.saved = {}       # rel -> backup path or None (file did not exist)
        self.diffs = []
        self.notes = []
        self.restart = False

    def _backup(self, rel):
        if rel in self.saved:
            return
        src = settings.SITE / rel
        if src.exists():
            dst = self.dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            self.saved[rel] = dst
        else:
            self.saved[rel] = None

    def _write_text(self, rel, new):
        path = _safe(rel)
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        if old == new:
            return False
        self._backup(rel)
        path.write_text(new, encoding="utf-8")
        diff = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{rel}", f"b/{rel}", n=1))
        self.diffs.append(diff)
        if needs_restart(rel):
            self.restart = True
        return True

    def apply(self, ops):
        for op in ops:
            kind = op["op"]
            if kind == "replace":
                path = _safe(op["file"])
                text = path.read_text(encoding="utf-8")
                n = text.count(op["old"])
                if n == 0:
                    raise PlanError(f"text to replace not found in {op['file']}")
                if op.get("count", 1) == 1 and n > 1:
                    raise PlanError(f"text to replace appears {n} times in {op['file']}")
                self._write_text(op["file"], text.replace(op["old"], op["new"], -1 if op.get("count") == -1 else 1))
            elif kind == "sub":
                path = _safe(op["file"])
                text = path.read_text(encoding="utf-8")
                new, n = re.subn(op["pattern"], op["repl"], text)
                if n:
                    self._write_text(op["file"], new)
            elif kind in ("json_set", "json_del"):
                path = _safe(op["file"])
                data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                node = data
                for key in op["path"][:-1]:
                    node = node[int(key)] if isinstance(node, list) else node.setdefault(key, {})
                last = op["path"][-1]
                if isinstance(node, list):
                    last = int(last)
                if kind == "json_set":
                    node[last] = op["value"]
                elif isinstance(node, dict):
                    node.pop(last, None)
                self._write_text(op["file"], json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            elif kind == "rename":
                src, dst = _safe(op["src"]), _safe(op["dst"])
                if not src.exists():
                    raise PlanError(f"{op['src']} does not exist")
                self._backup(op["src"])
                self._backup(op["dst"])
                dst.parent.mkdir(parents=True, exist_ok=True)
                src.rename(dst)
                self.diffs.append(f"renamed {op['src']} -> {op['dst']}\n")
            elif kind == "image":
                path = _safe(op["file"])
                self._backup(op["file"])
                sys.path.insert(0, str(settings.ROOT / "tools"))
                from generate_images import make_image
                make_image(path, tuple(op["size"]), op.get("kind", "tooth"))
                self.diffs.append(f"created {op['file']} ({op['size'][0]}x{op['size'][1]}, generated '{op.get('kind', 'tooth')}' image)\n")
            elif kind == "run":
                if op["cmd"] not in _allowed_commands():
                    raise PlanError(f"command not in runbook: {op['cmd']}")
                for rel in self._outputs_of(op["cmd"]):
                    self._backup(rel)
                cmd = op["cmd"].split()
                if cmd[0] == "python":
                    cmd[0] = sys.executable
                r = subprocess.run(cmd, cwd=settings.SITE, capture_output=True, text=True, timeout=120)
                if r.returncode != 0:
                    raise PlanError(f"`{op['cmd']}` failed: {(r.stderr or r.stdout).strip()[-300:]}")
                self.diffs.append(f"ran `{op['cmd']}`: {r.stdout.strip()}\n")
            elif kind == "restore_file":
                from . import known_good
                path, good = _safe(op["file"]), known_good.path(op["file"])
                if not good.exists():
                    raise PlanError(f"no healthy copy of {op['file']}")
                try:
                    self._write_text(op["file"], good.read_text(encoding="utf-8"))
                except UnicodeDecodeError:  # images and fonts: copy the bytes
                    self._backup(op["file"])
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(good, path)
                    self.diffs.append(f"restored {op['file']} from the last healthy copy\n")
            elif kind == "restart":
                self.restart = True
            else:
                raise PlanError(f"unknown operation {kind}")
        if self.restart:
            ok = sitectl.restart()
            self.notes.append("site restarted" if ok else "site FAILED to start after the change")

    def _outputs_of(self, cmd):
        rb = yaml.safe_load((settings.SITE / "ops.yaml").read_text())
        return [d["file"] for d in rb.get("derived", []) if d["rebuild"] == cmd]

    def rollback(self):
        for rel, backup in self.saved.items():
            target = settings.SITE / rel
            if backup is None:
                if target.exists():
                    target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup, target)
        if self.restart or any(needs_restart(r) for r in self.saved):
            sitectl.restart()
        time.sleep(0.2)

    def diff_text(self):
        return "".join(self.diffs)

    def files(self):
        return sorted(self.saved)
