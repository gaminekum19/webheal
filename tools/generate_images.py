"""Generate the site's local images with Pillow (no stock photos, no hotlinking)."""
import argparse
import hashlib
import json
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
PALETTE_FILE = SITE / "static" / "palette.json"

DEFAULT_PALETTE = {
    "paper": "#F6EFE6", "ink": "#2B2522", "accent": "#C4663F", "accent2": "#7C8C6E",
    "soft": "#E9D8C4", "deep": "#5A3E36",
}


def palette():
    if PALETTE_FILE.exists():
        return {**DEFAULT_PALETTE, **json.loads(PALETTE_FILE.read_text())}
    return DEFAULT_PALETTE


def _rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _base(w, h, rnd, pal):
    """Blurred colour fields + grain, like an out-of-focus photo."""
    colours = [_rgb(pal[k]) for k in ("soft", "accent", "accent2", "paper", "deep")]
    img = Image.new("RGB", (w, h), _rgb(pal["paper"]))
    d = ImageDraw.Draw(img)
    for _ in range(9):
        c = rnd.choice(colours)
        r = rnd.randint(int(min(w, h) * .2), int(min(w, h) * .7))
        x, y = rnd.randint(-r // 2, w), rnd.randint(-r // 2, h)
        d.ellipse([x - r, y - r, x + r, y + r], fill=_mix(c, _rgb(pal["paper"]), rnd.uniform(.35, .75)))
    img = img.filter(ImageFilter.GaussianBlur(min(w, h) / 9))
    grain = Image.effect_noise((w, h), 18).convert("RGB")
    return Image.blend(img, grain, 0.06)


FONT = Path(__file__).resolve().parent / "SchibstedGrotesk.ttf"


def _font(size, weight=b"Regular"):
    try:
        f = ImageFont.truetype(str(FONT), size)
        try:
            f.set_variation_by_name(weight)
        except Exception:
            pass
        return f
    except OSError:
        return ImageFont.load_default()


def _tooth(d, cx, cy, s, fill, line=None):
    """A molar: rounded crown with two tapering roots, drawn as one shape."""
    d.rounded_rectangle([cx - s, cy - s * 1.05, cx + s, cy + s * .25], radius=int(s * .5), fill=fill)
    d.polygon([(cx - s * .95, cy), (cx - s * .62, cy + s * 1.35), (cx - s * .38, cy + s * 1.38), (cx - s * .12, cy + s * .45),
               (cx + s * .12, cy + s * .45), (cx + s * .38, cy + s * 1.38), (cx + s * .62, cy + s * 1.35), (cx + s * .95, cy)], fill=fill)
    if line:
        d.arc([cx - s * .55, cy - s * .75, cx + s * .55, cy - s * .2], 200, 340, fill=line, width=max(2, s // 22))


def _motif(img, kind, rnd, pal, name=""):
    w, h = img.size
    d = ImageDraw.Draw(img, "RGBA")
    ink, accent, paper = _rgb(pal["ink"]), _rgb(pal["accent"]), _rgb(pal["paper"])
    deep, soft, a2 = _rgb(pal["deep"]), _rgb(pal["soft"]), _rgb(pal["accent2"])
    cx, cy, s = w // 2, h // 2, min(w, h) // 5
    lw = max(2, min(w, h) // 160)
    if kind == "monogram":  # doctor portraits: initials, a fine ring and a shoulder line
        parts = [p for p in name.split("-") if p not in ("dr",)]
        initials = "".join(p[0].upper() for p in parts[:2])
        r = int(min(w, h) * .34)
        d.ellipse([cx - r, cy - r - s * .2, cx + r, cy + r - s * .2], outline=ink + (150,), width=lw)
        f = _font(int(r * .9), b"Medium")
        d.text((cx, cy - s * .2), initials, font=f, fill=deep + (235,), anchor="mm")
        d.line([w * .12, h * .86, w * .88, h * .86], fill=ink + (90,), width=lw)
    elif kind == "room":  # hero: a calm treatment room — window, lamp, chair, plant
        d.rectangle([w * .08, h * .1, w * .46, h * .7], fill=paper + (235,))
        for i in (1, 2):
            d.line([w * .08 + (w * .38) * i / 3, h * .1, w * .08 + (w * .38) * i / 3, h * .7], fill=soft + (255,), width=lw * 2)
        d.line([w * .08, h * .4, w * .46, h * .4], fill=soft + (255,), width=lw * 2)
        d.line([w * .68, 0, w * .68, h * .22], fill=ink + (200,), width=lw)
        d.pieslice([w * .6, h * .18, w * .76, h * .34], 180, 360, fill=deep + (255,))
        d.rounded_rectangle([w * .5, h * .55, w * .9, h * .66], radius=int(h * .04), fill=accent + (240,))
        d.polygon([(w * .52, h * .58), (w * .6, h * .42), (w * .66, h * .44), (w * .6, h * .6)], fill=accent + (240,))
        d.rectangle([w * .68, h * .66, w * .71, h * .86], fill=ink + (220,))
        d.rectangle([w * .58, h * .86, w * .81, h * .89], fill=ink + (220,))
        d.rectangle([w * .14, h * .78, w * .22, h * .92], fill=deep + (230,))
        for k in range(5):
            ang = -0.9 + k * .45
            d.ellipse([w * .18 + ang * w * .06 - w * .03, h * .62 - abs(ang) * h * .05, w * .18 + ang * w * .06 + w * .03, h * .8 - abs(ang) * h * .05], fill=a2 + (230,))
        d.rectangle([0, h * .92, w, h], fill=soft + (255,))
    elif kind == "building":
        d.rectangle([cx - s * 2.2, cy - s * .8, cx + s * 2.2, cy + s * 2.5], fill=paper + (240,))
        for i in range(-2, 3):
            d.rectangle([cx + i * s * .85 - s * .26, cy - s * .35, cx + i * s * .85 + s * .26, cy + s * .45], fill=a2 + (210,))
            d.line([cx + i * s * .85, cy - s * .35, cx + i * s * .85, cy + s * .45], fill=paper + (255,), width=lw)
        d.rectangle([cx - s * .42, cy + s * 1.05, cx + s * .42, cy + s * 2.5], fill=deep + (235,))
        d.rectangle([cx - s * 2.4, cy - s * 1.05, cx + s * 2.4, cy - s * .8], fill=ink + (230,))
        d.ellipse([cx + s * 1.5, cy + s * .9, cx + s * 2.7, cy + s * 2.1], fill=accent + (220,))
        d.rectangle([cx + s * 2.05, cy + s * 1.8, cx + s * 2.15, cy + s * 2.5], fill=ink + (200,))
    elif kind == "aligner":
        d.rounded_rectangle([cx - s * 2.2, cy - s * .75, cx + s * 2.2, cy + s * .75], radius=int(s * .6), outline=ink + (110,), width=lw)
        for k in range(7):
            x = cx - s * 1.85 + k * s * .55
            d.rounded_rectangle([x, cy - s * .45, x + s * .46, cy + s * .45], radius=int(s * .18), fill=(255, 255, 255, 150), outline=ink + (90,), width=lw)
    elif kind == "brush":
        d.rounded_rectangle([cx - s * 2.4, cy + s * .15, cx + s * 1.2, cy + s * .45], radius=int(s * .15), fill=accent + (240,))
        d.rounded_rectangle([cx + s * 1.0, cy - s * .1, cx + s * 2.2, cy + s * .5], radius=int(s * .12), fill=paper + (255,))
        for k in range(9):
            x = cx + s * 1.08 + k * s * .13
            d.line([x, cy - s * .55, x, cy - s * .1], fill=deep + (200,), width=lw)
    elif kind == "shade":
        tones = [_mix(paper, (255, 255, 255), .6), paper, _mix(paper, soft, .5), soft, _mix(soft, a2, .5), _mix(soft, deep, .25)]
        for k, tone in enumerate(tones):
            x = cx - s * 2.1 + k * s * .72
            d.rounded_rectangle([x, cy - s * .9, x + s * .56, cy + s * 1.1], radius=int(s * .22), fill=tone + (255,))
            d.text((x + s * .28, cy + s * 1.35), f"A{k + 1}", font=_font(max(12, s // 4)), fill=ink + (170,), anchor="mm")
    elif kind == "lens":
        for k, r in enumerate((2.0, 1.6, 1.2)):
            d.ellipse([cx - s * r, cy - s * r, cx + s * r, cy + s * r], outline=ink + (60 + k * 40,), width=lw)
        _tooth(d, cx, cy - s * .1, int(s * .7), paper + (250,), deep + (160,))
        d.line([cx, cy - s * .2, cx - s * .25, cy + s * .8], fill=accent + (230,), width=lw * 2)
        d.line([cx, cy - s * .2, cx + s * .25, cy + s * .8], fill=accent + (230,), width=lw * 2)
    elif kind == "implant":
        _tooth(d, cx, cy - s * .9, int(s * .75), paper + (250,))
        d.rectangle([cx - s * .35, cy - s * .55, cx + s * .35, cy - s * .25], fill=_mix(deep, paper, .4) + (255,))
        for k in range(6):
            y = cy - s * .2 + k * s * .3
            ww = s * (.42 - k * .04)
            d.polygon([(cx - ww, y), (cx + ww, y), (cx + ww * .8, y + s * .22), (cx - ww * .8, y + s * .22)], fill=_mix(deep, paper, .25 + k * .03) + (255,))
    elif kind == "kids":
        _tooth(d, cx - s * .4, cy, int(s * .85), paper + (250,), deep + (150,))
        d.ellipse([cx - s * .75, cy - s * .45, cx - s * .6, cy - s * .3], fill=ink + (200,))
        d.ellipse([cx - s * .2, cy - s * .45, cx - s * .05, cy - s * .3], fill=ink + (200,))
        d.ellipse([cx + s * 1.0, cy - s * 1.6, cx + s * 1.8, cy - s * .6], fill=accent + (230,))
        d.line([cx + s * 1.4, cy - s * .6, cx + s * 1.25, cy + s * 1.2], fill=ink + (150,), width=lw)
    elif kind == "gums":
        d.chord([cx - s * 2.3, cy - s * 1.4, cx + s * 2.3, cy + s * 1.0], 0, 180, fill=_mix(accent, paper, .25) + (255,))
        for k in range(6):
            x = cx - s * 1.75 + k * s * .6
            d.rounded_rectangle([x, cy - s * .55, x + s * .5, cy + s * .55], radius=int(s * .2), fill=paper + (255,))
    elif kind == "xray":
        d.rectangle([w * .08, h * .14, w * .92, h * .86], fill=_mix(ink, deep, .3) + (245,))
        for k in range(8):
            x = w * .14 + k * w * .092
            tilt = (k - 3.5) * s * .05
            _tooth(d, x + w * .03 + tilt, h * .42, int(s * .32), (215, 218, 212, 200))
            _tooth(d, x + w * .03 - tilt, h * .62, int(s * .32), (215, 218, 212, 170))
        d.ellipse([w * .78, h * .6, w * .86, h * .74], outline=accent + (255,), width=lw * 2)
    elif kind == "glass":
        d.polygon([(cx - s * .7, cy - s * 1.4), (cx + s * .7, cy - s * 1.4), (cx + s * .55, cy + s * 1.4), (cx - s * .55, cy + s * 1.4)], fill=(255, 255, 255, 120))
        d.polygon([(cx - s * .64, cy - s * .6), (cx + s * .64, cy - s * .6), (cx + s * .55, cy + s * 1.4), (cx - s * .55, cy + s * 1.4)], fill=(252, 251, 247, 255))
        d.rounded_rectangle([cx + s * 1.0, cy + s * .2, cx + s * 2.3, cy + s * 1.4], radius=int(s * .1), fill=deep + (235,))
        d.rectangle([cx + s * 1.55, cy + s * .45, cx + s * 1.75, cy + s * 1.15], fill=paper + (255,))
        d.rectangle([cx + s * 1.3, cy + s * .7, cx + s * 2.0, cy + s * .9], fill=paper + (255,))
    elif kind == "citrus":
        for k, (dx, dy, r) in enumerate(((-1.2, .1, 1.0), (.6, -.4, .8), (1.6, .7, .55))):
            c = (accent, a2, soft)[k]
            d.ellipse([cx + s * dx - s * r, cy + s * dy - s * r, cx + s * dx + s * r, cy + s * dy + s * r], fill=c + (235,))
            for a in range(0, 360, 45):
                import math
                d.line([cx + s * dx, cy + s * dy, cx + s * dx + math.cos(math.radians(a)) * s * r * .8,
                        cy + s * dy + math.sin(math.radians(a)) * s * r * .8], fill=paper + (180,), width=lw)
    elif kind == "bowl":
        d.pieslice([cx - s * 1.6, cy - s * 1.2, cx + s * 1.6, cy + s * 1.6], 0, 180, fill=accent + (240,))
        d.ellipse([cx - s * 1.55, cy - s * .32, cx + s * 1.55, cy + s * .32], fill=soft + (255,))
        d.ellipse([cx - s * .3, cy - s * .2, cx + s * .25, cy + s * .05], fill=(232, 196, 120, 230))
        d.line([cx + s * .6, cy - s * 1.2, cx + s * 1.1, cy - s * .1], fill=ink + (200,), width=lw * 2)
    else:  # tooth
        _tooth(d, cx, cy - s * .2, s, paper + (250,), deep + (140,))
    return img


def make_image(path, size, kind="tooth", label=None, seed=None, pal=None):
    """Create one image at `path` (absolute or relative to site/)."""
    path = Path(path)
    if not path.is_absolute():
        path = SITE / path
    pal = pal or palette()
    rnd = random.Random(seed or int(hashlib.md5(str(path.name).encode()).hexdigest()[:8], 16))
    img = _motif(_base(*size, rnd, pal), kind, rnd, pal, path.stem)
    if label:
        d = ImageDraw.Draw(img, "RGBA")
        font = _font(max(14, size[1] // 22))
        d.text((size[0] * .05, size[1] * .88), label, fill=_rgb(pal["ink"]) + (190,), font=font)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".png":
        img.save(path)
    else:
        img.save(path, quality=84, optimize=True)
    return path


CATALOGUE = {
    # path: (size, motif)
    "static/img/hero-home.jpg": ((1200, 900), "room"),
    "static/img/about-clinic.jpg": ((1200, 840), "building"),
    "static/img/og-default.jpg": ((1200, 630), "tooth"),
    "static/img/services/checkup.jpg": ((800, 560), "brush"),
    "static/img/services/whitening.jpg": ((800, 560), "shade"),
    "static/img/services/root-canal.jpg": ((800, 560), "lens"),
    "static/img/services/implants.jpg": ((800, 560), "implant"),
    "static/img/services/aligners.jpg": ((800, 560), "aligner"),
    "static/img/services/kids.jpg": ((800, 560), "kids"),
    "static/img/services/gums.jpg": ((800, 560), "gums"),
    "static/img/services/wisdom.jpg": ((800, 560), "xray"),
    "static/img/branches/koregaon-park.jpg": ((800, 560), "building"),
    "static/img/branches/baner.jpg": ((800, 560), "building"),
    "static/img/branches/kothrud.jpg": ((800, 560), "building"),
    "static/img/blog/root-canal.jpg": ((800, 560), "lens"),
    "static/img/blog/aligners-braces.jpg": ((800, 560), "aligner"),
    "static/img/blog/first-visit.jpg": ((800, 560), "kids"),
    "static/img/blog/bleeding-gums.jpg": ((800, 560), "brush"),
    "static/img/blog/whitening-myths.jpg": ((800, 560), "citrus"),
    "static/img/blog/soft-food.jpg": ((800, 560), "bowl"),
    "static/img/blog/emergency.jpg": ((800, 560), "glass"),
}
for slug in ["dr-meera-kulkarni", "dr-arjun-deshpande", "dr-ananya-rao", "dr-farah-sheikh", "dr-rohan-joshi", "dr-sneha-patil"]:
    CATALOGUE[f"static/img/doctors/{slug}.jpg"] = ((600, 600), "monogram")


def motif_for(rel):
    """Best motif for an image path (used when the agent has to recreate a missing image)."""
    rel = rel.lstrip("/")
    if rel in CATALOGUE:
        return CATALOGUE[rel][1]
    if "/doctors/" in rel:
        return "monogram"
    if "/branches/" in rel:
        return "building"
    return "tooth"


def make_logo(pal):
    for name, size in (("logo.png", 160), ("favicon.png", 64)):
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse([0, 0, size - 1, size - 1], fill=_rgb(pal["accent"]))
        _tooth(d, size // 2, int(size * .46), size // 4, _rgb(pal["paper"]))
        img.save(SITE / "static" / "img" / name)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--force", action="store_true", help="overwrite existing images (including real photos)")
    args = ap.parse_args()
    pal = palette()
    made = 0
    for rel, (size, kind) in CATALOGUE.items():
        if args.only and args.only != rel:
            continue
        if (SITE / rel).exists() and not (args.force or args.only):
            continue  # keep photos and images that are already there
        make_image(rel, size, kind, pal=pal)
        made += 1
    if args.force:
        make_logo(pal)
    print(f"generated {made} image(s); existing ones kept (use --force to regenerate)")


if __name__ == "__main__":
    main()
