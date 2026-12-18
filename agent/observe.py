"""OBSERVE: look at the site the way a visitor and an engineer would."""
import json
import re
import time
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
import yaml

from . import settings

SKIP_PREFIXES = ("/static/", "/api/")



class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.description, self.og_title = None, None, None
        self.h1, self.first_p = "", ""
        self.links, self.images, self.endpoints = [], [], []
        self.text = []
        self._in = {"title": False, "h1": False, "p": False, "a": False}
        self._main_depth = 0
        self._cur_link = None
        self._p_buf = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "main":
            self._main_depth += 1
        if tag in self._in:
            self._in[tag] = True
        if tag == "meta":
            if a.get("name") == "description":
                self.description = a.get("content", "")
            if a.get("property") == "og:title":
                self.og_title = a.get("content", "")
        elif tag == "a" and a.get("href"):
            self._cur_link = {"href": a["href"], "text": ""}
        elif tag == "img":
            self.images.append({"src": a.get("src", ""), "alt": a.get("alt"), "in_main": self._main_depth > 0})
        if a.get("data-endpoint"):
            self.endpoints.append(a["data-endpoint"])

    def handle_endtag(self, tag):
        if tag == "main":
            self._main_depth = max(0, self._main_depth - 1)
        if tag in self._in:
            self._in[tag] = False
        if tag == "a" and self._cur_link:
            self._cur_link["text"] = " ".join(self._cur_link["text"].split())
            self.links.append(self._cur_link)
            self._cur_link = None
        if tag == "p" and self._main_depth and not self.first_p:
            text = " ".join("".join(self._p_buf).split())
            if len(text) > 40:
                self.first_p = text
            self._p_buf = []

    def handle_data(self, data):
        if self._in["title"]:
            self.title = (self.title or "") + data
        if self._in["h1"]:
            self.h1 += data
        if self._cur_link is not None:
            self._cur_link["text"] += data
        if self._main_depth:
            self.text.append(data)
            if self._in["p"]:
                self._p_buf.append(data)


def parse_html(html):
    p = PageParser()
    p.feed(html)
    return {
        "title": (p.title or "").strip(),
        "description": (p.description or "").strip() if p.description is not None else None,
        "h1": " ".join(p.h1.split()),
        "first_p": p.first_p,
        "links": p.links,
        "images": p.images,
        "endpoints": p.endpoints,
        "text": " ".join(" ".join(p.text).split())[:3000],
    }



def base_url():
    try:
        cfg = yaml.safe_load((settings.SITE / "config.yaml").read_text())
        return cfg["site"]["base_url"].rstrip("/")
    except Exception:
        return "http://127.0.0.1:5055"


def runbook():
    return yaml.safe_load((settings.SITE / "ops.yaml").read_text())


def _internal_path(href, base, current):
    if href.startswith(("mailto:", "tel:", "javascript:", "#")):
        return None
    absolute = urljoin(base + current, href)
    u = urlparse(absolute)
    if f"{u.scheme}://{u.netloc}" != base:
        return None
    return u.path or "/"


class LogReader:
    """Reads new lines of the site's server log since the last call."""

    def __init__(self):
        self.path = settings.SITE / runbook()["service"]["log"]
        self.cursor_file = settings.STATE / "log_cursor.json"

    def position(self):
        """(inode, offset) of the end of the log right now."""
        if not self.path.exists():
            return (None, 0)
        st = self.path.stat()
        return (st.st_ino, st.st_size)

    @staticmethod
    def _read(path, offset):
        with open(path, "r", errors="replace") as f:
            f.seek(offset)
            return f.read()

    def read_since(self, pos):
        """Everything written since `pos`, even if the log was rotated in between."""
        inode, offset = pos if isinstance(pos, tuple) else (None, pos)
        if not self.path.exists():
            return ""
        st = self.path.stat()
        if inode is None or st.st_ino == inode:
            return self._read(self.path, offset if offset <= st.st_size else 0)
        text = ""
        rotated = self.path.with_name(self.path.name + ".1")
        if rotated.exists() and rotated.stat().st_ino == inode:
            text = self._read(rotated, offset)
        return text + self._read(self.path, 0)

    def tail(self, n_bytes=6000):
        if not self.path.exists():
            return ""
        st = self.path.stat()
        return self.read_since((st.st_ino, max(0, st.st_size - n_bytes)))


