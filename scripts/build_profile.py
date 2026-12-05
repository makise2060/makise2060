#!/usr/bin/env python3
"""Generate the SVGs behind the profile README (a light and a dark variant each).

  build_profile.py static [dir=assets]   hero banner + stack panel. Offline and
                                        deterministic, committed to `main`.
  build_profile.py live   [dir=dist]    project cards + GitHub stats. Reads the
                                        GitHub API; the workflow pushes the result
                                        to the `output` branch.

Text is shaped with HarfBuzz and written into the SVG as outlines: a README image
cannot load webfonts, so turning text into paths is the only way kerning and chip
widths come out identical on every platform.

Needs: pip install -r requirements.txt
Env:   GITHUB_TOKEN (optional, live mode only)
"""

import json
import os
import sys
import urllib.request
from functools import lru_cache
from pathlib import Path

import uharfbuzz as hb

USER = "makise2060"
HERE = Path(__file__).resolve().parent

W = 840          # full-width panel, roughly the content width of a profile README
CARD_W = 416     # half-width card
GUTTER = 8       # two cards side by side: 4px transparent bleed on each side
CARD_H = 136

# ── palette ───────────────────────────────────────────────────────────────────
# Accent: FluxTie's Material blue → cyan → indigo.
THEMES = {
    "dark": dict(
        bg="#0A0E17", panel="#0E141F", line="#1D2433", cell="#FFFFFF", cell_op=0.05,
        hi="#E9EEF8", text="#9FAABE", dim="#6C7A91",
        fill=("#2E8BFF", "#3ED6F0", "#9E8CFF"),
        ink=("#4FA2FF", "#4FDDF4", "#B0A2FF"),
        chip="#111827", glow=0.22,
    ),
    "light": dict(
        bg="#F6F8FC", panel="#EDF1F8", line="#DCE2EE", cell="#0D1524", cell_op=0.05,
        hi="#0D1524", text="#46536A", dim="#6B7A93",
        fill=("#1565D8", "#0E9FBF", "#6D4AE0"),
        ink=("#1258C2", "#0B8AA6", "#5C3CC8"),
        chip="#FFFFFF", glow=0.16,
    ),
}


def n(v):
    """Shortest SVG-safe number."""
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def hexrgb(c):
    return [int(c[i:i + 2], 16) for i in (1, 3, 5)]


def ramp(stops, t):
    """Pick a colour along the accent ramp, t in [0, 1]."""
    t = min(max(t, 0.0), 1.0) * (len(stops) - 1)
    i = min(int(t), len(stops) - 2)
    a, b, f = hexrgb(stops[i]), hexrgb(stops[i + 1]), t - i
    return "#%02X%02X%02X" % tuple(round(a[k] + (b[k] - a[k]) * f) for k in range(3))


# ── typography: shape with HarfBuzz, emit outlines ────────────────────────────
MONO = {400: "IBMPlexMono-Regular.ttf", 500: "IBMPlexMono-Medium.ttf", 600: "IBMPlexMono-SemiBold.ttf"}


@lru_cache(maxsize=None)
def font(family, weight):
    name = "IBMPlexSans.ttf" if family == "sans" else MONO[weight]
    face = hb.Face(hb.Blob.from_file_path(str(HERE / "fonts" / name)))
    assert face.upem == 1000, f"unexpected upem in {name}"
    return hb.Font(face)


class Pen:
    """Collect glyph outlines straight into SVG path data."""

    __slots__ = ("parts", "scale", "dx", "dy")

    def __init__(self, scale):
        self.parts = []
        self.scale = scale
        self.dx = 0.0
        self.dy = 0.0

    def _pt(self, x, y):
        return f"{n(self.dx + x * self.scale)} {n(self.dy - y * self.scale)}"

    # uharfbuzz's pen protocol passes points as tuples
    def moveTo(self, pt):
        self.parts.append("M" + self._pt(*pt))

    def lineTo(self, pt):
        self.parts.append("L" + self._pt(*pt))

    def qCurveTo(self, *pts):
        if len(pts) == 1:                      # implied on-curve end point only
            self.parts.append("L" + self._pt(*pts[0]))
            return
        ctrl, end = pts[0], pts[-1]
        if len(pts) == 2:
            self.parts.append(f"Q{self._pt(*ctrl)} {self._pt(*end)}")
        else:                                  # several off-curve points: split
            for a, b in zip(pts, pts[1:]):
                mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                self.parts.append(f"Q{self._pt(*a)} {self._pt(*mid)}")
            self.parts.append("L" + self._pt(*end))

    def curveTo(self, c1, c2, pt):
        self.parts.append(f"C{self._pt(*c1)} {self._pt(*c2)} {self._pt(*pt)}")

    def closePath(self):
        self.parts.append("Z")


