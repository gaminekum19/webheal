"""BrightSmile Dental Clinic — Flask site."""
import json
import logging
import re
import traceback
from datetime import date, datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

import yaml
from flask import Flask, Response, abort, jsonify, redirect, render_template, request, send_file, url_for
from werkzeug.exceptions import HTTPException

import booking

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
CONFIG = yaml.safe_load((BASE / "config.yaml").read_text())

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True

(BASE / "logs").mkdir(exist_ok=True)
_handler = RotatingFileHandler(BASE / "logs" / "server.log", maxBytes=5_000_000, backupCount=2)
_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
app.logger.addHandler(_handler)
app.logger.setLevel(logging.INFO)
logging.getLogger("werkzeug").addHandler(_handler)

_cache = {}


def load(name):
    """Load data/<name>.json, re-reading it when the file changes."""
    path = DATA / f"{name}.json"
    mtime = path.stat().st_mtime
    hit = _cache.get(name)
    if hit and hit[0] == mtime:
        return hit[1]
    value = json.loads(path.read_text(encoding="utf-8"))
    _cache[name] = (mtime, value)
    return value


def find(collection, slug):
    for item in load(collection):
        if item["slug"] == slug:
            return item
    abort(404)


def seo_for(path, title, description, image=None):
    """Page defaults, overridden by data/seo.json (edited by the marketing team)."""
    meta = {"title": title, "description": description, "image": image or CONFIG["site"]["default_og_image"]}
    meta.update({k: v for k, v in load("seo").get(path, {}).items() if k in meta})
    meta["url"] = CONFIG["site"]["base_url"].rstrip("/") + path
    return meta


@app.context_processor
def inject_globals():
    return {"clinic": CONFIG["clinic"], "features": CONFIG["features"], "year": date.today().year}


@app.template_filter("inr")
def inr(value):
    """Indian digit grouping: 65000 -> 65,000 ; 220000 -> 2,20,000."""
    s = str(int(value))
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    head = re.sub(r"(\d)(?=(\d{2})+$)", r"\1,", head)
    return f"{head},{tail}"


@app.template_filter("nicedate")
def nicedate(value):
    return datetime.strptime(value, "%Y-%m-%d").strftime("%-d %B %Y")


@app.before_request
def legacy_redirects():
    target = load("redirects").get(request.path)
    if target:
        return redirect(target, code=301)


@app.route("/")
def home():
    return render_template(
        "home.html",
        services=load("services"), doctors=load("doctors"), branches=load("branches"), posts=load("posts")[:3],
        seo=seo_for("/", f"{CONFIG['clinic']['name']} · Dentists in Koregaon Park, Baner & Kothrud",
                    "Unhurried, honest dentistry in Pune since 2009. Implants, root canals, aligners and children's dentistry across three clinics."),
    )


@app.route("/services")
def services_index():
    return render_template("services_index.html", services=load("services"),
                           seo=seo_for("/services", "Treatments & Prices | BrightSmile Dental, Pune",
                                       "Every treatment we offer, with starting prices in rupees and how long each appointment takes."))


@app.route("/services/<slug>")
def service(slug):
    svc = find("services", slug)
    doctors = [d for d in load("doctors") if slug in d["services"]]
    slots_per_day = (8 * 60) // svc["duration_min"]
    return render_template("service.html", s=svc, doctors=doctors, slots_per_day=slots_per_day,
                           seo=seo_for(request.path, f"{svc['name']} in Pune from ₹{inr(svc['price_from'])} | BrightSmile",
                                       svc["short"], svc["image"]))


@app.route("/doctors")
def doctors_index():
    return render_template("doctors_index.html", doctors=load("doctors"),
                           seo=seo_for("/doctors", "Our Dentists | BrightSmile Dental, Pune",
                                       "Six specialist dentists: a prosthodontist, endodontist, orthodontist, paediatric dentist, oral surgeon and periodontist."))


