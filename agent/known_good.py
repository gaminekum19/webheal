"""A copy of every editable site file as it was at the last healthy check."""
import filecmp
import shutil
from pathlib import Path

from . import settings

DIR = settings.STATE / "known_good"
SKIP_PARTS = {"logs", "run", "__pycache__"}


def _site_files():
    for entry in settings.EDITABLE:
        p = settings.SITE / entry
        if p.is_file():
            yield entry
        elif p.is_dir():
            for f in p.rglob("*"):
                if f.is_file() and not SKIP_PARTS & set(f.parts) and not f.name.endswith((".tmp", ".db")):
                    yield str(f.relative_to(settings.SITE))


def sync():
    """Called after a check that found nothing wrong."""
    current = set(_site_files())
    for rel in current:
        src, dst = settings.SITE / rel, DIR / rel
        if not dst.exists() or not filecmp.cmp(src, dst, shallow=False):
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    if DIR.exists():
        for f in DIR.rglob("*"):
            if f.is_file() and str(f.relative_to(DIR)) not in current:
                f.unlink()


def exists():
    return DIR.exists() and any(DIR.iterdir())


def changed():
    """Files that differ from the last healthy copy: (modified, deleted)."""
    if not exists():
        return [], []
    current = set(_site_files())
    modified = [r for r in sorted(current) if (DIR / r).exists() and not filecmp.cmp(settings.SITE / r, DIR / r, shallow=False)]
    deleted = sorted(str(f.relative_to(DIR)) for f in DIR.rglob("*") if f.is_file() and str(f.relative_to(DIR)) not in current)
    return modified, deleted


def path(rel):
    return DIR / rel