@lru_cache(maxsize=None)
def shape(s, size, weight=400, family="sans", ls=0.0):
    """Return (path data with the baseline at 0,0, advance width)."""
    f = font(family, weight)
    buf = hb.Buffer()
    buf.add_str(s)
    buf.guess_segment_properties()
    hb.shape(f, buf, {"kern": True, "liga": True})
    scale = size / f.face.upem
    pen = Pen(scale)
    x = 0.0
    for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
        pen.dx = x + pos.x_offset * scale
        pen.dy = -pos.y_offset * scale
        f.draw_glyph_with_pen(info.codepoint, pen)
        x += pos.x_advance * scale + ls
    return "".join(pen.parts), (x - ls if s else 0.0)


def tw(s, size, weight=400, family="sans", ls=0.0):
    return shape(s, size, weight, family, ls)[1]


def text(x, y, s, size, weight=400, fill="#fff", family="sans", ls=0.0, anchor="start"):
    if not s:
        return ""
    d, adv = shape(s, size, weight, family, ls)
    if anchor == "middle":
        x -= adv / 2
    elif anchor == "end":
        x -= adv
    return f'<path transform="translate({n(x)} {n(y)})" d="{d}" fill="{fill}"/>'


def wrap(s, max_w, size, weight=400, family="sans"):
    out, cur = [], ""
    for word in s.split():
        trial = f"{cur} {word}".strip()
        if not cur or tw(trial, size, weight, family) <= max_w:
            cur = trial
        else:
            out.append(cur)
            cur = word
    if cur:
        out.append(cur)
    return out


def ellipsize(s, max_w, size, weight=400, family="sans"):
    if tw(s, size, weight, family) <= max_w:
        return s
    while s and tw(s + "…", size, weight, family) > max_w:
        s = s[:-1].rstrip()
    return s + "…"


def chip(x, y, label, th, h=25, size=11.5, padx=12, weight=400):
    w = tw(label, size, weight, "mono") + padx * 2
    out = (
        f'<rect x="{n(x)}" y="{n(y)}" width="{n(w)}" height="{n(h)}" rx="{n(h / 2)}" '
        f'fill="{th["chip"]}" stroke="{th["line"]}"/>'
        + text(x + padx, y + h / 2 + size * 0.36, label, size, weight, th["text"], "mono")
    )
    return out, w


# ── svg shell ─────────────────────────────────────────────────────────────────
def defs(th, dark, glow=True, dots=True):
    out = ['<defs><linearGradient id="grad" x1="0" y1="0" x2="1" y2="1">']
    for i, c in enumerate(th["fill"]):
        out.append(f'<stop offset="{i / (len(th["fill"]) - 1):.2f}" stop-color="{c}"/>')
    out.append("</linearGradient>")
    if glow:
        out.append(
            '<radialGradient id="glow" cx="0.5" cy="0.5" r="0.5">'
            f'<stop offset="0" stop-color="{th["fill"][0]}" stop-opacity="{th["glow"]}"/>'
            f'<stop offset="1" stop-color="{th["fill"][0]}" stop-opacity="0"/>'
            "</radialGradient>"
        )
    if dots:
        out.append(
            '<pattern id="dots" width="18" height="18" patternUnits="userSpaceOnUse">'
            f'<circle cx="2" cy="2" r="1.1" fill="{th["cell"]}" fill-opacity="{0.16 if dark else 0.13}"/>'
            "</pattern>"
        )
    out.append("</defs>")
    return "".join(out)


def svg(w, h, body, th, dark, title):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{n(w)}" height="{n(h)}" '
        f'viewBox="0 0 {n(w)} {n(h)}" role="img" aria-labelledby="t">'
        f'<title id="t">{esc(title)}</title>{defs(th, dark)}{"".join(body)}</svg>'
    )


