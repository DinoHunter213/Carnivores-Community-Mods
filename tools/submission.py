#!/usr/bin/env python3
"""Turns a submission into a pull request for the maintainers to review.

A submission is an issue made with one of the two issue forms:
  - "Submit a mod" (label "submission"): a new mod, or a new version of one. The zip is checked (tools/validate.py),
    repacked and uploaded to a draft release; the entry and screenshots go into mods/<id>/ on a branch
    submission/<id>-<version>, and a pull request shows the maintainers the page as it will look, the checks and
    what is in the zip.
  - "Edit my mod page" (label "page-edit"): new description, summary, screenshots, tags, license or links for a mod
    already here. No release is touched; the branch is page-edit/<id>-<issue>.
The result of the checks is a comment on the issue. Editing the issue runs everything again.

In GitHub Actions (.github/workflows/submission.yml):

    python tools/submission.py --event "$GITHUB_EVENT_PATH"

Locally, to add a mod from a zip without GitHub (nothing is uploaded; the zip goes to --release-dir and must then be
uploaded by hand as the release asset its entry names):

    python tools/submission.py --local-zip MyMod.zip --owner LOGIN --no-github --release-dir DIR \
        [--screenshot PIC ...] [--tags creatures,weapons] [--license CC0-1.0] [--summary TEXT] \
        [--description-file FILE] [--changes TEXT]

To see how an issue's text is read:

    python tools/submission.py --parse-issue issue.md [--form edit]

Nothing from a submission is ever run: the zip is read as data, Lua files are only parsed (luac -p), pictures are
decoded and saved again by Pillow.
"""

import argparse
import io
import json
import os
import re
import subprocess
import sys
import time
import traceback
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import mdlite  # noqa: E402
import validate  # noqa: E402
from validate import Check, code  # noqa: E402

# The issue forms' field labels (the "### ..." headings GitHub writes into the issue) and our keys for them. They must
# match .github/ISSUE_TEMPLATE/submit-mod.yml and edit-mod-page.yml.
SUBMIT_FORM = {
    "Mod file": "file",
    "Description": "description",
    "Short summary": "summary",
    "Screenshots": "screenshots",
    "Tags": "tags",
    "License": "license",
    "Video": "video",
    "Homepage": "homepage",
    "What changed": "changes",
    "Rules": "rules",
}
EDIT_FORM = {
    "Mod id": "id",
    "Description": "description",
    "Short summary": "summary",
    "Screenshots": "screenshots",
    "Tags": "tags",
    "License": "license",
    "Video": "video",
    "Homepage": "homepage",
}
RULES = 3  # the checkboxes at the end of the submit form, all required

MAX_SCREENSHOTS = 8
MAX_PICTURE = 15 * 1024 * 1024
MAX_PIXELS = 40_000_000
SHOT_WIDTH, THUMB_SIZE = 1280, (480, 270)
SUMMARY_LIMIT, DESCRIPTION_LIMIT, CHANGES_LIMIT = 160, 20000, 5000
CLEAR = "none"  # typed into an optional field of the page form: remove it

BOT = "github-actions[bot]"
MARK_CHECKS = "<!-- carnivores-mods checks -->"
MARK_PR = re.compile(r"^<!-- carnivores-mods (.*?) -->")


def today():
    return datetime.now(timezone.utc).date().isoformat()


def md(text):
    """People's text inside our Markdown (a table cell, a line): no formatting, links or @mentions from it."""
    text = " ".join(str(text).split())
    text = re.sub(r"([\\`*_\[\]{}()<>#+!|~])", r"\\\1", text)
    return text.replace("@", "&#64;")


# ---- reading the issue ----

def parse_issue(body, form):
    """{key: text or None} from an issue made with a form: the text under each "### <label>" heading. GitHub writes
    "_No response_" for an empty field. Only the form's own labels start a field, so "### Features" inside a
    description stays part of it."""
    body = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    found = []
    for m in re.finditer(r"^###[ \t]+(.+?)[ \t]*$", body, re.M):
        key = form.get(m.group(1).strip())
        if key and key not in {k for k, _, _ in found}:
            found.append((key, m.start(), m.end()))
    values = {key: None for key in form.values()}
    for i, (key, _start, end) in enumerate(found):
        stop = found[i + 1][1] if i + 1 < len(found) else len(body)
        value = body[end:stop].strip()
        values[key] = None if value in ("", "_No response_") else value
    return values


def first_link(text):
    """The zip's link: a Markdown link GitHub made for a dragged file, or a pasted address."""
    m = re.search(r"\]\((\w+://[^\s)]+)\)", text) or re.search(r"href=\"(\w+://[^\"]+)\"", text) \
        or re.search(r"\w+://[^\s<>()\"']+", text)
    return (m.group(1) if m.groups() else m.group(0)) if m else None


def picture_links(text):
    """Every picture's address in the screenshot field, in order: <img src>, ![](...) and plain addresses."""
    links = []
    pattern = r"<img\b[^>]*?\bsrc=\"([^\"]+)\"|!\[[^\]]*\]\(([^)\s]+)\)|(?<![(\"])\b(https?://[^\s<>()\"']+)"
    for m in re.finditer(pattern, text or "", re.I):
        link = m.group(1) or m.group(2) or m.group(3)
        if link not in links:
            links.append(link)
    return links


def web_link(value, field, problems, allow_clear):
    """An optional http(s) link field: "" when empty, CLEAR to remove, else the link."""
    if not value:
        return ""
    value = value.strip()
    if allow_clear and value.lower() == CLEAR:
        return CLEAR
    if not re.fullmatch(r"https?://[^\s<>\"']{3,300}", value):
        problems.append(f"{field}: paste one full link starting with https://"
                        + (f" (or write {CLEAR} to remove it)" if allow_clear else "") + ".")
        return ""
    return value


