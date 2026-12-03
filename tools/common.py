"""Shared helpers of the mod site tools: paths, site.json, lenient JSON, version numbers, names, sizes, and two small
HTTP clients (downloads of untrusted links, and the GitHub API).

Standard library only.
"""

import hashlib
import json
import os
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # the repo
MODS = ROOT / "mods"  # the registry: mods/<id>/entry.json and its pictures

ID_RE = re.compile(r"^[a-z0-9_-]{2,40}$")
VERSION_RE = re.compile(r"^\d{1,6}(\.\d{1,6}){0,3}(-[0-9A-Za-z][0-9A-Za-z.]{0,19})?$")
RESERVED_IDS = {"console"}  # the game's own console counts as a mod with this id

USER_AGENT = "Carnivores-Community-Mods-bot (+https://github.com/DinoHunter213/Carnivores-Community-Mods)"


# ---- site.json ----

def load_site():
    """site.json, plus the repo and the site address (both can come from the GitHub Actions environment)."""
    site = json.loads((ROOT / "site.json").read_text("utf-8"))
    site["repo"] = os.environ.get("GITHUB_REPOSITORY") or site["repo"]
    if not site.get("base_url"):
        owner, name = site["repo"].split("/")
        site["base_url"] = f"https://{owner.lower()}.github.io/{name}/"
    if not site["base_url"].endswith("/"):
        site["base_url"] += "/"
    return site


def max_api(site):
    return max(int(k) for k in site["api_versions"])


def release_tag(mod_id, version):
    """One release per mod version: its tag."""
    return f"{mod_id}-v{version}"


def release_marker(tag):
    """A hidden line in a draft release's notes. GitHub forgets the tag of a draft until the tag exists (the draft shows
    "untagged-..."), so a draft is found by this line instead."""
    return f"<!-- carnivores-mods tag={tag} -->"


def find_release(releases, tag, file=None, sha256=None):
    """The release of one mod version: by its tag once published, a draft by its marker line, or (with file and sha256)
    a draft whose zip is exactly that one, for a draft without the line."""
    for r in releases:
        if r["tag_name"] == tag or (r["draft"] and release_marker(tag) in (r.get("body") or "")):
            return r
    if file and sha256:
        for r in releases:
            if r["draft"] and any(a["name"] == file and a.get("digest") == f"sha256:{sha256}" for a in r["assets"]):
                return r
    return None


def asset_name(mod_id, version):
    """The zip of one mod version, as a release asset: always <id>.zip (the version's tag keeps its URL unique). The
    same name in every version keeps the mod's id the same in the game when a player updates it. (Change only here:
    entries keep the URL they were given.)"""
    return f"{mod_id}.zip"


def release_url(repo, mod_id, version):
    return f"https://github.com/{repo}/releases/download/{release_tag(mod_id, version)}/{asset_name(mod_id, version)}"


# ---- JSON as the game reads it ----

def _strip_comments(text):
    """Removes // and /* */ comments outside strings, keeping the line breaks (so error lines stay right)."""
    out, i, n, in_string = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_string = False
            i += 1
        elif c == '"':
            in_string = True
            out.append(c)
            i += 1
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                raise ValueError("a /* comment is not closed with */")
            out.append("\n" * text.count("\n", i, end))
            i = end + 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _strip_trailing_commas(text):
    """Removes a comma followed (after white space) by ] or }, outside strings."""
    out, i, n, in_string = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_string = False
        elif c == '"':
            in_string = True
            out.append(c)
        elif c == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j >= n or text[j] not in "]}":
                out.append(c)
        else:
            out.append(c)
        i += 1
    return "".join(out)


def _no_constants(name):
    raise ValueError(f"{name} is not allowed in JSON")


def loads_lenient(text):
    """JSON with // and /* */ comments and trailing commas, like the game's mod loader (rapidjson) accepts.
    Raises ValueError (json.JSONDecodeError has .lineno) on bad JSON."""
    return json.loads(_strip_trailing_commas(_strip_comments(text)), parse_constant=_no_constants)


# ---- versions ----

def valid_version(v):
    return isinstance(v, str) and bool(VERSION_RE.match(v))


def version_key(v):
    """Sort key: numbers compared part by part (1.10 > 1.9, 1.0 == 1.0.0); 1.2-beta comes before 1.2."""
    main, _, pre = v.partition("-")
    nums = [int(p) for p in main.split(".")]
    nums += [0] * (4 - len(nums))
    pre_parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split(".")) if pre else ()
    return (tuple(nums), 0 if pre else 1, pre_parts)


def newer(a, b):
    """Version a is newer than version b."""
    return version_key(a) > version_key(b)


def game_version_key(v):
    return tuple(int(p) for p in v.split("."))


# ---- names and text ----