# ── hero ──────────────────────────────────────────────────────────────────────
def hero(th, dark):
    h = 300
    out = [
        f'<rect width="{W}" height="{h}" fill="{th["bg"]}"/>',
        '<ellipse cx="250" cy="118" rx="330" ry="150" fill="url(#glow)"/>',
        f'<rect x="470" y="0" width="{W - 470}" height="{h}" fill="url(#dots)"/>',
    ]

    # decorative screen stack: three offset phones, suggests the apps he ships
    out.append('<g opacity="0.92">')
    for dx, dy, rot, op in ((0, 0, -8, 0.95), (28, 16, -4, 0.5), (56, 32, 0, 0.3)):
        x, y = 588 + dx, 50 + dy
        out.append(
            f'<g transform="rotate({rot} {n(x + 52)} {n(y + 68)})" opacity="{op}">'
            f'<rect x="{n(x)}" y="{n(y)}" width="104" height="136" rx="18" fill="{th["panel"]}" '
            f'stroke="url(#grad)" stroke-width="1.4"/>'
            f'<rect x="{n(x + 12)}" y="{n(y + 18)}" width="80" height="6" rx="3" fill="url(#grad)" opacity="0.8"/>'
            f'<rect x="{n(x + 12)}" y="{n(y + 34)}" width="54" height="6" rx="3" fill="{th["cell"]}" opacity="0.14"/>'
            f'<rect x="{n(x + 12)}" y="{n(y + 48)}" width="66" height="6" rx="3" fill="{th["cell"]}" opacity="0.09"/>'
            f'<rect x="{n(x + 12)}" y="{n(y + 74)}" width="80" height="40" rx="8" fill="{th["cell"]}" opacity="0.06"/>'
            "</g>"
        )
    out.append("</g>")

    out.append(text(44, 62, "BACKEND ENGINEER · ANDROID · AUTOMATION", 11.5, 500, th["dim"], "mono", ls=3.0))
    out.append(text(42, 170, "makise", 88, 600, "url(#grad)", "sans", ls=-1.2))
    out.append(text(46, 202, "@makise2060", 13, 400, th["ink"][0], "mono", ls=0.6))
    out.append(text(46 + tw("@makise2060", 13, 400, "mono", 0.6) + 14, 202, "DrPepper", 13, 400, th["dim"], "mono"))
    for i, line in enumerate((
        "Backend engineer by day. Android clients, desktop wrappers and",
        "self-running automation by night.",
    )):
        out.append(text(46, 240 + i * 26, line, 16.5, 400, th["text"], "sans"))
    return svg(W, h, out, th, dark, "makise — backend engineer")


# ── stack panel ───────────────────────────────────────────────────────────────
STACK = [
    ("Android", ["Kotlin", "Jetpack Compose", "Material 3", "Coroutines"]),
    ("Backend", ["Java", "Spring Boot", "Python", "SQL"]),
    ("Desktop", ["Electron", "Rust", "Tauri", "TypeScript"]),
    ("Ops", ["GitHub Actions", "Docker", "Linux", "Git"]),
    ("AI", ["LLM gateways", "MCP", "agent tooling"]),
]


def stack(th, dark):
    pad, row_h, top = 44, 44, 58
    h = top + len(STACK) * row_h + 14
    out = [
        f'<rect width="{W}" height="{n(h)}" fill="{th["bg"]}"/>',
        f'<rect x="0.5" y="0.5" width="{W - 1}" height="{n(h - 1)}" rx="16" fill="{th["panel"]}" stroke="{th["line"]}"/>',
        text(pad, 34, "STACK", 11, 600, th["dim"], "mono", ls=3.2),
    ]
    for i, (group, items) in enumerate(STACK):
        y = top + i * row_h
        out.append(text(pad, y + 15, group, 11.5, 500, th["dim"], "mono", ls=1.6))
        x = pad + 106
        for item in items:
            body, w = chip(x, y - 3, item, th)
            out.append(body)
            x += w + 8
    return svg(W, h, out, th, dark, "Stack")


# ── project card ──────────────────────────────────────────────────────────────
LANG_COLOR = {
    "Kotlin": "#A97BFF", "Rust": "#DEA584", "Python": "#3572A5", "JavaScript": "#F1E05A",
    "TypeScript": "#3178C6", "HTML": "#E34C26", "Java": "#B07219", "CSS": "#563D7C",
    "Svelte": "#FF3E00", "Inno Setup": "#264066", "Shell": "#89E051", "C++": "#F34B7D",
}