def read_form(form, site, *, edit=False):
    """The form's fields, checked: (values, problems, notes)."""
    problems, notes, v = [], [], {}
    if not edit:
        link = first_link(form["file"] or "")
        if not link:
            problems.append("Mod file: drag the mod's .zip into this field (it then shows a link), or paste a "
                            "direct https link to the zip.")
        elif not link.startswith("https://"):
            problems.append(f"Mod file: {code(link)} is not an https link. Use an https link, or drag the zip in.")
            link = None
        v["file"] = link
        ticked = len(re.findall(r"^\s*[-*] \[[xX]\]", form["rules"] or "", re.M))
        if ticked < RULES:
            problems.append("Rules: tick all three boxes at the end of the form (edit the issue to do it).")
    description = (form["description"] or "").strip()
    if edit and description.lower() == CLEAR:
        description = CLEAR
    if len(description) > DESCRIPTION_LIMIT:
        problems.append(f"Description: {len(description)} characters; keep it under {DESCRIPTION_LIMIT}.")
    v["description"] = description
    summary = " ".join((form["summary"] or "").split())
    if edit and summary.lower() == CLEAR:
        summary = CLEAR
    if len(summary) > SUMMARY_LIMIT:
        problems.append(f"Short summary: {len(summary)} characters; keep it to one line under {SUMMARY_LIMIT}.")
    v["summary"] = summary
    shots = picture_links(form["screenshots"])
    if form["screenshots"] and not shots:
        problems.append("Screenshots: drag the pictures into the field (each shows as a link), or paste their "
                        "https links, one per line.")
    if len(shots) > MAX_SCREENSHOTS:
        notes.append(f"Screenshots: {len(shots)} pictures; the first {MAX_SCREENSHOTS} are used.")
        shots = shots[:MAX_SCREENSHOTS]
    bad = [s for s in shots if not s.startswith("https://")]
    if bad:
        problems.append(f"Screenshots: {code(bad[0])} is not an https link.")
    v["screenshots"] = shots
    labels = {label: tag for tag, label in site["tags"].items()}
    tags = []
    for label in (form["tags"] or "").split(","):
        label = label.strip()
        if not label or label == "None":
            continue
        if label in labels:
            tags.append(labels[label])
        else:
            notes.append(f"Tags: {code(label)} is not one of the site's tags and was left out.")
    v["tags"] = tags
    licenses = {lic["label"]: key for key, lic in site["licenses"].items()}
    license_label = (form["license"] or "").strip()
    if license_label in licenses:
        v["license"] = licenses[license_label]
    elif license_label or not edit:
        problems.append("License: pick one of the licenses in the list.")
        v["license"] = ""
    else:
        v["license"] = ""
    v["video"] = web_link(form["video"], "Video", problems, edit)
    v["homepage"] = web_link(form["homepage"], "Homepage", problems, edit)
    if not edit:
        changes = (form["changes"] or "").strip()
        if len(changes) > CHANGES_LIMIT:
            problems.append(f"What changed: {len(changes)} characters; keep it under {CHANGES_LIMIT}.")
        v["changes"] = changes
    return v, problems, notes


# ---- pictures ----

def process_pictures(blobs):
    """Screenshots as the site shows them: checked to be pictures, turned upright, at most 1280 px wide, saved again
    as JPEG (never the uploaded bytes, and no metadata), plus a 480 x 270 thumbnail of the first.
    Returns ([(file name, bytes, width, height)], thumbnail bytes or None, problems)."""
    from PIL import Image, ImageOps  # only needed here

    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    shots, problems, thumb = [], [], None
    for i, data in enumerate(blobs, 1):
        try:
            with Image.open(io.BytesIO(data)) as probe:
                probe.verify()
            picture = Image.open(io.BytesIO(data))
            kind = picture.format
            picture.load()
        except Image.DecompressionBombError:
            problems.append(f"Picture {i} is too big (over {MAX_PIXELS // 1_000_000} megapixels).")
            continue
        except Exception:  # anything Pillow cannot decode is not a picture we take
            problems.append(f"Picture {i} is not a picture (PNG, JPG, GIF or WebP).")
            continue
        if kind not in ("PNG", "JPEG", "GIF", "WEBP", "BMP"):
            problems.append(f"Picture {i} is a {kind} file: use PNG, JPG, GIF or WebP.")
            continue
        picture = ImageOps.exif_transpose(picture)
        if picture.width < 320 or picture.height < 180:
            problems.append(f"Picture {i} is {picture.width} x {picture.height} pixels: screenshots must be at least "
                            "320 x 180.")
            continue
        if picture.mode != "RGB":
            rgba = picture.convert("RGBA")
            picture = Image.new("RGB", rgba.size, (24, 22, 20))
            picture.paste(rgba, mask=rgba.getchannel("A"))
        if picture.width > SHOT_WIDTH:
            picture = picture.resize((SHOT_WIDTH, round(picture.height * SHOT_WIDTH / picture.width)),
                                     Image.Resampling.LANCZOS)
        out = io.BytesIO()
        picture.save(out, "JPEG", quality=85, optimize=True, progressive=True)
        shots.append((f"shot-{len(shots) + 1}.jpg", out.getvalue(), picture.width, picture.height))
        if thumb is None:
            small = ImageOps.fit(picture, THUMB_SIZE, Image.Resampling.LANCZOS)
            out = io.BytesIO()
            small.save(out, "JPEG", quality=80, optimize=True, progressive=True)
            thumb = out.getvalue()
    return shots, thumb, problems


def download_pictures(links):
    blobs, problems = [], []
    for i, link in enumerate(links, 1):
        try:
            blobs.append(common.download(link, MAX_PICTURE))
        except common.DownloadError as e:
            problems.append(f"Picture {i} ({code(link)}): {e}.")
    return blobs, problems