@app.route("/doctors/<slug>")
def doctor(slug):
    doc = find("doctors", slug)
    services = [s for s in load("services") if s["slug"] in doc["services"]]
    branches = [b for b in load("branches") if b["slug"] in doc["branches"]]
    return render_template("doctor.html", d=doc, services=services, branches=branches,
                           seo=seo_for(request.path, f"{doc['name']}, {doc['role'].split('·')[-1].strip()} | BrightSmile Pune",
                                       f"{doc['name']} ({doc['quals']}), {doc['years']} years of practice. {doc['bio'][0][:90]}", doc["photo"]))


@app.route("/locations")
def locations_index():
    return render_template("locations_index.html", branches=load("branches"),
                           seo=seo_for("/locations", "Clinic Locations & Hours | BrightSmile Dental, Pune",
                                       "Addresses, opening hours, parking and phone numbers for our Koregaon Park, Baner and Kothrud clinics."))


@app.route("/locations/<slug>")
def location(slug):
    br = find("branches", slug)
    doctors = [d for d in load("doctors") if slug in d["branches"]]
    return render_template("location.html", b=br, doctors=doctors,
                           seo=seo_for(request.path, f"Dentist in {br['name']}, Pune | BrightSmile",
                                       f"BrightSmile {br['name']}: {br['address']}. {br['notes']}", br["image"]))


@app.route("/blog")
def blog_index():
    return render_template("blog_index.html", posts=load("posts"),
                           seo=seo_for("/blog", "Notes from the Chair | BrightSmile Dental Blog",
                                       "Plain-language articles from our dentists on root canals, aligners, children's teeth, gums and emergencies."))


@app.route("/blog/<slug>")
def post(slug):
    p = find("posts", slug)
    author = next((d for d in load("doctors") if d["slug"] == p["author"]), None)
    return render_template("post.html", p=p, author=author,
                           seo=seo_for(request.path, f"{p['title']} | BrightSmile", p["excerpt"], p["image"]))


@app.route("/book", methods=["GET", "POST"])
def book():
    branches = load("branches")
    services = load("services")
    errors, form = {}, request.form if request.method == "POST" else {}
    if request.method == "POST":
        br = next((b for b in branches if b["slug"] == form.get("branch")), None)
        if not br:
            errors["branch"] = "Choose a clinic."
        if form.get("service") not in {s["slug"] for s in services}:
            errors["service"] = "Choose a treatment."
        if not re.fullmatch(r"[A-Za-z .'-]{2,60}", form.get("name", "").strip()):
            errors["name"] = "Please enter your name."
        if not re.fullmatch(r"(\+91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}", form.get("phone", "").strip()):
            errors["phone"] = "Enter a 10-digit Indian mobile number."
        if not form.get("slot"):
            errors["slot"] = "Pick a time."
        if not errors:
            try:
                ref = booking.create_booking(CONFIG, br, form["service"], form["day"], form["slot"],
                                             form["name"].strip(), form["phone"].strip(), form.get("email", "").strip())
                return redirect(url_for("book_confirmed", ref=ref, branch=br["slug"], day=form["day"], slot=form["slot"]))
            except ValueError as exc:
                errors["slot"] = str(exc)
    first_day = date.today() + timedelta(days=1)
    if first_day.weekday() == 6:
        first_day += timedelta(days=1)
    day = form.get("day") or first_day.isoformat()
    branch = next((b for b in branches if b["slug"] == form.get("branch")), branches[0])
    slots = booking.available_slots(CONFIG, branch, day)
    return render_template("book.html", branches=branches, services=services, errors=errors, form=form,
                           day=day, branch=branch, slots=slots, min_day=date.today().isoformat(),
                           max_day=(date.today() + timedelta(days=CONFIG["booking"]["max_days_ahead"])).isoformat(),
                           seo=seo_for("/book", "Book an Appointment | BrightSmile Dental, Pune",
                                       "Pick a clinic, a treatment and a free time slot. We confirm every booking by phone within two working hours."))