def sparkle(x, y, r, fill):
    """Four-point star: Plex has no U+2605, so the star is drawn."""
    k = r * 0.28
    d = (f"M0 {n(-r)}L{n(k)} {n(-k)}L{n(r)} 0L{n(k)} {n(k)}L0 {n(r)}"
         f"L{n(-k)} {n(k)}L{n(-r)} 0L{n(-k)} {n(-k)}Z")
    return f'<path transform="translate({n(x)} {n(y)})" d="{d}" fill="{fill}"/>'


def card(th, dark, repo):
    x, y, w, h = 4, 4, CARD_W - 8, CARD_H
    pad = 22
    out = [
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="{th["panel"]}" stroke="{th["line"]}"/>',
        f'<rect x="{x + 14}" y="{y}" width="56" height="3" rx="1.5" fill="url(#grad)"/>',
    ]
    name = ellipsize(repo["name"], w - pad * 2 - 84, 17, 600)
    out.append(text(x + pad, y + 38, name, 17, 600, th["hi"], "sans"))
    if repo["stars"]:
        count = str(repo["stars"])
        cw = tw(count, 11.5, 400, "mono")
        out.append(sparkle(x + w - pad - cw - 8, y + 33, 4.6, th["ink"][0]))
        out.append(text(x + w - pad, y + 37, count, 11.5, 400, th["ink"][0], "mono", anchor="end"))

    lines = wrap(repo["desc"], w - pad * 2, 12.5)[:2]
    for i, line in enumerate(lines):
        out.append(text(x + pad, y + 65 + i * 20, line, 12.5, 400, th["text"], "sans"))

    base = y + h - 18
    lang = repo["lang"]
    if lang:
        out.append(f'<circle cx="{n(x + pad + 4)}" cy="{n(base - 4)}" r="4.5" fill="{LANG_COLOR.get(lang, th["dim"])}"/>')
        out.append(text(x + pad + 14, base, lang, 11, 400, th["dim"], "mono"))
    if repo["license"]:
        out.append(text(x + w - pad, base, repo["license"], 11, 400, th["dim"], "mono", anchor="end"))
    return out


def card_svg(th, dark, repo):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{CARD_W}" height="{CARD_H}" '
        f'viewBox="0 0 {CARD_W} {CARD_H}" role="img" aria-labelledby="t">'
        f'<title id="t">{esc(repo["name"])}: {esc(repo["desc"])}</title>'
        f'{defs(th, dark, glow=False, dots=False)}{"".join(card(th, dark, repo))}</svg>'
    )


# ── stats panel ───────────────────────────────────────────────────────────────
def stats(th, dark, data):
    h, pad = 196, 44
    out = [
        f'<rect width="{W}" height="{h}" fill="{th["bg"]}"/>',
        f'<rect x="0.5" y="0.5" width="{W - 1}" height="{h - 1}" rx="16" fill="{th["panel"]}" stroke="{th["line"]}"/>',
        text(pad, 34, "GITHUB", 11, 600, th["dim"], "mono", ls=3.2),
        f'<rect x="{pad}" y="0" width="56" height="3" rx="1.5" fill="url(#grad)"/>',
    ]
    cells = [
        ("CONTRIBUTIONS", data["contributions"], "last 12 months"),
        ("STARS EARNED", data["stars"], f"{data['repos']} public repos"),
        ("COMMITS", data["commits"], "pushed this year"),
        ("FOLLOWERS", data["followers"], ""),
    ]
    for i, (label, value, sub) in enumerate(cells):
        cx = pad + (i % 2) * 202
        cy = 76 + (i // 2) * 58
        out.append(text(cx, cy, label, 10, 500, th["dim"], "mono", ls=1.8))
        vs = f"{value:,}"
        out.append(text(cx, cy + 26, vs, 22, 600, th["hi"], "sans"))
        if sub:
            out.append(text(cx + tw(vs, 22, 600) + 9, cy + 25, sub, 10.5, 400, th["dim"], "mono"))

    lx, lw = 500, 296
    out.append(text(lx, 58, "LANGUAGES", 10, 500, th["dim"], "mono", ls=1.8))
    total = sum(v for _, v in data["languages"]) or 1
    y = 76
    for i, (name, size) in enumerate(data["languages"][:5]):
        pct = size / total
        out.append(text(lx, y, name, 11.5, 400, th["text"], "mono"))
        out.append(text(lx + lw, y, f"{pct * 100:.0f}%", 11, 400, th["dim"], "mono", anchor="end"))
        out.append(f'<rect x="{lx}" y="{n(y + 7)}" width="{lw}" height="6" rx="3" fill="{th["cell"]}" fill-opacity="0.08"/>')
        out.append(
            f'<rect x="{lx}" y="{n(y + 7)}" width="{n(max(lw * pct, 3))}" height="6" rx="3" fill="{ramp(th["fill"], i / 4)}"/>'
        )
        y += 24
    return svg(W, h, out, th, dark, "GitHub at a glance")


# ── output ────────────────────────────────────────────────────────────────────
def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    print(f"  {path}  ({len(content) / 1024:.1f} KiB)")


def render(fn, outdir, name, *args):
    for variant, dark in (("dark", True), ("light", False)):
        th = THEMES[variant]
        write(Path(outdir) / f"{name}-{variant}.svg", fn(th, dark, *args))


# ── data (live mode) ──────────────────────────────────────────────────────────
def api(query, variables=None):
    headers = {"Content-Type": "application/json", "User-Agent": USER}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"bearer {token}"
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables or {}}).encode(),
        headers=headers,
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        body = json.load(r)
    if "errors" in body:
        raise SystemExit(f"GitHub API error: {body['errors']}")
    return body["data"]


