#!/usr/bin/env python3
"""Builds the static site into _site/ from the registry (mods/*/entry.json) and site.json:

    index.html            the mod list (cards rendered here; site/mods.js adds search, filters and sorting)
    mods/<id>/index.html  a page per mod, with its screenshots
    submit/index.html     how to submit
    index.json            the same data for the game (schema in README.md)

    python tools/build_site.py [--out _site] [--offline]

With GITHUB_TOKEN set (GitHub Actions) the releases are read: only published versions are listed, with their
download counts and dates. Without it the public API is tried; when that fails too (offline, or the repo does not
exist yet) every version in the registry is listed and the download counts are left out.

Every text people wrote is HTML-escaped; descriptions and changelogs go through the safe Markdown subset of
tools/mdlite.py. No external scripts, fonts or trackers (the optional giscus comments excepted, when configured).
"""

import argparse
import html
import json
import os
import shutil
import sys
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import mdlite  # noqa: E402

ASSETS = common.ROOT / "site"  # style.css, mods.js, icon.svg
# a fingerprint of the stylesheet and the script, added to their links: a new site build is never shown with the
# browser's cached copy of the old ones
import hashlib  # noqa: E402
ASSET_V = hashlib.sha256(b"".join((ASSETS / n).read_bytes() for n in ("style.css", "mods.js", "icon.svg"))).hexdigest()[:10]
FOOTER = "Not affiliated with or endorsed by Tatem Games. Mods are made and licensed by their authors."


def esc(text):
    return html.escape(str(text if text is not None else ""), quote=True)


def web_url(url):
    """A link people gave, only when it is an http(s) address (else nothing is linked)."""
    url = (url or "").strip()
    return url if url.lower().startswith(("https://", "http://")) and not any(c.isspace() for c in url) else ""


def issue_form(site, template):
    return f"https://github.com/{site['repo']}/issues/new?template={template}"


# ---- the data ----

def read_releases(site, offline):
    """{tag: {"date", "downloads": {asset name: count}}} of the published releases, or None when unknown."""
    if offline:
        return None
    gh = common.GitHub(site["repo"], os.environ.get("GITHUB_TOKEN"))
    try:
        releases = gh.releases()
    except (common.GitHubError, urllib.error.URLError, OSError, ValueError) as e:
        print(f"note: no release data ({e}); listing every version, without download counts")
        return None
    return {r["tag_name"]: {"date": (r.get("published_at") or "")[:10],
                            "downloads": {a["name"]: a["download_count"] for a in r.get("assets", [])}}
            for r in releases if not r.get("draft")}


def build_mods(site, releases):
    """The mods as the site shows them: published versions only (when known), newest first."""
    mods = []
    for mod_id, entry in common.load_entries().items():
        versions = []
        for v in entry["versions"]:
            v = dict(v)
            v["downloads"] = None
            if releases is not None:
                release = releases.get(common.release_tag(mod_id, v["version"]))
                if not release or v["file"] not in release["downloads"]:
                    print(f"note: {mod_id} {v['version']} is not published yet: left out")
                    continue
                v["downloads"] = release["downloads"][v["file"]]
                v["date"] = release["date"] or v["date"]
            versions.append(v)
        if not versions:
            continue
        versions.sort(key=lambda v: common.version_key(v["version"]), reverse=True)
        description = entry.get("description") or versions[0].get("description", "")
        mods.append({
            "entry": entry, "id": mod_id, "name": entry["name"], "author": entry.get("author") or entry["owner"],
            "owner": entry["owner"], "games": entry["games"], "tags": entry.get("tags", []),
            "license": entry.get("license", ""), "homepage": web_url(entry.get("homepage")),
            "video": web_url(entry.get("video")), "description": description,
            "summary": entry.get("summary") or common.first_sentence(description),
            "screenshots": entry.get("screenshots", []), "thumbnail": entry.get("thumbnail", ""),
            "versions": versions, "latest": versions[0],
            "downloads": None if releases is None else sum(v["downloads"] or 0 for v in versions),
            "updated": versions[0]["date"], "added": entry.get("added", versions[-1]["date"]),
        })
    mods.sort(key=lambda m: m["name"].lower())
    mods.sort(key=lambda m: m["updated"], reverse=True)  # newest first, then by name
    return mods