@app.route("/book/confirmed")
def book_confirmed():
    br = find("branches", request.args.get("branch", ""))
    return render_template("book_confirmed.html", b=br, ref=request.args.get("ref"), day=request.args.get("day"),
                           slot=request.args.get("slot"),
                           seo=seo_for("/book/confirmed", "Booking received | BrightSmile", "Your appointment request has been received."))


@app.route("/contact", methods=["GET", "POST"])
def contact():
    errors, sent, form = {}, False, request.form if request.method == "POST" else {}
    if request.method == "POST":
        if len(form.get("name", "").strip()) < 2:
            errors["name"] = "Please tell us your name."
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", form.get("email", "").strip(), re.I):
            errors["email"] = "That email address doesn't look right."
        if len(form.get("message", "").strip()) < 10:
            errors["message"] = "A few more words, please (at least 10 characters)."
        if not errors:
            booking.save_message(CONFIG, form["name"].strip(), form["email"].strip(), form.get("phone", "").strip(),
                                 form.get("topic", ""), form["message"].strip())
            sent, form = True, {}
    return render_template("contact.html", errors=errors, sent=sent, form=form, branches=load("branches"),
                           seo=seo_for("/contact", "Contact Us | BrightSmile Dental, Pune",
                                       "Call, WhatsApp or write to BrightSmile. We reply to every message within one working day."))


@app.route("/<slug>")
def content_page(slug):
    page = find("pages", slug)
    return render_template(page.get("template", "page.html"), page=page,
                           seo=seo_for(request.path, f"{page['title']} | BrightSmile Dental, Pune", page["description"]))


@app.route("/api/slots")
def api_slots():
    br = next((b for b in load("branches") if b["slug"] == request.args.get("branch")), None)
    if not br:
        return jsonify(error="unknown branch"), 400
    day = request.args.get("date", date.today().isoformat())
    return jsonify(branch=br["slug"], date=day, slots=booking.available_slots(CONFIG, br, day))


@app.route("/api/reviews")
def api_reviews():
    # Served from a pre-built cache (python manage.py rebuild-reviews-cache).
    cache = DATA / "cache" / "reviews_feed.json"
    resp = send_file(cache, mimetype="application/json", max_age=0)
    return resp


@app.route("/healthz")
def healthz():
    return jsonify(ok=True)


@app.route("/robots.txt")
def robots():
    body = f"User-agent: *\nDisallow: /api/\nDisallow: /book/confirmed\nSitemap: {CONFIG['site']['base_url']}/sitemap.xml\n"
    return Response(body, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap():
    base = CONFIG["site"]["base_url"].rstrip("/")
    paths = ["/", "/services", "/doctors", "/locations", "/blog", "/book", "/contact"]
    paths += [f"/services/{s['slug']}" for s in load("services")]
    paths += [f"/doctors/{d['slug']}" for d in load("doctors")]
    paths += [f"/locations/{b['slug']}" for b in load("branches")]
    paths += [f"/blog/{p['slug']}" for p in load("posts")]
    paths += [f"/{p['slug']}" for p in load("pages")]
    urls = "".join(f"<url><loc>{base}{p}</loc></url>" for p in paths)
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
                    mimetype="application/xml")


@app.errorhandler(Exception)
def on_error(exc):
    if isinstance(exc, HTTPException):
        if exc.code == 404:
            return render_template("404.html", seo={"title": "Page not found | BrightSmile", "description": "", "image": "", "url": ""}), 404
        return exc
    app.logger.error("request_failed method=%s path=%s exc=%s\n%s",
                     request.method, request.path, type(exc).__name__, traceback.format_exc().rstrip())
    return render_template("500.html", seo={"title": "Something went wrong | BrightSmile", "description": "", "image": "", "url": ""}), 500


if __name__ == "__main__":
    app.logger.info("site_start port=%s", CONFIG["site"]["port"])
    app.run(host="127.0.0.1", port=CONFIG["site"]["port"], debug=False, threaded=True)