ERROR_RE = re.compile(r"ERROR request_failed method=(\S+) path=(\S+) exc=(\S+)\n(Traceback.*?)(?=\n\d{4}-\d\d-\d\d |\Z)", re.S)


def parse_server_errors(text):
    errors = []
    for method, path, exc, tb in ERROR_RE.findall(text):
        frames = re.findall(r'File "([^"]+)", line (\d+), in (\S+)\n\s+(.*)', tb)
        site_frames = [f for f in frames if str(settings.SITE) in f[0]]
        last_line = tb.strip().splitlines()[-1]
        errors.append({
            "method": method, "path": path, "exc": exc, "message": last_line,
            "traceback": tb.strip(),
            "site_frames": [{"file": str(Path(f).relative_to(settings.SITE)), "line": int(l), "func": fn, "code": c.strip()}
                            for f, l, fn, c in site_frames],
        })
    return errors



class Browser:
    """Playwright if it works, otherwise plain HTTP (no console errors then)."""

    def __init__(self):
        self.pw = self.browser = None
        self.mode = "http"
        try:
            from playwright.sync_api import sync_playwright
            self.pw = sync_playwright().start()
            kw = {"args": ["--no-sandbox"]}
            if settings.CHROME_PATH:
                kw["executable_path"] = settings.CHROME_PATH
            self.browser = self.pw.chromium.launch(**kw)
            self.context = self.browser.new_context()
            self.mode = "browser"
        except Exception as exc:  # missing browser binaries etc.
            self.error = str(exc).splitlines()[0]
            self.close()

    def visit(self, url):
        if self.mode != "browser":
            r = requests.get(url, timeout=10, allow_redirects=True)
            return {"status": r.status_code, "final_url": r.url, "html": r.text, "console": [], "failed": [], "widgets": []}
        page = self.context.new_page()
        console, failed = [], []
        page.on("console", lambda m: console.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: console.append(f"Uncaught: {e}"))
        page.on("response", lambda r: failed.append({"url": r.url, "status": r.status, "type": r.request.resource_type})
                if r.status >= 400 and r.request.resource_type != "document" else None)
        page.on("requestfailed", lambda r: failed.append({"url": r.url, "status": 0, "type": r.request.resource_type}))
        try:
            resp = page.goto(url, wait_until="load", timeout=15000)
            status = resp.status if resp else 0
            try:  # give JS widgets a moment to fetch their data
                page.wait_for_function("() => [...document.querySelectorAll('[data-endpoint]')]"
                                       ".every(e => e.dataset.state)", timeout=3000)
            except Exception:
                pass
            html = page.content()
            widgets = page.evaluate("""() => [...document.querySelectorAll('[data-endpoint]')].map(e => ({
                endpoint: e.dataset.endpoint, id: e.id, state: e.dataset.state || 'pending',
                children: (e.querySelector('[data-reviews-list]') || e).children.length }))""")
            final = page.url
        except Exception as exc:
            status, html, widgets, final = 0, "", [], url
            console.append(f"navigation failed: {exc}")
        finally:
            page.close()
        return {"status": status, "final_url": final, "html": html, "console": console, "failed": failed, "widgets": widgets}

    def close(self):
        try:
            if self.browser:
                self.browser.close()
            if self.pw:
                self.pw.stop()
        except Exception:
            pass
        self.browser = self.pw = None



def check_reachable(base):
    try:
        r = requests.get(base + runbook()["service"]["health"], timeout=3)
        return r.status_code == 200, f"health check returned HTTP {r.status_code}"
    except requests.RequestException as exc:
        return False, f"{type(exc).__name__}: connection to {base} failed"