# ---- the registry entry ----

ENTRY_ORDER = ["id", "name", "author", "owner", "games", "summary", "description", "tags", "license", "homepage",
               "video", "screenshots", "thumbnail", "added", "versions"]


def ordered(entry):
    return {k: entry[k] for k in ENTRY_ORDER if k in entry} | {k: v for k, v in entry.items() if k not in ENTRY_ORDER}


def version_record(report, site, data, changes, issue=None, date=None):
    record = {
        "version": report.version,
        "date": date or today(),
        "api": report.api,
        "min_game_version": report.min_game_version,
        "games": report.games,
        "description": report.description or "",
        "requires": report.requires,
        "optional": report.optional,
        "file": common.asset_name(report.mod_id, report.version),
        "url": common.release_url(site["repo"], report.mod_id, report.version),
        "sha256": common.sha256(data),
        "size": len(data),
        "files": len(report.files),
        "changes": changes,
    }
    if issue:
        record["issue"] = issue
    return record


def apply_page(entry, v):
    """The page fields a form filled in; an empty field keeps what is there, "none" removes an optional one."""
    for key in ("description", "summary", "video", "homepage"):
        if v.get(key) == CLEAR:
            entry[key] = ""
        elif v.get(key):
            entry[key] = v[key]
    for key in ("tags", "license"):
        if v.get(key):
            entry[key] = v[key]


def new_entry(report, owner, date=None):
    return {"id": report.mod_id, "name": "", "author": "", "owner": owner, "games": [], "summary": "",
            "description": "", "tags": [], "license": "", "homepage": "", "video": "", "screenshots": [],
            "thumbnail": "", "added": date or today(), "versions": []}


def add_version(entry, report, record, owner):
    entry["name"] = report.name
    entry["author"] = report.author or entry.get("author") or owner
    entry["games"] = report.games
    entry["versions"] = sorted([record] + [r for r in entry["versions"] if r["version"] != record["version"]],
                               key=lambda r: common.version_key(r["version"]), reverse=True)


def write_mod_folder(entry, shots, thumb):
    """mods/<id>/: entry.json, and the screenshots when new ones came (the old ones go)."""
    folder = common.MODS / entry["id"]
    folder.mkdir(parents=True, exist_ok=True)
    if shots:
        for old in list(folder.glob("shot-*.jpg")) + list(folder.glob("thumb.jpg")):
            old.unlink()
        for name, data, _w, _h in shots:
            (folder / name).write_bytes(data)
        (folder / "thumb.jpg").write_bytes(thumb)
        entry["screenshots"] = [{"file": name, "width": w, "height": h} for name, _d, w, h in shots]
        entry["thumbnail"] = "thumb.jpg"
    common.write_json(folder / "entry.json", ordered(entry))
    return folder


def page_description(entry):
    return entry.get("description") or (entry["versions"][0].get("description", "") if entry["versions"] else "")


def page_summary(entry):
    return entry.get("summary") or common.first_sentence(page_description(entry))


# ---- what the maintainers see ----

def checklist(checks):
    """The checks as a Markdown checklist."""
    lines = []
    for c in checks:
        box = "[ ]" if c.status == "fail" else "[x]"
        label = {"fail": "", "warn": " (note)", "note": " (for the reviewer)", "ok": ""}[c.status]
        head = f"- {box} **{c.title}**{label}"
        if len(c.lines) == 1:
            lines.append(f"{head}: {c.lines[0]}")
        else:
            lines.append(head)
            lines += [f"  - {line}" for line in c.lines]
    return "\n".join(lines)


def file_changes(old, new):
    """Added, removed and changed files between two versions ({path: (size, sha256)})."""
    added = sorted(p for p in new if p not in old)
    removed = sorted(p for p in old if p not in new)
    changed = sorted(p for p in new if p in old and new[p][1] != old[p][1])
    return added, removed, changed


def page_preview(entry, site, raw_base, report=None, version=None):
    """The mod's page as Markdown + safe HTML, the way the site will show it."""
    games = ", ".join(site["games"].get(g, g) for g in entry["games"])
    lic = site["licenses"].get(entry["license"], {}).get("label", entry["license"] or "(none)")
    tags = ", ".join(site["tags"].get(t, t) for t in entry["tags"]) or "(none)"
    latest = entry["versions"][0]
    on_site = {p.name for p in common.MODS.iterdir() if p.is_dir()} if common.MODS.exists() else set()

    def mod_list(ids):
        return ", ".join(f"`{i}`" + ("" if i in on_site else " (not on this site)") for i in ids) or "(none)"

    rows = [
        ("Name", md(entry["name"])), ("Author", md(entry["author"])), ("Version", md(latest["version"])),
        ("Games", games), ("Needs game version", f"{latest['min_game_version']} or newer"
                           + (f" ({report.min_game_reason})" if report else f" (Mod API {latest['api']})")),
        ("License", lic), ("Tags", tags), ("Summary (on the card)", md(page_summary(entry))),
        ("Video", md(entry["video"]) or "(none)"), ("Homepage", md(entry["homepage"]) or "(none)"),
        ("Requires", mod_list(latest["requires"])), ("Uses when present", mod_list(latest["optional"])),
    ]
    out = ["| | |", "|---|---|"] + [f"| {k} | {v} |" for k, v in rows]
    out.append("")
    out.append("**Description**" + (" (from mod.json)" if not entry.get("description") else ""))
    out.append("")
    out.append("<blockquote>" + mdlite.no_mentions(mdlite.render(page_description(entry))) + "</blockquote>")
    out.append("")
    if entry["screenshots"]:
        out.append("**Screenshots** (the first is the card's picture)")
        out.append("")
        out.append(" ".join(f'<img src="{raw_base}/{s["file"]}" width="320" alt="Screenshot {i}">'
                            for i, s in enumerate(entry["screenshots"], 1)))
    else:
        out.append("**Screenshots**: none (the card shows a plain placeholder)")
    return "\n".join(out)