LIVE_QUERY = """
query($login: String!) {
  user(login: $login) {
    followers { totalCount }
    contributionsCollection {
      totalCommitContributions
      contributionCalendar { totalContributions }
    }
    repositories(first: 100, ownerAffiliations: OWNER, isFork: false, privacy: PUBLIC) {
      totalCount
      nodes {
        name
        stargazerCount
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) { edges { size node { name } } }
      }
    }
  }
}
"""

# Curated cards: (repo, one-line description). Stars and language come from the API.
CARDS = [
    ("FluxTie", "Third-party Tieba client rebuilt in Kotlin and Jetpack Compose."),
    ("dsh-agent", "Desktop webview wrapper for DeepSeek Harness."),
    ("magpie-dumate-auth", "Baidu Dumate provider plugin: cookie capture, multi-account switching."),
    ("magpie-meoo-auth", "Meoo provider plugin: PKCE sign-in, project picker, live catalog."),
    ("card-replica-studio", "Wedding-invitation editor: live preview, PNG export, no build step."),
    ("meeting-friends", "LAN desktop-pet chat, built with Electron."),
]

LICENSES = {"FluxTie": "GPL-3.0", "magpie-dumate-auth": "MIT", "magpie-meoo-auth": "MIT",
            "checkin-hub": "MIT", "workbuddy-checkin": "MIT"}


def live(outdir):
    data = api(LIVE_QUERY, {"login": USER})["user"]
    repos = data["repositories"]["nodes"]
    by_name = {r["name"]: r for r in repos}

    cards = []
    for name, desc in CARDS:
        r = by_name.get(name)
        if not r:
            print(f"  ! {name} not found, skipped")
            continue
        edges = r["languages"]["edges"]
        cards.append({
            "name": name,
            "desc": desc,
            "stars": r["stargazerCount"],
            "lang": edges[0]["node"]["name"] if edges else "",
            "license": LICENSES.get(name, ""),
        })

    for c in cards:
        for variant, dark in (("dark", True), ("light", False)):
            write(Path(outdir) / f"card-{c['name']}-{variant}.svg", card_svg(THEMES[variant], dark, c))

    langs = {}
    for r in repos:
        for e in r["languages"]["edges"]:
            langs[e["node"]["name"]] = langs.get(e["node"]["name"], 0) + e["size"]
    top = sorted(langs.items(), key=lambda kv: -kv[1])[:5]

    stats_data = {
        "contributions": data["contributionsCollection"]["contributionCalendar"]["totalContributions"],
        "commits": data["contributionsCollection"]["totalCommitContributions"],
        "stars": sum(r["stargazerCount"] for r in repos),
        "repos": data["repositories"]["totalCount"],
        "followers": data["followers"]["totalCount"],
        "languages": top,
    }
    print(
        f"  {stats_data['contributions']} contributions · {stats_data['stars']} stars · "
        f"{stats_data['repos']} repos · top: {', '.join(k for k, _ in top)}"
    )
    render(stats, outdir, "stats", stats_data)


def static(outdir):
    render(hero, outdir, "hero")
    render(stack, outdir, "stack")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "static"
    out = sys.argv[2] if len(sys.argv) > 2 else ("assets" if mode == "static" else "dist")
    print(f"{mode} → {out}")
    if mode == "static":
        static(out)
    elif mode == "live":
        live(out)
    else:
        raise SystemExit(__doc__)