def sitemap_paths(base):
    try:
        r = requests.get(base + "/sitemap.xml", timeout=5)
        root = ET.fromstring(r.content)
        return [urlparse(loc.text).path for loc in root.iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    except Exception:
        return []


def observe(only=None, quiet=False):
    """Crawl the site. `only` limits the crawl to these paths (used to verify a fix)."""
    base = base_url()
    log = LogReader()
    started = time.time()
    obs = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "base": base, "reachable": True, "pages": {},
           "link_status": {}, "image_status": {}, "apis": {}, "server_errors": [], "mode": None, "partial": bool(only)}
    ok, why = check_reachable(base)
    if not ok:
        obs.update(reachable=False, error=why, log_tail=log.tail())
        return obs
    log_start = log.position()

    browser = Browser()
    obs["mode"] = browser.mode
    if browser.mode != "browser" and not quiet:
        print(f"    (browser unavailable, using plain HTTP: {getattr(browser, 'error', '')})")
    queue = list(only) if only else ["/"] + sitemap_paths(base)
    seen = set()
    try:
        while queue and len(seen) < settings.MAX_PAGES:
            path = queue.pop(0)
            if path in seen or path.startswith(SKIP_PREFIXES):
                continue
            seen.add(path)
            v = browser.visit(base + path)
            info = parse_html(v["html"]) if v["html"] else parse_html("")
            final_path = urlparse(v["final_url"]).path
            rec = {"status": v["status"], "final_path": final_path, "console": v["console"], "failed": v["failed"],
                   "widgets": v["widgets"], **info}
            obs["pages"][path] = rec
            obs["link_status"][path] = v["status"]
            for link in info["links"]:
                link["path"] = _internal_path(link["href"], base, path)
                if link["path"] and not only and link["path"] not in seen:
                    queue.append(link["path"])
    finally:
        browser.close()

    # status of every internal link and image we saw (cheap HTTP checks)
    session = requests.Session()
    for rec in obs["pages"].values():
        for link in rec["links"]:
            p = link.get("path")
            if p and p not in obs["link_status"] and not p.startswith(SKIP_PREFIXES):
                try:
                    r = session.get(base + p, timeout=8, allow_redirects=False)
                    obs["link_status"][p] = r.status_code
                except requests.RequestException:
                    obs["link_status"][p] = 0
        for img in rec["images"]:
            src = img["src"]
            if src and src not in obs["image_status"] and _internal_path(src, base, "/"):
                try:
                    obs["image_status"][src] = session.head(base + _internal_path(src, base, "/"), timeout=8).status_code
                except requests.RequestException:
                    obs["image_status"][src] = 0

    # JSON APIs the pages depend on, plus derived files listed in the runbook
    endpoints = {e for rec in obs["pages"].values() for e in rec["endpoints"]}
    endpoints |= {d["endpoint"] for d in runbook().get("derived", [])}
    for ep in sorted(endpoints):
        try:
            r = session.get(base + ep, timeout=8)
            entry = {"status": r.status_code, "content_type": r.headers.get("content-type", ""), "bytes": len(r.content)}
            try:
                json.loads(r.text)
                entry["valid_json"] = True
            except json.JSONDecodeError as exc:
                entry.update(valid_json=False, error=str(exc), tail=r.text[-160:])
        except requests.RequestException as exc:
            entry = {"status": 0, "valid_json": False, "error": str(exc)}
        obs["apis"][ep] = entry

    time.sleep(0.2)  # let the server flush its log
    obs["server_errors"] = parse_server_errors(log.read_since(log_start))
    obs["seconds"] = round(time.time() - started, 1)
    return obs


def merge(previous, fresh):
    """Overlay a partial observation (a re-check of some pages) on a full one."""
    if not fresh["reachable"] or not previous or not previous.get("reachable"):
        return fresh
    merged = json.loads(json.dumps(previous))
    merged["pages"].update(fresh["pages"])
    merged["link_status"].update(fresh["link_status"])
    merged["image_status"].update(fresh["image_status"])
    merged["apis"] = fresh["apis"]
    rechecked = set(fresh["pages"])
    merged["server_errors"] = [e for e in previous["server_errors"] if e["path"] not in rechecked] + fresh["server_errors"]
    merged["time"] = fresh["time"]
    return merged