def review_body(kind, ctx):
    """The pull request's text: the maintainers' review screen."""
    entry, site = ctx["entry"], ctx["site"]
    meta = f"issue={ctx['issue']} id={entry['id']} kind={kind}" + (f" tag={ctx['tag']}" if ctx.get("tag") else "")
    out = [f"<!-- carnivores-mods {meta} -->"]
    who = f"@{ctx['uploader']}" + ("" if ctx["uploader"].lower() == entry["owner"].lower()
                                   else f" (the mod's owner is `{entry['owner']}`)")
    if kind == "submission":
        previous = ctx.get("previous")
        what = (f"**Update of {md(entry['name'])}: {md(previous['version'])} → {md(ctx['version'])}**" if previous
                else f"**New mod: {md(entry['name'])} {md(ctx['version'])}**")
    else:
        what = f"**Page edit of {md(entry['name'])}** (no new version)"
    out.append(f"{what}, from {who}. Closes #{ctx['issue']}.")
    out.append("")
    out.append("**Merge** this pull request to approve it" + (": the release is published and the page goes on "
               "the site." if kind == "submission" else ": the page changes on the site.")
               + " To ask for changes, comment or request changes in a review; the uploader edits the issue and "
               "this pull request is updated. **Close** it to reject.")
    out.append("")
    out.append("## The page")
    out.append("")
    out.append(page_preview(entry, site, ctx["raw_base"], ctx.get("report")))
    if kind == "page-edit":
        out.append("")
        out.append("## What this edit changes")
        out.append("")
        out += [f"- {line}" for line in ctx["changed"]]
    out.append("")
    out.append("## Automatic checks")
    out.append("")
    out.append(checklist(ctx["checks"]))
    report = ctx.get("report")
    if report:
        out.append("")
        out.append("## Files")
        out.append("")
        out.append(f"- {common.plural(len(report.files), 'file')}, {common.human_size(report.unpacked_size)} unpacked; the "
                   f"zip `{common.asset_name(entry['id'], ctx['version'])}` is {common.human_size(ctx['size'])}, "
                   f"sha256 `{ctx['sha256']}`" + (f" ([the draft release]({ctx['draft_url']}): download the zip "
                                                  "there to read its files)" if ctx.get("draft_url") else ""))
        out.append(f"- Lua files ({len(report.lua_files)}): " + (", ".join(code(p) for p in report.lua_files[:40])
                                                                  + (" ..." if len(report.lua_files) > 40 else "")
                                                                  or "none"))
        out.append(f"- Replaces game files ({len(report.replaced)}): "
                   + (", ".join(code(p) for p, _ in report.replaced[:40]) or "none"))
        out.append(f"- Unusual files ({len(report.unusual)}): " + (", ".join(code(p) for p in report.unusual[:40])
                                                                   or "none"))
        previous = ctx.get("previous")
        if previous:
            out.append("")
            out.append(f"## Changes since {md(previous['version'])}")
            out.append("")
            old = ctx.get("previous_files")
            if old is None:
                out.append("- The files of the previous version could not be read, so they are not compared.")
            else:
                new = {f.path: (f.size, f.sha256) for f in report.files}
                added, removed, changed = file_changes(old, new)
                if not (added or removed or changed):
                    out.append("- No file changed.")

                def listed(paths, show):
                    shown = ", ".join(show(p) for p in paths[:60])
                    return shown + (f" ... and {len(paths) - 60} more" if len(paths) > 60 else "")

                if added:
                    out.append(f"- Added ({len(added)}): " + listed(added, lambda p: f"{code(p)} "
                                                                f"({common.human_size(new[p][0])})"))
                if removed:
                    out.append(f"- Removed ({len(removed)}): " + listed(removed, code))
                if changed:
                    out.append(f"- Changed ({len(changed)}): " + listed(changed, lambda p: f"{code(p)} ("
                               f"{common.human_size(old[p][0])} → {common.human_size(new[p][0])})"))
            out.append("")
            out.append("**What changed, in the uploader's words:**")
            out.append("")
            out.append("<blockquote>" + (mdlite.no_mentions(mdlite.render(ctx["changes"])) or "(nothing written)")
                       + "</blockquote>")
        out.append("")
        out.append("<details><summary>All files</summary>\n")
        out += [f"- {code(f.path)} {common.human_size(f.size)}" for f in report.files[:1500]]
        out.append("\n</details>")
    body = "\n".join(out)
    return body if len(body) < 60000 else body[:59000] + "\n\n(cut: too long for a pull request)\n</details>"


def checks_comment(checks, result):
    """The comment on the issue: the checklist, then what happens next."""
    out = [MARK_CHECKS]
    if result.get("pr"):
        out.append("## Checks passed")
        out.append("")
        out.append(checklist(checks))
        out.append("")
        out.append(f"It is now waiting for a maintainer's review in #{result['pr']}. You get a comment here when it "
                   "is decided. To change something before then, edit this issue: the checks run again and the "
                   "review is updated.")
    else:
        out.append("## Something to fix")
        out.append("")
        out.append(checklist(checks))
        out.append("")
        out.append("Fix the points without a tick, then **edit this issue** (the **...** menu of its first post, "
                   "Edit) and save it: saving runs the checks again. You can drag in a new zip there, or paste a new "
                   "link.")
    return "\n".join(out)


# ---- GitHub ----

def marker(pr):
    m = MARK_PR.match(pr.get("body") or "")
    return dict(part.split("=", 1) for part in m.group(1).split() if "=" in part) if m else {}


def can_write(gh, login):
    """A maintainer: someone who may push to the repo."""
    try:
        answer = gh.api("GET", f"/collaborators/{login}/permission")
    except common.GitHubError:
        return False
    return answer.get("permission") in ("admin", "write") or answer.get("role_name") in ("admin", "maintain", "write")