def index_json(site, mods):
    """The data the game reads (schema 1, documented in README.md)."""
    base = site["base_url"]
    out = []
    for m in mods:
        folder = f"{base}mods/{m['id']}/"
        out.append({
            "id": m["id"], "name": m["name"], "author": m["author"], "owner": m["owner"],
            "summary": m["summary"], "description": m["description"], "games": m["games"], "tags": m["tags"],
            "license": m["license"], "homepage": m["homepage"] or None, "video": m["video"] or None,
            "page": folder,
            "thumbnail": f"{folder}{m['thumbnail']}" if m["thumbnail"] else None,
            "screenshots": [f"{folder}{s['file']}" for s in m["screenshots"]],
            "downloads": m["downloads"], "added": m["added"], "updated": m["updated"],
            "latest": m["latest"]["version"],
            "versions": [{
                "version": v["version"], "api": v["api"], "min_game_version": v["min_game_version"],
                "url": v["url"], "sha256": v["sha256"], "size": v["size"], "date": v["date"],
                "changes": v.get("changes", ""), "requires": v.get("requires", []),
                "optional": v.get("optional", []), "downloads": v["downloads"],
            } for v in m["versions"]],
        })
    return {"schema": 1, "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "site": base,
            "mods": out}


# ---- HTML pieces ----
# The look: a hunter's field terminal. The search is in the header of every page; the list opens at once, with the
# filters in a side column (chip rows on a phone); cards read like the game's species cards (small monospace data,
# hexagons like its hunt menu, scope corners when one is aimed at).

def icon(path, cls="i"):
    """A small line icon (24 x 24 grid, drawn with the text colour)."""
    return (f'<svg class="{cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{path}</svg>')


I_DOWNLOAD = icon('<path d="M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 20h14"/>')
I_SEARCH = icon('<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>')
I_BACK = icon('<path d="M19 12H5m0 0 6-6m-6 6 6 6"/>')
I_ARROW = icon('<path d="M5 12h14m0 0-6-6m6 6-6 6"/>')
I_BOOK = icon('<path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15H6.5A2.5 2.5 0 0 0 4 20.5zM4 20.5A2.5 2.5 0 0 0 6.5 23H20"/>')
I_PLUS = icon('<path d="M12 5v14M5 12h14"/>')
I_LINK = icon('<path d="M14 4h6v6m0-6-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>')
I_COPY = icon('<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>')
I_CHECK = icon('<path d="m5 12.5 4.5 4.5L19 7.5"/>')
I_STAR = icon('<path d="m12 3.5 2.6 5.3 5.9.9-4.3 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z"/>')
I_EDIT = icon('<path d="M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4"/>')
I_GITHUB = icon('<path d="M9 19c-4 1.3-4-2-6-2.5m12 5v-3.5c0-1 .1-1.4-.5-2 2.8-.3 5.5-1.4 5.5-6a4.6 4.6 0 0 0-1.3-3.2 4.2 4.2 0 0 0-.1-3.2s-1-.3-3.4 1.3a11.6 11.6 0 0 0-6 0C6.8 2.3 5.8 2.6 5.8 2.6a4.2 4.2 0 0 0-.1 3.2A4.6 4.6 0 0 0 4.4 9c0 4.6 2.7 5.7 5.5 6-.6.6-.6 1.2-.5 2V21"/>')
I_FILTER = icon('<path d="M4 6h16M7 12h10M10 18h4"/>')


def nice_date(iso):
    """2026-12-03 -> Dec 3, 2026 (the text as it is when it is not a date)."""
    try:
        d = datetime.strptime(str(iso)[:10], "%Y-%m-%d")
    except ValueError:
        return str(iso)
    return f"{d:%b} {d.day}, {d.year}"