def slug(text):
    """A mod id made from a name: "Raptor Pack!" -> "raptor_pack"."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")[:40].strip("_")


def plural(n, word, words=None):
    """ "1 file", "2 files"."""
    return f"{n} {word if n == 1 else (words or word + 's')}"


def human_size(n):
    if n < 1024:
        return f"{n} bytes"
    for unit in ("KB", "MB", "GB"):
        n /= 1024
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if n < 100 else f"{n:.0f} {unit}"
    return f"{n:.0f} GB"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def first_sentence(text, limit=160):
    """The card's one line: the first sentence of a (Markdown) text, at most `limit` characters."""
    plain = re.sub(r"<[^>]*>", " ", text)  # HTML tags (an image GitHub put in)
    plain = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", plain)  # images
    plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", plain)  # links: their text
    plain = re.sub(r"^\s*(#+|[-*+]|\d+\.)\s+", "", plain, flags=re.M)  # headings, list marks
    plain = re.sub(r"[*_`]+", "", plain)
    plain = " ".join(plain.split())
    match = re.search(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", plain)
    sentence = plain[: match.start()] if match else plain
    if len(sentence) > limit:
        cut = sentence[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:")
        sentence = cut + "…"
    return sentence


def read_json(path):
    return json.loads(Path(path).read_text("utf-8"))


def write_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def load_entries():
    """Every mods/<id>/entry.json, by id."""
    entries = {}
    for path in sorted(MODS.glob("*/entry.json")):
        entries[path.parent.name] = read_json(path)
    return entries


# ---- downloads of links people paste (untrusted) ----

class DownloadError(Exception):
    """A download failed; the message says why in plain words."""


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise DownloadError("the link sends the download on to an address that is not https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_HttpsOnlyRedirects())


def download(url, limit, timeout=60):
    """The bytes behind an https link, at most `limit` bytes (no token or cookie is ever sent)."""
    if urllib.parse.urlsplit(url).scheme != "https":
        raise DownloadError("only https links can be used")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with _opener.open(request, timeout=timeout) as response:
            length = response.headers.get("Content-Length")
            if length and length.isdigit() and int(length) > limit:
                raise DownloadError(f"the file is {human_size(int(length))}; the limit is {human_size(limit)}")
            chunks, total = [], 0
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                total += len(block)
                if total > limit:
                    raise DownloadError(f"the file is bigger than the limit of {human_size(limit)}")
                chunks.append(block)
            return b"".join(chunks)
    except DownloadError:
        raise
    except urllib.error.HTTPError as e:
        hint = {404: "not found", 403: "access denied", 410: "gone"}.get(e.code, "an error")
        raise DownloadError(f"the link answered {e.code} ({hint}): check that it is public and still works") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        raise DownloadError(f"the link could not be downloaded ({reason})") from None


# ---- the GitHub API ----

class GitHubError(Exception):
    def __init__(self, status, message):
        super().__init__(f"GitHub API {status}: {message}")
        self.status = status


class GitHub:
    """A small GitHub REST client for one repo. The token goes only to api.github.com and uploads.github.com, and is
    never sent on to the addresses GitHub redirects downloads to."""

    def __init__(self, repo, token=None):
        self.repo = repo
        self.token = token

    def request(self, method, path, data=None, *, raw=None, content_type=None, accept="application/vnd.github+json",
                base="https://api.github.com"):
        url = path if path.startswith("https://") else f"{base}{path}"
        if not url.startswith(("https://api.github.com/", "https://uploads.github.com/")):
            raise ValueError(f"not a GitHub API address: {url}")
        body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
        request = urllib.request.Request(url, data=body, method=method)
        request.add_header("Accept", accept)
        request.add_header("User-Agent", USER_AGENT)
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if body is not None:
            request.add_header("Content-Type", content_type or "application/json")
        if self.token:
            request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                content = response.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:500]
            raise GitHubError(e.code, f"{method} {path}: {detail}") from None
        if accept == "application/octet-stream":
            return content
        return json.loads(content) if content else None

    def api(self, method, path, data=None):
        """A call on this repo: path relative to /repos/<owner>/<repo>."""
        return self.request(method, f"/repos/{self.repo}{path}", data)

    def paginate(self, path):
        sep = "&" if "?" in path else "?"
        page = 1
        while True:
            items = self.api("GET", f"{path}{sep}per_page=100&page={page}")
            if not items:
                return
            yield from items
            if len(items) < 100:
                return
            page += 1

    def releases(self):
        """Every release, drafts included when the token may push."""
        return list(self.paginate("/releases"))

    def download_asset(self, asset_id):
        return self.request("GET", f"/repos/{self.repo}/releases/assets/{asset_id}", accept="application/octet-stream")

    def upload_asset(self, release, name, data, content_type="application/zip"):
        url = release["upload_url"].split("{", 1)[0] + "?" + urllib.parse.urlencode({"name": name})
        return self.request("POST", url, raw=data, content_type=content_type)