def post_comment(gh, number, body):
    """One comment of the checks per issue, updated on every run."""
    for comment in gh.paginate(f"/issues/{number}/comments"):
        if comment["user"]["login"] == BOT and comment["body"].startswith(MARK_CHECKS):
            gh.api("PATCH", f"/issues/comments/{comment['id']}", {"body": body})
            return
    gh.api("POST", f"/issues/{number}/comments", {"body": body})


def git(*args):
    return subprocess.run(["git", *args], cwd=common.ROOT, check=True, capture_output=True, text=True).stdout.strip()


def push_branch(branch, message, base):
    """Commits mods/ onto a branch made from the default branch and force-pushes it (only this branch)."""
    if not re.fullmatch(r"(submission|page-edit)/[A-Za-z0-9_.-]+", branch):
        raise ValueError(f"unexpected branch name {branch}")
    git("config", "user.name", BOT)
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    git("checkout", "-B", branch, f"origin/{base}")
    git("add", "-A", "--", "mods")
    git("commit", "-m", message)
    git("push", "--force", "origin", f"HEAD:refs/heads/{branch}")
    return git("rev-parse", "HEAD")


def drop_pr(gh, pr, reason):
    """Closes a pull request of ours that a newer run replaced, with its branch and its draft release."""
    gh.api("POST", f"/issues/{pr['number']}/comments", {"body": reason})
    gh.api("PATCH", f"/pulls/{pr['number']}", {"state": "closed"})
    try:
        gh.api("DELETE", f"/git/refs/heads/{pr['head']['ref']}")
    except common.GitHubError:
        pass
    tag = marker(pr).get("tag")
    if tag:
        delete_draft(gh, tag)


def delete_draft(gh, tag):
    release = common.find_release(gh.releases(), tag)
    if release and release["draft"]:
        gh.api("DELETE", f"/releases/{release['id']}")


def put_draft(gh, tag, title, notes, name, data, base):
    """The zip as the asset of a draft release (replaced when the issue is edited). Published only by publish.py
    after the pull request is merged."""
    release = common.find_release(gh.releases(), tag)
    if release and not release["draft"]:
        raise ValueError(f"release {tag} is already published")
    notes = f"{notes}\n\n{common.release_marker(tag)}"
    if release:
        gh.api("PATCH", f"/releases/{release['id']}", {"name": title, "body": notes})
        for asset in release.get("assets", []):
            gh.api("DELETE", f"/releases/assets/{asset['id']}")
    else:
        release = gh.api("POST", "/releases", {"tag_name": tag, "target_commitish": base, "name": title,
                                              "body": notes, "draft": True, "make_latest": "false"})
    asset = gh.upload_asset(release, name, data)
    if asset.get("size") != len(data):
        raise ValueError("the uploaded zip has the wrong size")
    return release


def run_event(event_path):
    event = common.read_json(event_path)
    issue = event.get("issue") or {}
    labels = {label["name"] for label in issue.get("labels", [])}
    if issue.get("pull_request") or issue.get("state") != "open":
        print("Not an open issue: nothing to do.")
        return 0
    kind = "submission" if "submission" in labels else "page-edit" if "page-edit" in labels else None
    if not kind:
        print("Neither a submission nor a page edit: nothing to do.")
        return 0
    site = common.load_site()
    gh = common.GitHub(site["repo"], os.environ["GITHUB_TOKEN"])
    base = (event.get("repository") or {}).get("default_branch", "main")
    try:
        checks, result = (handle_submission if kind == "submission" else handle_page_edit)(gh, site, issue, base)
    except Exception:
        traceback.print_exc()
        post_comment(gh, issue["number"], MARK_CHECKS + "\n## The checks could not finish\n\nSomething went wrong on "
                     "the site's side (the maintainers can see it in the Actions log). Edit this issue later to try "
                     "again.")
        return 1
    if not result.get("pr"):
        mine, _ = our_prs(gh, issue["number"], None)
        for pr in mine:  # an earlier edit of this issue passed, but the issue now says something else
            drop_pr(gh, pr, f"Closed: the latest edit of #{issue['number']} did not pass the checks.")
    post_comment(gh, issue["number"], checks_comment(checks, result))
    print(checks_comment(checks, result))
    if result.get("pr") and auto_approve(site):
        approve(gh, site, issue["number"], result, base)
    return 0


# ---- publishing without a review (site.json "auto_approve") ----

def auto_approve(site):
    return bool((site.get("auto_approve") or {}).get("enabled"))


def account_checks(gh, site, login):
    """Who uploads, when uploads go out without a person looking at them: a GitHub account old enough (throwaway
    accounts made to spam or to plant something wait), and not too many uploads a day. Maintainers are not limited."""
    rules = site.get("auto_approve") or {}
    if not rules.get("enabled") or can_write(gh, login):
        return []
    checks, now = [], datetime.now(timezone.utc)
    days = int(rules.get("min_account_age_days") or 0)
    if days:
        try:
            created = datetime.fromisoformat(gh.request("GET", f"/users/{login}")["created_at"].replace("Z", "+00:00"))
        except (common.GitHubError, KeyError, TypeError, ValueError):
            created = None
        if created is None:
            checks.append(Check("fail", "The account is old enough", [
                "GitHub did not answer about your account just now. Edit this issue later to run the checks again."]))
        elif now < created + timedelta(days=days):
            ready = created + timedelta(days=days)
            checks.append(Check("fail", "The account is old enough", [
                f"Uploads here go out without a person looking at them, so GitHub accounts newer than "
                f"{common.plural(days, 'day')} "
                f"cannot submit yet. Edit this issue on or after {ready:%Y-%m-%d} (UTC) to run the checks again."]))
        else:
            checks.append(Check("ok", "The account is old enough", [f"Older than {common.plural(days, 'day')}."]))
    limit = int(rules.get("max_submissions_per_day") or 0)
    if limit:
        since = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        query = urllib.parse.urlencode({"q": f"repo:{gh.repo} is:issue author:{login} created:>={since}", "per_page": 1})
        try:
            count = gh.request("GET", f"/search/issues?{query}")["total_count"]
        except (common.GitHubError, KeyError, TypeError):
            count = 0  # the search is only a brake on floods: it does not stop an upload when GitHub is slow
        if count > limit:
            checks.append(Check("fail", "Not too many uploads today", [
                f"{count} issues from you in the last 24 hours; the limit is {limit}. Edit this issue tomorrow to run "
                "the checks again."]))
    return checks