def is_new(iso, days=21):
    try:
        d = datetime.strptime(str(iso)[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return (datetime.now(timezone.utc) - d).days <= days


def image_url(root, mod, picture):
    return f"{root}mods/{mod['id']}/{picture}"


def page(site, title, body, root, *, description="", image="", url="", body_class="", home=False):
    """A whole page. root: the relative way back to the site's top ("", "../", "../../"). On the home page the
    header's search filters the list as you type; elsewhere it is a form that opens the list with the search."""
    meta = [f'<meta name="description" content="{esc(description)}">'] if description else []
    if url:
        meta += [f'<meta property="og:title" content="{esc(title)}">', f'<meta property="og:url" content="{esc(url)}">',
                 '<meta property="og:type" content="website">',
                 f'<meta property="og:site_name" content="{esc(site["title"])}">',
                 '<meta name="twitter:card" content="summary_large_image">']
        if description:
            meta.append(f'<meta property="og:description" content="{esc(description)}">')
        if image:
            meta.append(f'<meta property="og:image" content="{esc(image)}">')
    full_title = title if title == site["title"] else f"{title} · {site['title']}"
    field = (f'{I_SEARCH}<input type="search" id="q" name="q" placeholder="Search mods" aria-label="Search mods" '
             f'autocomplete="off"{" form=filters" if home else ""}><kbd>/</kbd>')
    search = (f'<div class="hsearch" role="search">{field}</div>' if home else
              f'<form class="hsearch" role="search" action="{root}./" method="get">{field}</form>')
    rules = f"https://github.com/{site['repo']}/blob/main/SUBMITTING.md"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{esc(full_title)}</title>
{chr(10).join(meta)}
<meta name="color-scheme" content="dark light">
<meta name="theme-color" content="#0b0d0a" media="(prefers-color-scheme: dark)">
<meta name="theme-color" content="#f4f3ee" media="(prefers-color-scheme: light)">
<link rel="icon" href="{root}icon.svg" type="image/svg+xml">
<link rel="stylesheet" href="{root}style.css?v={ASSET_V}">
</head>
<body{f' class="{body_class}"' if body_class else ''}>
<a class="skip" href="#main">Skip to the content</a>
<header class="top"><div class="wrap top-in">
<a class="brand" href="{root}./" aria-label="{esc(site['title'])}, all mods"><span class="hexlogo"><img src="{root}icon.svg" alt="" width="20" height="20"></span><span class="brand-t"><small>Carnivores</small>Community Mods</span></a>
{search}
<nav class="nav"><a href="{esc(site['docs_url'])}">{I_BOOK}<span>Docs</span></a>
<a class="btn btn-primary btn-small" href="{root}submit/">{I_PLUS}<span>Submit</span></a></nav>
</div></header>
<main id="main">
{body}
</main>
<footer class="foot"><div class="wrap foot-in">
<p class="foot-l"><span class="hexlogo small"><img src="{root}icon.svg" alt="" width="14" height="14"></span>{esc(FOOTER)}</p>
<p class="foot-r"><a href="{root}submit/">Submit a mod</a><a href="{esc(rules)}">Rules</a><a href="{esc(site['docs_url'])}">Mod API docs</a><a href="https://github.com/{esc(site['repo'])}">GitHub</a></p>
</div></footer>
<script src="{root}mods.js?v={ASSET_V}" defer></script>
</body>
</html>
"""


def game_marks(site, mod):
    return "".join(f'<span class="gm g-{esc(g)}" title="{esc(site["games"].get(g, g))}">{esc(site["games"].get(g, g))}</span>'
                   for g in mod["games"])


def thumb(mod, root):
    if mod["thumbnail"]:
        return f'<img src="{esc(image_url(root, mod, mod["thumbnail"]))}" alt="" width="480" height="270" loading="lazy">'
    return f'<span class="ph" aria-hidden="true">{esc(mod["name"][:1].upper())}</span>'


def card(site, mod, i, featured=False):
    latest = mod["latest"]
    data = [("VER", esc(latest["version"])), ("GAME", f"{esc(latest['min_game_version'])}+"),
            ("SIZE", esc(common.human_size(latest["size"])))]
    if mod["downloads"] is not None:
        data.append(("DL", f"{mod['downloads']:,}"))
    data_html = "".join(f"<span><b>{k}</b>{v}</span>" for k, v in data)
    flag = (f'<span class="flag star">{I_STAR}Featured</span>' if featured else
            '<span class="flag">New</span>' if is_new(mod.get("added") or mod["updated"]) else "")
    picture = mod["screenshots"][0]["file"] if featured and mod["screenshots"] else None
    img = (f'<img src="{esc(image_url("", mod, picture))}" alt="" width="1280" height="720" loading="lazy">'
           if picture else thumb(mod, ""))
    return f"""<a class="card{' card-wide' if featured else ''}" href="mods/{esc(mod['id'])}/" data-id="{esc(mod['id'])}" style="--i:{min(i, 12)}">
<div class="thumb">{img}{flag}<span class="marks">{game_marks(site, mod)}</span></div>
<div class="card-body">
<h3>{esc(mod['name'])}</h3>
<p class="by">{esc(mod['author'])}</p>
<p class="sum">{esc(mod['summary'])}</p>
<p class="data">{data_html}</p>
</div>
</a>"""


def option_row(name, value, label, count, checked=False):
    return (f'<label class="opt"><input type="radio" name="{name}" value="{esc(value)}"{" checked" if checked else ""}>'
            f'<span class="opt-t">{esc(label)}</span><span class="opt-n">{count}</span></label>')


def featured_mod(site, mods):
    by_id = {m["id"]: m for m in mods}
    pick = by_id.get(site.get("featured") or "")
    return pick or next((m for m in mods if m["screenshots"]), None)


def index_page(site, mods):
    used_tags = [t for t in site["tags"] if any(t in m["tags"] for m in mods)]
    options = lambda pairs: "".join(f'<option value="{esc(k)}">{esc(v)}</option>' for k, v in pairs)  # noqa: E731
    versions = sorted(site["game_versions"], key=common.game_version_key, reverse=True)
    games = option_row("game", "", "All games", len(mods), True) + "".join(
        option_row("game", k, v, sum(k in m["games"] for m in mods)) for k, v in site["games"].items())
    kinds = option_row("tag", "", "Everything", len(mods), True) + "".join(
        option_row("tag", t, site["tags"][t], sum(t in m["tags"] for m in mods)) for t in used_tags)
    feature = featured_mod(site, mods) if len(mods) > 2 else None
    ordered = ([feature] if feature else []) + [m for m in mods if m is not feature]
    cards = "\n".join(card(site, m, i, featured=m is feature) for i, m in enumerate(ordered))
    empty = "" if mods else '<p class="none">No mods yet: be the first to <a href="submit/">submit one</a>.</p>'
    body = f"""<div class="wrap shell">
<aside class="side">
<form id="filters" class="filters" role="search" aria-label="Filter the mods">
<fieldset><legend>Game</legend><div class="opts">{games}</div></fieldset>
{f'<fieldset><legend>Kind</legend><div class="opts">{kinds}</div></fieldset>' if used_tags else ''}
<fieldset class="pick"><legend>Runs on</legend><select id="ver" name="ver" aria-label="Your game version"><option value="">Any game version</option>{options((v, f'Game {v}') for v in versions)}</select></fieldset>
<fieldset class="pick"><legend>Sort</legend><select id="sort" name="sort" aria-label="Sort"><option value="new">Newest first</option><option value="downloads">Most downloaded</option><option value="name">A to Z</option></select></fieldset>
</form>
<div class="side-card">
<p class="label">Made a mod?</p>
<p>Drop the zip into a short form: the site checks it and publishes it within minutes.</p>
<a class="btn btn-primary btn-small btn-block" href="submit/">{I_PLUS}Submit a mod</a>
<a class="side-link" href="{esc(site['docs_url'])}">{I_BOOK}Learn to make mods</a>
</div>
</aside>
<section class="list" aria-labelledby="list-h">
<div class="list-head"><h1 id="list-h">Mods</h1><p id="count" class="count">{len(mods)} {'mod' if len(mods) == 1 else 'mods'}</p>
<p class="tagline">for Carnivores: Dinosaur Hunter and Ice Age, made with the Mod API</p></div>
<div id="grid" class="grid">
{cards}
</div>
{empty}
<p id="none" class="none" hidden>No mod matches. <button type="button" id="clear">Show all mods</button></p>
</section>
</div>"""
    return page(site, site["title"], body, "", description=site["tagline"], url=site["base_url"], body_class="home",
                home=True)


def mod_link(site, mods_by_id, mod_id):
    if mod_id in mods_by_id:
        return f'<a href="../{esc(mod_id)}/">{esc(mods_by_id[mod_id]["name"])}</a>'
    return f'<code>{esc(mod_id)}</code> <span class="muted">(not on this site)</span>'


def giscus(site):
    g = site.get("giscus") or {}
    if not (g.get("repo") and g.get("repo_id") and g.get("category") and g.get("category_id")):
        return ""
    attrs = {"data-repo": g["repo"], "data-repo-id": g["repo_id"], "data-category": g["category"],
             "data-category-id": g["category_id"], "data-mapping": g.get("mapping", "pathname"), "data-strict": "1",
             "data-reactions-enabled": "1", "data-emit-metadata": "0", "data-input-position": "top",
             "data-theme": g.get("theme", "preferred_color_scheme"), "data-lang": g.get("lang", "en"),
             "data-loading": "lazy"}
    attr_text = " ".join(f'{k}="{esc(v)}"' for k, v in attrs.items())
    return (f'<script src="https://giscus.app/client.js" {attr_text} crossorigin="anonymous" async></script>')


def copy_button(text, label):
    return (f'<button type="button" class="copy" data-copy="{esc(text)}" aria-label="{esc(label)}" title="{esc(label)}">'
            f'{I_COPY}</button>')


def mod_page(site, mod, mods_by_id):
    latest, mid = mod["latest"], mod["id"]
    lic = site["licenses"].get(mod["license"])
    if lic and lic["url"]:
        license_html = f'<a href="{esc(lic["url"])}" rel="license">{esc(lic["label"])}</a>'
    elif lic:
        license_html = esc(lic["label"])
    else:
        license_html = esc(mod["license"] or "not given")
    shots = mod["screenshots"]
    main_shot = ""
    if shots:
        s = shots[0]
        main_shot = (f'<a class="stage" href="{esc(s["file"])}" data-i="0"><img src="{esc(s["file"])}" '
                     f'width="{int(s["width"])}" height="{int(s["height"])}" alt="Screenshot 1 of {esc(mod["name"])}"></a>')
    strip = ""
    if len(shots) > 1:
        strip = '<div class="strip">' + "".join(
            f'<a class="shot{" on" if i == 0 else ""}" href="{esc(s["file"])}" data-i="{i}"><img src="{esc(s["file"])}" '
            f'width="{int(s["width"])}" height="{int(s["height"])}" alt="Screenshot {i + 1} of {esc(mod["name"])}" '
            f'loading="lazy"></a>' for i, s in enumerate(shots)) + "</div>"
    gallery = f'<div class="gallery">{main_shot}{strip}</div>' if shots else '<div class="gallery empty"></div>'
    tags = game_marks(site, mod) + "".join(f'<span class="tag">{esc(site["tags"].get(t, t))}</span>' for t in mod["tags"])
    rows = [("Version", esc(latest["version"])), ("Needs game", f"{esc(latest['min_game_version'])} or newer"),
            ("Size", esc(common.human_size(latest["size"]))), ("Updated", esc(nice_date(mod["updated"]))),
            ("License", license_html)]
    if mod["downloads"] is not None:
        rows.append(("Downloads", f"{mod['downloads']:,}"))
    if latest.get("requires"):
        rows.append(("Requires", ", ".join(mod_link(site, mods_by_id, r) for r in latest["requires"])))
    if latest.get("optional"):
        rows.append(("Works with", ", ".join(mod_link(site, mods_by_id, r) for r in latest["optional"])))
    rows.append(("Id", f"<code>{esc(mid)}</code>{copy_button(mid, 'Copy the mod id')}"))
    rows.append(("Shared by", f'<a href="https://github.com/{esc(mod["owner"])}">{esc(mod["owner"])}</a>'))
    rows_html = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in rows)
    needs = [r for r in latest.get("requires", []) if r in mods_by_id]
    needs_html = (f'<p class="need">{I_LINK}<span>This mod needs '
                  f'{", ".join(mod_link(site, mods_by_id, r) for r in needs)}: install that too.</span></p>'
                  if needs else "")
    links = []
    if mod["video"]:
        links.append(f'<a class="btn btn-small" href="{esc(mod["video"])}" rel="nofollow noopener ugc">{I_LINK}Watch the video</a>')
    if mod["homepage"]:
        links.append(f'<a class="btn btn-small" href="{esc(mod["homepage"])}" rel="nofollow noopener ugc">{I_LINK}Homepage</a>')
    links_html = f'<p class="links">{"".join(links)}</p>' if links else ""
    size = common.human_size(latest["size"])
    versions = []
    for v in mod["versions"]:
        is_latest = v is latest
        changes = mdlite.render(v.get("changes", ""))
        versions.append(f"""<li class="ver{' is-latest' if is_latest else ''}">
<div class="ver-head"><span class="ver-n">{esc(v['version'])}</span>{'<span class="pill">Latest</span>' if is_latest else ''}
<span class="ver-meta">{esc(nice_date(v['date']))} · {esc(common.human_size(v['size']))} · game {esc(v['min_game_version'])}+</span>
<a class="btn btn-small" href="{esc(v['url'])}" aria-label="Download {esc(mod['name'])} {esc(v['version'])}">{I_DOWNLOAD}<span class="hide-s">Download</span></a></div>
<div class="ver-body">{changes}<p class="sha"><b>SHA256</b><code>{esc(v['sha256'])}</code>{copy_button(v['sha256'], 'Copy the checksum')}</p></div>
</li>""")
    comments = giscus(site)
    tabs = [("overview", "Overview"), ("install", "Install"), ("versions", f"Versions <span>{len(mod['versions'])}</span>")]
    if comments:
        tabs.append(("comments", "Comments"))
    tabs_html = "".join(f'<a class="tab" href="#{k}" role="tab" aria-controls="{k}">{label}</a>' for k, label in tabs)
    image = f"{site['base_url']}mods/{mid}/{mod['thumbnail']}" if mod["thumbnail"] else ""
    body = f"""<div class="wrap modpage">
<nav class="crumbs" aria-label="Where you are"><a href="../../">{I_BACK}Mods</a><span>/</span><span aria-current="page">{esc(mod['name'])}</span></nav>
<div class="mod-top">
{gallery}
<aside class="dossier">
<p class="tags">{tags}</p>
<h1>{esc(mod['name'])}</h1>
<p class="by">by {esc(mod['author'])}</p>
<p class="lede">{esc(mod['summary'])}</p>
<a class="btn btn-primary btn-big btn-block" href="{esc(latest['url'])}">{I_DOWNLOAD}Download {esc(latest['version'])}<small>{esc(size)}</small></a>
<dl class="sheet">{rows_html}</dl>
</aside>
<div class="content">
<div class="tabs" role="tablist" aria-label="About this mod">{tabs_html}</div>
<section class="panel" id="overview" role="tabpanel" aria-label="Overview">
<div class="description">{mdlite.render(mod['description'])}</div>
{links_html}
</section>
<section class="panel" id="install" role="tabpanel" aria-label="Install">
{needs_html}<div class="how-grid">
<div class="how" data-platform="pc"><h2><span class="hexi">PC</span>Windows, Linux</h2><ol>
<li>Unzip it into the <code>mods</code> folder next to the game, so that you get <code>mods/{esc(mid)}/</code>. The game's
<strong>MODS</strong> screen has <em>Open the mods folder</em>.</li>
<li>In <strong>MODS</strong>, press <em>Look again</em>.</li>
<li>Updating: delete the old <code>{esc(mid)}</code> folder first.</li>
</ol></div>
<div class="how" data-platform="android"><h2><span class="hexi">AND</span>Android</h2><ol>
<li>Tap the downloaded zip and open it with <em>Carnivores (Modded)</em>, or in <strong>MODS</strong>, <em>Installed</em>
tab, tap <em>Import mod (.zip)</em> and pick it.</li>
<li>Press <em>Apply</em>.</li>
</ol></div>
</div>
<p class="small-print">Needs game version {esc(latest['min_game_version'])} or newer. New to mods? <a href="{esc(site['docs_url'])}">The Mod API docs</a> explain the mods folder.</p>
</section>
<section class="panel" id="versions" role="tabpanel" aria-label="Versions">
<ol class="vers">
{chr(10).join(versions)}
</ol>
</section>
{f'<section class="panel" id="comments" role="tabpanel" aria-label="Comments">{comments}</section>' if comments else ''}
</div>
</div>
</div>
<div class="dl-bar"><div class="what"><strong>{esc(mod['name'])}</strong><span>{esc(latest['version'])} · {esc(size)}</span></div>
<a class="btn btn-primary" href="{esc(latest['url'])}">{I_DOWNLOAD}Download</a></div>"""
    return page(site, mod["name"], body, "../../", description=mod["summary"], image=image,
                url=f"{site['base_url']}mods/{mid}/", body_class="has-bar")


def account_wait(site):
    """The FAQ's line about new GitHub accounts (site.json auto_approve min_account_age_days)."""
    rules = site.get("auto_approve") or {}
    days = int(rules.get("min_account_age_days") or 0) if rules.get("enabled") else 0
    if not days:
        return ""
    age = "a day" if days == 1 else f"{days} days"
    return f" GitHub accounts newer than {age} wait until they are {age} old."


def submit_page(site):
    submit, edit = issue_form(site, "submit-mod.yml"), issue_form(site, "edit-mod-page.yml")
    rules = f"https://github.com/{site['repo']}/blob/main/SUBMITTING.md"
    validator = f"https://github.com/{site['repo']}/blob/main/tools/validate.py"
    faq = [
        ("Do I need a GitHub account?", "Yes, a free one: the form is a GitHub issue. Players do not need one to "
         "download."),
        ("How long until it is up?", "Minutes: the automatic checks answer in the issue, and a mod that passes every "
         "check is published right away." + account_wait(site)),
        ("Which files can a mod have?", "Lua scripts, JSON and text, pictures (PNG, JPG, TGA), sounds (WAV), models "
         "(3DN, glTF, Blender), animations (ANI) and CAT files, each checked the way the game reads it. No programs, "
         "no native code, no archives inside the zip, none of the game's own files."),
        ("Can I update my mod later?", "Yes: send the new zip with the same form. Only you (or a maintainer) can "
         "update it, and older versions stay downloadable."),
        ("Can a mod be removed?", "Yes, when its author asks or when it breaks the rules."),
    ]
    faq_html = "".join(f'<details class="faq"><summary>{esc(q)}</summary><p>{esc(a)}</p></details>' for q, a in faq)
    need = [("A working mod", f'with a <code>mod.json</code>: its <code>name</code>, <code>version</code>, '
             f'<code>description</code>, <code>games</code> and <code>api</code> (<a href="{esc(site["docs_url"])}">the '
             f'docs</a>).'),
            ("Its folder, zipped", "The folder's name is the mod's <strong>id</strong>: 2 to 40 characters, lower-case "
             "letters, digits, <code>-</code> and <code>_</code>."),
            ("Screenshots", "From the game, PNG or JPG, at least 320 x 180. The first one is the mod's picture."),
            ("A license", "CC0, CC BY 4.0, MIT or your own terms: what others may do with your mod.")]
    need_html = "".join(f'<li>{I_CHECK}<div><strong>{k}</strong><p>{v}</p></div></li>' for k, v in need)
    body = f"""<div class="wrap subpage">
<nav class="crumbs" aria-label="Where you are"><a href="../">{I_BACK}Mods</a><span>/</span><span aria-current="page">Submit a mod</span></nav>
<div class="sub-grid">
<div class="sub-main">
<h1>Submit a mod</h1>
<p class="lede">Share your mod for Carnivores: Dinosaur Hunter or Carnivores: Ice Age. A short form on GitHub, a free
GitHub account, and a few minutes.</p>
<ol class="steps">
<li><b>01</b><div><strong>Fill in the form</strong><p>Drag the zip into <em>Mod file</em> (up to 25 MB) or paste a
direct https link (up to 100 MB). Add screenshots, a description, tags and a license.</p></div></li>
<li><b>02</b><div><strong>Automatic checks</strong><p>Within minutes the site checks the zip and answers with a
checklist. Fix what it finds and edit the issue: saving runs the checks again.</p></div></li>
<li><b>03</b><div><strong>Published</strong><p>Every check passed? It goes up right away, and you get a comment
with the link to its page.</p></div></li>
</ol>
<h2>What you need</h2>
<ul class="needs">{need_html}</ul>
<h2>Updating</h2>
<p>Use the same <a href="{esc(submit)}">submit form</a> with the new zip: the same folder name (id), a newer
<code>version</code> (1.10 is newer than 1.9), and what changed. Empty fields keep what the page has. To change only
the page (description, screenshots, tags, links), use the <a href="{esc(edit)}">edit form</a>.</p>
<h2>Questions</h2>
{faq_html}
</div>
<aside class="sub-side">
<div class="dossier">
<p class="label">Ready?</p>
<a class="btn btn-primary btn-big btn-block" href="{esc(submit)}">{I_PLUS}Submit a mod</a>
<a class="btn btn-big btn-block" href="{esc(edit)}">{I_EDIT}Edit my mod page</a>
<p class="label">The rules</p>
<ul class="rules">
<li>Your own work, or work you may share; credit what you used.</li>
<li>No original game files, unchanged or renamed.</li>
<li>No programs, native code or archives inside the zip.</li>
<li>Nothing illegal, hateful or sexual; no ads, no tracking.</li>
<li>The maintainers may remove a mod at any time.</li>
</ul>
<p class="small-print"><a href="{esc(rules)}">All the rules</a> · <a href="{esc(validator)}">Check your zip first</a>
(<code>python tools/validate.py MyMod.zip</code>)</p>
</div>
</aside>
</div>
</div>"""
    return page(site, "Submit a mod", body, "../", description="How to share your mod on " + site["title"],
                url=f"{site['base_url']}submit/")


def not_found_page(site):
    root = urllib.parse.urlsplit(site["base_url"]).path  # absolute: a 404 can be at any depth
    body = (f'<div class="wrap subpage lost"><p class="label">404</p><h1>Lost in the jungle</h1>'
            f'<p class="lede">There is no page here.</p><p><a class="btn btn-primary" href="{esc(root)}">{I_BACK}All mods</a>'
            f'</p></div>')
    return page(site, "Page not found", body, root)


# ---- writing it all ----

def build(out, offline=False):
    site = common.load_site()
    releases = read_releases(site, offline)
    mods = build_mods(site, releases)
    mods_by_id = {m["id"]: m for m in mods}
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for name in ("style.css", "mods.js", "icon.svg"):
        shutil.copy(ASSETS / name, out / name)
    (out / ".nojekyll").write_text("")
    (out / "index.html").write_text(index_page(site, mods), "utf-8")
    (out / "404.html").write_text(not_found_page(site), "utf-8")
    (out / "submit").mkdir()
    (out / "submit" / "index.html").write_text(submit_page(site), "utf-8")
    for mod in mods:
        folder = out / "mods" / mod["id"]
        folder.mkdir(parents=True)
        source = common.MODS / mod["id"]
        for picture in [s["file"] for s in mod["screenshots"]] + ([mod["thumbnail"]] if mod["thumbnail"] else []):
            shutil.copy(source / picture, folder / picture)
        (folder / "index.html").write_text(mod_page(site, mod, mods_by_id), "utf-8")
    data = index_json(site, mods)
    (out / "index.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", "utf-8")
    print(f"Built {out}: {len(mods)} mods" + ("" if releases is None else ", with release data"))
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the mod site.")
    parser.add_argument("--out", default=str(common.ROOT / "_site"))
    parser.add_argument("--offline", action="store_true", help="do not ask GitHub for releases and downloads")
    args = parser.parse_args(argv)
    build(Path(args.out), args.offline)
    return 0


if __name__ == "__main__":
    sys.exit(main())