def approved_text(site, kind, mod_id):
    page = f"{site['base_url']}mods/{mod_id}/"
    if kind == "submission":
        return (f"Approved: thank you! It is published on its page, {page}, in a few minutes (the release goes out "
                "first, then the site is rebuilt).")
    return f"Approved: the page {page} changes in a few minutes."


def approve(gh, site, issue_number, result, base):
    """Merges the pull request of an upload that passed every check, closes the issue and starts Publish. (A merge
    made with the workflow's own token starts no workflow by itself; a dispatch does. Publish then rebuilds the site.)
    When GitHub refuses the merge (main still asks for a review), the pull request simply waits for a maintainer."""
    number = result["pr"]
    pr = gh.api("GET", f"/pulls/{number}")
    for _ in range(10):  # GitHub works out whether it can be merged a moment after the push
        if pr.get("mergeable") is not None:
            break
        time.sleep(3)
        pr = gh.api("GET", f"/pulls/{number}")
    try:
        gh.api("PUT", f"/pulls/{number}/merge", {"merge_method": "merge"})
    except common.GitHubError as e:
        print(f"::warning::#{number} was not merged automatically: {e}")
        gh.api("POST", f"/issues/{issue_number}/comments", {"body": (
            f"The checks passed, but it could not be published automatically just now: it waits in #{number}.")})
        return False
    gh.api("POST", f"/issues/{issue_number}/comments", {"body": approved_text(site, result["kind"], result["id"])})
    gh.api("PATCH", f"/issues/{issue_number}", {"state": "closed", "state_reason": "completed"})
    try:
        gh.api("DELETE", f"/git/refs/heads/{pr['head']['ref']}")
    except common.GitHubError:
        pass  # already gone (the repo setting deletes merged branches)
    gh.api("POST", "/actions/workflows/publish.yml/dispatches", {"ref": base})
    return True


def our_prs(gh, issue_number, mod_id):
    """(the open pull requests made for this issue, the ones for the same mod from another issue)"""
    mine, others = [], []
    for pr in gh.paginate("/pulls?state=open"):
        meta = marker(pr)
        if not meta or pr["user"]["login"] != BOT:
            continue
        if meta.get("issue") == str(issue_number):
            mine.append(pr)
        elif meta.get("id") == mod_id:
            others.append(pr)
    return mine, others


def open_or_update_pr(gh, issue_number, mine, branch, title, body, base):
    same = next((pr for pr in mine if pr["head"]["ref"] == branch), None)
    if same:
        gh.api("PATCH", f"/pulls/{same['number']}", {"title": title, "body": body})
        number = same["number"]
    else:
        number = gh.api("POST", "/pulls", {"title": title, "head": branch, "base": base, "body": body})["number"]
    for pr in mine:
        if pr["number"] != number:
            drop_pr(gh, pr, f"Replaced by #{number} after #{issue_number} was edited.")
    return number


def handle_submission(gh, site, issue, base):
    number, uploader = issue["number"], issue["user"]["login"]
    form = parse_issue(issue.get("body"), SUBMIT_FORM)
    v, problems, notes = read_form(form, site)
    checks = [Check("fail" if problems else ("warn" if notes else "ok"), "The form is filled in",
                    problems + notes or ["All fields read."])]
    checks += account_checks(gh, site, uploader)

    def give_up():
        return checks, {}

    if not v["file"] or any(c.status == "fail" for c in checks[1:]):
        return give_up()
    try:
        data = common.download(v["file"], validate.MAX_DOWNLOAD)
    except common.DownloadError as e:
        checks.append(Check("fail", "The zip downloads", [f"{e}. If you pasted a link, it must download the zip "
                                                          "itself (Dropbox: end it with ?dl=1)."]))
        return give_up()
    if data[:200].lstrip().lower().startswith((b"<!doctype", b"<html")):
        checks.append(Check("fail", "The zip downloads", [
            "The link gives a web page, not the zip. Paste a link that downloads the zip itself (Dropbox: end it "
            "with ?dl=1; Google Drive and Mega do not give one), or drag the zip into the field."]))
        return give_up()
    checks.append(Check("ok", "The zip downloads", [common.human_size(len(data))]))

    report = validate.validate(data, site=site, have_description=bool(v["description"]))
    checks += report.checks
    entry = previous = None
    if report.ok:
        path = common.MODS / report.mod_id / "entry.json"
        entry = common.read_json(path) if path.exists() else None
        mine, others = our_prs(gh, number, report.mod_id)
        if entry:
            previous = entry["versions"][0]
            if uploader.lower() == entry["owner"].lower():
                checks.append(Check("ok", "The id is yours", [f"An update of {code(report.mod_id)} by its owner."]))
            elif can_write(gh, uploader):
                checks.append(Check("ok", "The id is yours", [f"An update of {code(report.mod_id)} by a maintainer "
                                                              f"(the owner is {code(entry['owner'])})."]))
            else:
                checks.append(Check("fail", "The id is yours", [
                    f"The id {code(report.mod_id)} is taken by another mod on the site. If this is a different mod, "
                    "rename its folder (that is its id) and zip it again. If you took over that mod, ask the "
                    "maintainers in a new issue."]))
            if not common.newer(report.version, previous["version"]):
                checks.append(Check("fail", "The version is newer", [
                    f"Version {code(report.version)} is not newer than {code(previous['version'])}, the latest on the "
                    "site. Raise \"version\" in mod.json and zip the mod again."]))
            else:
                checks.append(Check("ok", "The version is newer", [f"{code(previous['version'])} → "
                                                                   f"{code(report.version)}"]))
        else:
            checks.append(Check("ok", "The id is free", [f"{code(report.mod_id)} is a new mod on the site."]))
        tag = common.release_tag(report.mod_id, report.version)
        if any(r["tag_name"] == tag and not r["draft"] for r in gh.releases()):
            checks.append(Check("fail", "The version is new", [
                f"Version {code(report.version)} of {code(report.mod_id)} is already published, and a published "
                "version never changes. Raise \"version\" in mod.json and zip the mod again."]))
        if others:
            checks.append(Check("fail", "No other upload of this mod is waiting", [
                f"{code(report.mod_id)} is already waiting for review in #{others[0]['number']}. Wait for that "
                "decision, or edit the issue that pull request came from."]))
    if v["screenshots"] and all(c.status != "fail" for c in checks):
        blobs, picture_problems = download_pictures(v["screenshots"])
        shots, thumb, more = process_pictures(blobs)
        picture_problems += more
        checks.append(Check("fail" if picture_problems else "ok", "Screenshots",
                            picture_problems or [f"{common.plural(len(shots), 'picture')}, saved again for the site"]))
    else:
        shots, thumb = [], None
    if any(c.status == "fail" for c in checks):
        return give_up()

    # passed: the release draft, the branch, the pull request
    packed = validate.repack(report, data)
    tag = common.release_tag(report.mod_id, report.version)
    entry = entry or new_entry(report, uploader)
    record = version_record(report, site, packed, v["changes"], issue=number)
    add_version(entry, report, record, uploader)
    apply_page(entry, v)
    notes_text = f"{report.name} {report.version} by {report.author or uploader}.\n\n" + (
        mdlite.no_mentions(v["changes"]) or "") + f"\n\nSubmitted in #{number}."
    draft = put_draft(gh, tag, f"{report.name} {report.version}", notes_text, record["file"], packed, base)
    write_mod_folder(entry, shots, thumb)
    branch = f"submission/{report.mod_id}-{report.version}"
    verb = "Update" if previous else "Add"
    sha = push_branch(branch, f"{verb} {report.mod_id} {report.version} (#{number})", base)
    previous_files = None
    if previous:
        try:
            previous_files = validate.zip_listing(common.download(previous["url"], validate.MAX_DOWNLOAD))
        except (common.DownloadError, ValueError, OSError):
            previous_files = None
    ctx = {"entry": entry, "site": site, "issue": number, "uploader": uploader, "tag": tag,
           "version": report.version, "report": report, "checks": checks, "previous": previous,
           "previous_files": previous_files, "changes": v["changes"], "size": len(packed),
           "draft_url": draft.get("html_url"),
           "sha256": record["sha256"], "raw_base": f"https://raw.githubusercontent.com/{site['repo']}/{sha}/mods/"
                                                   f"{report.mod_id}"}
    title = f"{verb} {report.name} {report.version}"
    mine, _ = our_prs(gh, number, report.mod_id)
    pr = open_or_update_pr(gh, number, mine, branch, title, review_body("submission", ctx), base)
    return checks, {"pr": pr, "kind": "submission", "id": report.mod_id}


def handle_page_edit(gh, site, issue, base):
    number, uploader = issue["number"], issue["user"]["login"]
    form = parse_issue(issue.get("body"), EDIT_FORM)
    v, problems, notes = read_form(form, site, edit=True)
    raw_id = (form["id"] or "").strip()
    m = re.search(r"/mods/([^/\s]+)/?", raw_id)  # the page's address pasted instead of the id
    mod_id = (m.group(1) if m else raw_id).strip("` ").lower()
    path = common.MODS / mod_id / "entry.json"
    if not common.ID_RE.match(mod_id) or not path.exists():
        problems.insert(0, f"Mod id: there is no mod {code(mod_id or '(empty)')} on the site. The id is in the "
                           "address of the mod's page: .../mods/<id>/")
    checks = [Check("fail" if problems else ("warn" if notes else "ok"), "The form is filled in",
                    problems + notes or ["All fields read."])]
    if problems:
        return checks, {}
    entry = common.read_json(path)
    if uploader.lower() == entry["owner"].lower():
        checks.append(Check("ok", "It is your mod", ["You are its owner."]))
    elif can_write(gh, uploader):
        checks.append(Check("ok", "It is your mod", [f"A maintainer's edit (the owner is {code(entry['owner'])})."]))
    else:
        checks.append(Check("fail", "It is your mod", [
            f"Only the mod's owner ({code(entry['owner'])}) or a maintainer can edit its page. If the mod is yours "
            "now, ask the maintainers in a new issue."]))
        return checks, {}
    before = json.loads(json.dumps(entry))
    apply_page(entry, v)
    shots, thumb = [], None
    if v["screenshots"]:
        blobs, picture_problems = download_pictures(v["screenshots"])
        shots, thumb, more = process_pictures(blobs)
        picture_problems += more
        checks.append(Check("fail" if picture_problems else "ok", "Screenshots",
                            picture_problems or [f"{common.plural(len(shots), 'picture')}, saved again for the site"]))
        if picture_problems:
            return checks, {}
    def shown(key, value):
        if key == "tags":
            value = ", ".join(site["tags"].get(t, t) for t in value or [])
        elif key == "license":
            value = site["licenses"].get(value, {}).get("label", value)
        return md(value) if value else "(none)"

    changed = []
    for key, label in (("summary", "Short summary"), ("tags", "Tags"), ("license", "License"), ("video", "Video"),
                       ("homepage", "Homepage")):
        if before.get(key) != entry.get(key):
            changed.append(f"{label}: {shown(key, before.get(key))} → {shown(key, entry.get(key))}")
    if before.get("description") != entry.get("description"):
        changed.append("Description: new text (shown above)" if entry["description"]
                       else "Description: back to mod.json's")
    if shots:
        changed.append(f"Screenshots: {common.plural(len(shots), 'new picture')} replace the "
                       f"{common.plural(len(before.get('screenshots') or []), 'old one')}")
    if not changed:
        checks.append(Check("fail", "Something changes", ["The form changes nothing on the page: fill in at least "
                                                          "one field with something new."]))
        return checks, {}
    write_mod_folder(entry, shots, thumb)
    branch = f"page-edit/{mod_id}-{number}"
    sha = push_branch(branch, f"Edit the page of {mod_id} (#{number})", base)
    ctx = {"entry": entry, "site": site, "issue": number, "uploader": uploader, "checks": checks,
           "changed": changed, "raw_base": f"https://raw.githubusercontent.com/{site['repo']}/{sha}/mods/{mod_id}"}
    mine, _ = our_prs(gh, number, mod_id)
    pr = open_or_update_pr(gh, number, mine, branch, f"Edit the page of {entry['name']}",
                           review_body("page-edit", ctx), base)
    return checks, {"pr": pr, "kind": "page-edit", "id": mod_id}


# ---- local mode ----

def run_local(args):
    site = common.load_site()
    source = Path(args.local_zip).read_bytes()
    description = Path(args.description_file).read_text("utf-8").strip() if args.description_file else ""
    report = validate.validate(source, site=site, have_description=bool(description))
    validate.print_report(report)
    if not report.ok:
        return 1
    path = common.MODS / report.mod_id / "entry.json"
    entry = common.read_json(path) if path.exists() else None
    if entry and not common.newer(report.version, entry["versions"][0]["version"]):
        print(f"\nVersion {report.version} is not newer than {entry['versions'][0]['version']}, the latest here.")
        return 1
    shots, thumb, problems = process_pictures([Path(p).read_bytes() for p in args.screenshot])
    if problems:
        print("\n".join(problems))
        return 1
    if not entry and not args.license:
        print("\nA new mod needs --license (an id from site.json).")
        return 1
    tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags else []
    unknown = [t for t in tags + ([args.license] if args.license else [])
               if t not in site["tags"] and t not in site["licenses"]]
    if unknown:
        print(f"Unknown tag or license: {', '.join(unknown)} (see site.json)")
        return 1
    packed = validate.repack(report, source)
    out = Path(args.release_dir) / common.release_tag(report.mod_id, report.version) / common.asset_name(
        report.mod_id, report.version)                  # one folder per release: the zips share their name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(packed)
    entry = entry or new_entry(report, args.owner, args.date)
    record = version_record(report, site, packed, args.changes or "", date=args.date)
    add_version(entry, report, record, args.owner)
    apply_page(entry, {"description": description, "summary": args.summary or "", "tags": tags,
                       "license": args.license or "", "video": args.video or "", "homepage": args.homepage or ""})
    folder = write_mod_folder(entry, shots, thumb)
    print(f"\nWrote {folder.relative_to(common.ROOT)}/entry.json"
          + (f" and {common.plural(len(shots), 'screenshot')}" if shots else "") + f"; the zip: {out} "
          f"({common.human_size(len(packed))}, sha256 {record['sha256']}).")
    print(f"Upload it as release {common.release_tag(report.mod_id, report.version)}, asset {record['file']}.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check a mod submission and turn it into a pull request.")
    parser.add_argument("--event", help="GitHub Actions: the event file ($GITHUB_EVENT_PATH)")
    parser.add_argument("--parse-issue", metavar="FILE", help="print how an issue's text is read")
    parser.add_argument("--form", choices=("submit", "edit"), default="submit", help="with --parse-issue")
    parser.add_argument("--local-zip", metavar="ZIP", help="add a mod from a zip, without GitHub")
    parser.add_argument("--owner", help="local: the GitHub login that owns the mod")
    parser.add_argument("--no-github", action="store_true", help="local: required with --local-zip")
    parser.add_argument("--release-dir", help="local: where the repacked zip goes")
    parser.add_argument("--screenshot", action="append", default=[], help="local: a screenshot (repeat)")
    parser.add_argument("--tags", help="local: tag ids, comma-separated")
    parser.add_argument("--license", help="local: a license id from site.json")
    parser.add_argument("--summary", help="local: the card's one line")
    parser.add_argument("--description-file", help="local: the page's description (Markdown)")
    parser.add_argument("--video", help="local: a video link")
    parser.add_argument("--homepage", help="local: a homepage link")
    parser.add_argument("--changes", help="local: what changed in this version")
    parser.add_argument("--date", help="local: the version's date (YYYY-MM-DD), default today")
    args = parser.parse_args(argv)
    if args.event:
        return run_event(args.event)
    if args.parse_issue:
        form = SUBMIT_FORM if args.form == "submit" else EDIT_FORM
        parsed = parse_issue(Path(args.parse_issue).read_text("utf-8"), form)
        values, problems, notes = read_form(parsed, common.load_site(), edit=args.form == "edit")
        print(json.dumps({"fields": parsed, "values": values, "problems": problems, "notes": notes}, indent=2))
        return 1 if problems else 0
    if args.local_zip:
        if not (args.no_github and args.owner and args.release_dir):
            parser.error("--local-zip needs --owner, --release-dir and --no-github")
        return run_local(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
