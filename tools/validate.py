#!/usr/bin/env python3
"""Checks a mod zip before it goes on the site, and repacks it.

The rules follow the game's own (docs/modding/mods.md of the Mod API: "Where mods live" and "mod.json"): a mod is a
folder with mod.json (and usually main.lua), zipped either with mod.json at the zip's top or inside the one folder
that holds the whole mod. On top of that the site refuses programs, native code, archives inside the zip, Lua that
does not parse, unchanged files of the games, and zips that are unsafe to unpack.

Run it on a zip before you submit:

    python tools/validate.py MyMod.zip                # the checks
    python tools/validate.py MyMod.zip --repack out/  # and the zip the site would publish

Lua files are parsed with luac 5.4 when one is installed (luac5.4 or luac, or the LUAC environment variable); else
that check is skipped with a note. Nothing from the zip is ever run.

As a module: validate(path_or_bytes) -> Report, repack(report, path_or_bytes) -> bytes.
"""

import argparse
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import formats  # noqa: E402

# ---- limits ----
MAX_DOWNLOAD = 100 * 1024 * 1024  # the zip itself (a link); attachments GitHub takes are 25 MB at most
MAX_UNPACKED = 300 * 1024 * 1024  # all files unpacked
MAX_FILES = 5000
MAX_RATIO = 200  # unpacked : packed, for a whole zip over 50 MB unpacked or a single file over 10 MB (zip bombs)
MIN_TYPE_CHECK = 4  # bytes needed to tell a file's type by its content

# ---- file types ----
# Refused by name: programs, native code, installers, scripts of the system, and archives (a zip inside the zip
# would hide its files from these checks).
REFUSED_EXTENSIONS = {
    ".exe": "a Windows program", ".dll": "native code (a Windows library)", ".so": "native code (a Linux library)",
    ".dylib": "native code (a macOS library)", ".apk": "an Android app", ".xapk": "an Android app",
    ".apks": "an Android app", ".aab": "an Android app", ".jar": "a Java program", ".class": "Java code",
    ".dex": "Android code", ".msi": "an installer", ".msix": "an installer", ".appx": "an installer",
    ".bat": "a Windows script", ".cmd": "a Windows script", ".ps1": "a PowerShell script", ".vbs": "a Windows script",
    ".vbe": "a Windows script", ".wsf": "a Windows script", ".hta": "a Windows script", ".sh": "a shell script",
    ".command": "a macOS script", ".com": "a DOS program", ".scr": "a Windows program", ".pif": "a Windows program",
    ".cpl": "a Windows program", ".lnk": "a Windows shortcut", ".reg": "a Windows registry file",
    ".appimage": "a Linux program", ".deb": "a Linux package", ".rpm": "a Linux package", ".run": "a Linux installer",
    ".luac": "compiled Lua",
    ".zip": "an archive", ".rar": "an archive", ".7z": "an archive", ".tar": "an archive", ".gz": "an archive",
    ".tgz": "an archive", ".bz2": "an archive", ".xz": "an archive", ".zst": "an archive", ".cab": "an archive",
}

# Refused by content, whatever the file is called: the first bytes of programs, native code and archives.
SIGNATURES = [
    (b"\x7fELF", "a Linux program or native library (ELF)"),
    (b"\xfe\xed\xfa\xce", "a macOS program or library (Mach-O)"),
    (b"\xfe\xed\xfa\xcf", "a macOS program or library (Mach-O)"),
    (b"\xce\xfa\xed\xfe", "a macOS program or library (Mach-O)"),
    (b"\xcf\xfa\xed\xfe", "a macOS program or library (Mach-O)"),
    (b"\xca\xfe\xba\xbe", "a macOS program or Java code"),
    (b"dex\n", "Android code (DEX)"),
    (b"PK\x03\x04", "an archive (zip, apk or jar)"),
    (b"PK\x05\x06", "an archive (zip)"),
    (b"Rar!\x1a\x07", "an archive (RAR)"),
    (b"7z\xbc\xaf\x27\x1c", "an archive (7z)"),
    (b"\x1f\x8b", "an archive (gzip)"),
    (b"\xfd7zXZ\x00", "an archive (xz)"),
    (b"BZh", "an archive (bzip2)"),
    (b"\x28\xb5\x2f\xfd", None),  # zstd: Blender saves .blend files this way, so only refused as a .zst name
    (b"MSCF", "an archive (cab)"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "an installer or Office file (OLE)"),
    (b"\x1bLua", "compiled Lua (bytecode)"),
    (b"MZ", "a Windows program or library"),
]

# What the site publishes: the file types it can check completely (tools/formats.py reads the game's own formats the
# way the game does), scripts and text. Nobody reviews an upload before it goes out, so every other type is refused.
CHECKED_TYPES = {
    ".cat": lambda data: formats.check_cat(data)[0], ".3dn": lambda data: formats.check_3dn(data)[0],
    ".ani": lambda data: formats.check_ani(data)[0], ".tga": formats.check_tga,
    ".png": lambda data: formats.check_picture(data, "PNG"), ".jpg": lambda data: formats.check_picture(data, "JPEG"),
    ".jpeg": lambda data: formats.check_picture(data, "JPEG"), ".wav": formats.check_wav, ".glb": formats.check_glb,
    ".blend": formats.check_blend,
}
TEXT_TYPES = {".lua", ".json", ".gltf", ".txt", ".md", ".vsh", ".fsh"}  # UTF-8 text (Lua parsed, JSON read)
KNOWN_TYPES = set(CHECKED_TYPES) | TEXT_TYPES | {".bin"}  # .bin only next to a .gltf

# Dropped when repacking: what operating systems and git leave in folders.
JUNK_FOLDERS = {"__MACOSX", ".git"}
JUNK_FILES = {".ds_store", "thumbs.db", "desktop.ini"}
# Beside the mod's one folder, these do not count as "something else" (the game ignores them there too).
IGNORED_BESIDE = {"README.txt", "README.md"}

# Features that need a newer game than the mod's "api" says.
FEATURE_VERSIONS = [({".glb", ".gltf"}, "2.4.0", "glTF models")]

GAMEFILES_PATH = Path(__file__).resolve().parent / "gamefiles.json"


def code(text):
    """A file name or value as inline code, safe in Markdown and plain text."""
    text = str(text).replace("`", "'").replace("\n", " ").replace("\r", " ")
    return f"`{text[:200]}`"


class Check:
    """One line of the checklist. status: ok, fail, warn (passed, with something to know) or note."""

    def __init__(self, status, title, lines=None):
        self.status = status
        self.title = title
        self.lines = list(lines or [])

    def to_dict(self):
        return {"status": self.status, "title": self.title, "lines": self.lines}


class ModFile:
    def __init__(self, path, member, size, digest, head):
        self.path = path  # inside the mod's folder, "/"-separated
        self.member = member  # the entry in the uploaded zip
        self.size = size
        self.sha256 = digest
        self.head = head  # the first bytes

    @property
    def ext(self):
        return posixpath.splitext(self.path)[1].lower()


class Report:
    def __init__(self):
        self.checks = []
        self.mod_id = None
        self.root = None  # the mod's folder inside the zip, "" or "a/b/"
        self.manifest = {}
        self.name = self.version = self.author = self.description = None
        self.games = ["dinohunter"]
        self.api = 1
        self.requires, self.optional = [], []
        self.main = None  # the script it starts, or None for a mod without a script
        self.min_game_version = None
        self.min_game_reason = ""
        self.files = []  # ModFile, the ones that are packed
        self.unpacked_size = 0
        self.dropped = []  # junk left out
        self.left_out = []  # files beside the mod's folder
        self.lua_files = []
        self.replaced = []  # (path, game file path): own files named like a game file
        self.unusual = []  # paths of types a mod does not usually have

    @property
    def ok(self):
        return bool(self.checks) and all(c.status != "fail" for c in self.checks)

    def add(self, status, title, lines=None):
        self.checks.append(Check(status, title, lines))

    def summary(self):
        return {
            "ok": self.ok, "id": self.mod_id, "name": self.name, "version": self.version, "author": self.author,
            "games": self.games, "api": self.api, "min_game_version": self.min_game_version,
            "requires": self.requires, "optional": self.optional, "files": len(self.files),
            "unpacked_size": self.unpacked_size, "lua_files": self.lua_files,
            "replaced_game_files": [p for p, _ in self.replaced], "unusual_files": self.unusual,
            "checks": [c.to_dict() for c in self.checks],
        }


# ---- the game files ----

_gamefiles = None


def gamefiles():
    """(by sha256, by lower-case file name) of the games' original files."""
    global _gamefiles
    if _gamefiles is None:
        by_hash, by_name = {}, {}
        if GAMEFILES_PATH.exists():
            for f in json.loads(GAMEFILES_PATH.read_text("utf-8"))["files"]:
                by_hash.setdefault(f["sha256"], f)
                by_name.setdefault(posixpath.basename(f["path"]).lower(), f)
        _gamefiles = (by_hash, by_name)
    return _gamefiles


# ---- luac ----

def find_luac():
    """A luac of Lua 5.4 (the game's), or None."""
    for name in (os.environ.get("LUAC"), "luac5.4", "luac"):
        path = name and shutil.which(name)
        if not path:
            continue
        try:
            out = subprocess.run([path, "-v"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            continue
        if "5.4" in (out.stdout + out.stderr):
            return path
    return None


def lua_error(luac, source, name):
    """None when the Lua source parses, else the error. luac -p only parses: nothing is run."""
    try:
        out = subprocess.run([luac, "-p", "-"], input=source, capture_output=True, timeout=30)
    except subprocess.TimeoutExpired:
        return "parsing took too long"
    if out.returncode == 0:
        return None
    message = out.stderr.decode("utf-8", "replace").strip().splitlines()
    message = message[0] if message else "syntax error"
    message = re.sub(r"^[^:]*luac[^:]*:\s*", "", message)  # "luac5.4: stdin:3: ..." -> "stdin:3: ..."
    message = re.sub(r"^stdin:(\d+):\s*", r"line \1: ", message)
    return message


# ---- reading the zip ----

def _is_junk(parts):
    if any(p in JUNK_FOLDERS for p in parts[:-1]):
        return True
    last = parts[-1]
    return last.lower() in JUNK_FILES or last.startswith("._") or last in JUNK_FOLDERS


def _content_type(head, ext):
    """What a file's first bytes say it is, when that is something a mod may not hold."""
    if ext == ".lua" and head.startswith(b"\x1bLua"):
        return "compiled Lua (bytecode)"
    for magic, what in SIGNATURES:
        if what and head.startswith(magic):
            return what
    if head.startswith(b"#!") and ext != ".lua":
        return "a script for the system (it starts with #!)"
    return None


def _find_root(paths, report):
    """The mod's folder inside the zip ("" = the top), the way the game finds it, also through folders that only wrap
    it (a zip of a folder of a folder). None when there is no mod or more than one."""
    prefix = ""
    while True:
        files, dirs = set(), set()
        for p in paths:
            if not p.startswith(prefix):
                continue
            rest = p[len(prefix):].split("/")
            (dirs if len(rest) > 1 else files).add(rest[0])
        if "mod.json" in files or "main.lua" in files:
            return prefix
        others = {f for f in files if f not in IGNORED_BESIDE and not f.startswith(".")}
        folders = {d for d in dirs if not d.startswith(".")}
        if len(folders) == 1 and not others:
            prefix += folders.pop() + "/"
            continue
        break
    # mod.json files further down: one mod (its folder sits beside other things), or several
    roots = sorted({posixpath.dirname(p) + "/" for p in paths
                    if p.startswith(prefix) and posixpath.basename(p) == "mod.json"})
    tops = [r for r in roots if not any(r != o and r.startswith(o) for o in roots)]
    if len(tops) == 1:
        return tops[0]
    if len(tops) > 1:
        shown = ", ".join(code(t) for t in tops[:6]) + (" ..." if len(tops) > 6 else "")
        report.add("fail", "It holds one mod", [
            f"This zip holds {len(tops)} mods ({shown}). One mod per submission: zip each mod's own folder and "
            "submit each one by itself."])
    else:
        report.add("fail", "It holds one mod", [
            "There is no mod.json in this zip. Every mod here needs one, at the zip's top or in the mod's folder, "
            "with at least its name, version and description (see the Mod API docs, \"mod.json\")."])
    return None


def _mod_id(report, manifest_name):
    """The id: the mod's folder name in the zip, else made from its name."""
    folder = report.root.rstrip("/").rsplit("/", 1)[-1] if report.root else ""
    if folder:
        source = f"the name of the mod's folder, {code(folder)}"
        # a GitHub download of a repo: "mymod-main", "mymod-1.2.0"
        stripped = re.sub(r"-(main|master)$", "", folder)
        if report.version:
            stripped = re.sub(r"-v?" + re.escape(report.version) + r"$", "", stripped)
        mod_id = stripped
    else:
        source = "the mod's name (the zip has no folder for it)"
        mod_id = common.slug(manifest_name or "")
    problems = []
    if not common.ID_RE.match(mod_id):
        suggestion = common.slug(mod_id)
        if folder:
            problems.append(
                f"The id comes from {source}. An id is 2 to 40 characters: lower-case letters a-z, digits, - and _. "
                f"Rename the folder (for example to {code(suggestion or 'my_mod')}) and zip it again. Other mods "
                "list this id in their \"requires\".")
        else:
            problems.append(
                f"The id comes from {source}, which gives no usable id. Put the mod's files in a folder named like "
                f"its id (2 to 40 characters: a-z, 0-9, - and _), and zip that folder.")
    elif mod_id in common.RESERVED_IDS:
        problems.append(f"{code(mod_id)} is a name the game uses itself: name the mod's folder differently.")
    report.add("fail" if problems else "ok", "The id is usable",
               problems or [f"{code(mod_id)} (from {source})"])
    report.mod_id = mod_id if not problems else None


def _check_manifest(report, text, site, have_description):
    title = "mod.json is complete"
    if text is None:
        names = [f.path for f in report.files if "/" not in f.path]
        hint = next((n for n in names if n.lower().startswith("mod") and ".json" in n.lower()), None)
        line = "There is no mod.json in the mod's folder."
        if hint:
            line += f" There is {code(hint)}: the game reads only a file named exactly mod.json, so rename it."
        else:
            line += " Add one with at least its name, version and description."
        report.add("fail", title, [line])
        return None
    problems, notes = [], []
    if text.startswith(b"\xef\xbb\xbf"):
        report.add("fail", title, [
            "mod.json starts with a byte order mark (BOM), which the game cannot read. Save it as \"UTF-8\" "
            "(not \"UTF-8 with BOM\") and zip the mod again."])
        return None
    try:
        manifest = common.loads_lenient(text.decode("utf-8"))
    except UnicodeDecodeError:
        report.add("fail", title, ["mod.json is not UTF-8 text. Save it as UTF-8 and zip the mod again."])
        return None
    except ValueError as e:
        where = f" (line {e.lineno})" if hasattr(e, "lineno") else ""
        report.add("fail", title, [f"mod.json is not valid JSON{where}: {getattr(e, 'msg', e)}. "
                                   "Fix it (a missing comma or quote is the usual cause) and zip the mod again."])
        return None
    if not isinstance(manifest, dict):
        report.add("fail", title, ["mod.json must be one JSON object: { \"name\": ..., \"version\": ... }."])
        return None

    def text_field(key, required, limit):
        value = manifest.get(key)
        if value is None:
            if required:
                problems.append(f"\"{key}\" is missing: add it.")
            return None
        if not isinstance(value, str) or not value.strip():
            problems.append(f"\"{key}\" must be text in quotes, like \"{key}\": \"...\" (the game reads only text "
                            "there).")
            return None
        value = value.strip()
        if len(value) > limit:
            problems.append(f"\"{key}\" is {len(value)} characters long; keep it under {limit}.")
        return value

    report.name = text_field("name", True, 80)
    report.version = text_field("version", True, 32)
    if report.version is not None and not common.valid_version(report.version):
        problems.append(f"\"version\" is {code(report.version)}: use numbers with dots, like \"1.0\" or \"2.3.1\" "
                        "(\"1.0-beta\" works too). The site compares versions part by part.")
        report.version = None
    report.author = text_field("author", False, 80)
    report.description = text_field("description", not have_description, 2000)
    if report.description is None and have_description and "description" not in manifest:
        notes.append("mod.json has no \"description\": the game's Mods screen shows it, so add one next time.")

    games = manifest.get("games", None)
    if games is None:
        notes.append("No \"games\" in mod.json: it is a Dinosaur Hunter mod (add \"games\": [\"dinohunter\", "
                     "\"iceage\"] if it runs in both).")
        report.games = ["dinohunter"]
    else:
        names = [games] if isinstance(games, str) else games if isinstance(games, list) else None
        if names is None or not all(isinstance(g, str) for g in names) or not names:
            problems.append("\"games\" must be a list like [\"dinohunter\"], [\"iceage\"] or [\"dinohunter\", "
                            "\"iceage\"].")
        else:
            known = list(site["games"])
            wrong = [g for g in names if g.lower() not in known]
            if wrong:
                problems.append(f"\"games\" names {', '.join(code(g) for g in wrong)}: the games are "
                                f"{' and '.join(code(k) for k in known)}.")
            report.games = [k for k in known if k in {g.lower() for g in names}] or ["dinohunter"]

    api = manifest.get("api", 1)
    top = common.max_api(site)
    if isinstance(api, bool) or not isinstance(api, int):
        problems.append(f"\"api\" must be a whole number from 1 to {top} (the lowest Mod API version it needs).")
    elif not 1 <= api <= top:
        problems.append(f"\"api\" is {api}; the newest Mod API version is {top} (game {site['api_versions'][str(top)]})."
                        " Use the lowest version whose functions the mod uses.")
    else:
        report.api = api

    for key in ("requires", "optional"):
        value = manifest.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            problems.append(f"\"{key}\" must be a list of mod ids, like [\"uilib\"].")
            continue
        setattr(report, key, [v.strip() for v in value])

    main = manifest.get("main", None)
    paths = {f.path for f in report.files}
    if main is not None:
        if not isinstance(main, str) or not main.strip() or main.startswith("/") or ".." in main.split("/"):
            problems.append("\"main\" must be the name of a Lua file inside the mod, like \"main.lua\".")
        elif main not in paths:
            problems.append(f"\"main\" names {code(main)}, which is not in the mod: add the file or fix the name.")
        else:
            report.main = main
    elif "main.lua" in paths:
        report.main = "main.lua"
    else:
        hint = next((p for p in paths if "/" not in p and p.lower().startswith("main") and ".lua" in p.lower()), None)
        if hint:
            problems.append(f"There is {code(hint)} but no main.lua: the game runs only a file named exactly "
                            "main.lua, so rename it.")

    if len(report.files) == 1:
        problems.append("The mod holds only mod.json: its main.lua (or other files) is missing.")
    if report.name and report.version:
        lines = problems or [f"{code(report.name)} version {code(report.version)}"
                             + (f" by {code(report.author)}" if report.author else "")]
    else:
        lines = problems
    report.add("fail" if problems else ("warn" if notes else "ok"), title, lines + notes)
    report.manifest = manifest
    return manifest


def validate(source, *, site=None, have_description=False, luac="auto"):
    """Checks a mod zip (a path or the bytes). have_description: the page gives its own description, so mod.json
    may go without one. luac: a path, None (skip), or "auto" (look for one)."""
    site = site or common.load_site()
    report = Report()
    try:
        if isinstance(source, (bytes, bytearray)):
            packed_size = len(source)
            archive = zipfile.ZipFile(io.BytesIO(source))
        else:
            packed_size = os.path.getsize(source)
            archive = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, OSError, ValueError):
        report.add("fail", "The zip opens", [
            "This is not a zip file, or it is damaged. Pack the mod as a .zip (on Windows: right-click the mod's "
            "folder, Send to, Compressed (zipped) folder) and upload that."])
        return report
    with archive:
        _validate(report, archive, packed_size, site, have_description, luac)
    return report


def _validate(report, archive, packed_size, site, have_description, luac):
    infos = archive.infolist()
    unsafe, members = [], {}
    if len(infos) > MAX_FILES:
        report.add("fail", "The zip opens", [f"The zip holds {len(infos)} entries; the limit is {MAX_FILES}."])
        return
    for info in infos:
        raw = info.filename
        name = raw.replace("\\", "/")
        if any(ord(ch) < 32 for ch in name):
            unsafe.append(f"{code(name)} has control characters in its name.")
            continue
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
            unsafe.append(f"{code(raw)} is an absolute path. Zip the mod's folder itself, so that paths start "
                          "inside it.")
            continue
        if ".." in parts:
            unsafe.append(f"{code(raw)} points outside the zip (..). Zips like this can write anywhere when "
                          "unpacked; pack the mod's folder again with a normal zip tool.")
            continue
        if info.is_dir() or not parts:
            continue
        path = "/".join(parts)
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            unsafe.append(f"{code(path)} is a symbolic link: put the file itself in the zip.")
            continue
        if info.flag_bits & 0x1:
            unsafe.append(f"{code(path)} is password-protected: zip the mod without a password.")
            continue
        if _is_junk(parts):
            report.dropped.append(path)
            continue
        if path in members:
            unsafe.append(f"{code(path)} is in the zip twice: keep one.")
            continue
        members[path] = info
    report.add("ok", "The zip opens", [f"{common.plural(len(infos), 'entry', 'entries')}, {common.human_size(packed_size)}"])

    # what the headers claim (checked again while reading: headers can lie)
    claimed = sum(i.file_size for i in members.values())
    if claimed > MAX_UNPACKED:
        unsafe.append(f"Unpacked, the files take {common.human_size(claimed)}; the limit is "
                      f"{common.human_size(MAX_UNPACKED)}.")
    for path, info in members.items():
        if info.file_size > 10 * 1024 * 1024 and info.file_size > MAX_RATIO * max(info.compress_size, 1):
            unsafe.append(f"{code(path)} unpacks from {common.human_size(info.compress_size)} to "
                          f"{common.human_size(info.file_size)}, like a zip bomb.")
    if claimed > 50 * 1024 * 1024 and claimed > MAX_RATIO * max(packed_size, 1):
        unsafe.append(f"The zip unpacks from {common.human_size(packed_size)} to {common.human_size(claimed)}, "
                      "like a zip bomb.")
    if unsafe:
        report.add("fail", "Paths and sizes are safe", unsafe)
        return

    # the mod's folder
    root = _find_root(list(members), report)
    if root is None:
        return
    report.root = root
    report.left_out = sorted(p for p in members if not p.startswith(root))

    # read every file of the mod: size, sha256, first bytes; keep the ones whose contents are checked
    total, kept = 0, {}
    try:
        for path in sorted(p for p in members if p.startswith(root)):
            info = members[path]
            rel = path[len(root):]
            keep = posixpath.splitext(rel)[1].lower() in CHECKED_TYPES.keys() | TEXT_TYPES
            digest, size, head, blocks = hashlib.sha256(), 0, b"", []
            with archive.open(info) as f:
                while True:
                    block = f.read(1 << 20)
                    if not block:
                        break
                    size += len(block)
                    total += len(block)
                    if total > MAX_UNPACKED:
                        report.add("fail", "Paths and sizes are safe", [
                            f"Unpacked, the files take more than {common.human_size(MAX_UNPACKED)}, the limit."])
                        return
                    if len(head) < 16:
                        head += block[: 16 - len(head)]
                    digest.update(block)
                    if keep:
                        blocks.append(block)
            if keep:
                kept[rel] = b"".join(blocks)
            report.files.append(ModFile(rel, info.filename, size, digest.hexdigest(), head))
    except (zipfile.BadZipFile, zlib.error, EOFError) as e:
        report.add("fail", "Paths and sizes are safe", [
            f"The zip is damaged ({e}). Pack the mod again and upload the new zip."])
        return
    except NotImplementedError:
        report.add("fail", "Paths and sizes are safe", [
            "The zip uses a packing method that cannot be read here. Pack it again as a normal zip (\"Deflate\"): "
            "Windows' Send to > Compressed folder, macOS' Compress, or 7-Zip with the zip format."])
        return
    report.unpacked_size = total
    lines = [f"{common.plural(len(report.files), 'file')}, {common.human_size(total)} unpacked"]
    if report.dropped:
        lines.append(f"Left out as clutter: {common.plural(len(report.dropped), 'file')} ({', '.join(code(p) for p in report.dropped[:4])}"
                     f"{' ...' if len(report.dropped) > 4 else ''}).")
    report.add("ok", "Paths and sizes are safe", lines)

    # one mod
    where = f"in its folder {code(root)}" if root else "at the zip's top"
    lines = [f"The mod is {where}."]
    status = "ok"
    if report.left_out:
        status = "warn"
        shown = ", ".join(code(p) for p in report.left_out[:5]) + (" ..." if len(report.left_out) > 5 else "")
        lines.append(f"Beside the mod's folder there are other files, which are not part of the mod and are left "
                     f"out: {shown}. Move them into the mod's folder if they belong to it.")
    nested = [f.path for f in report.files if f.path.endswith("/mod.json")]
    if nested:
        status = "warn"
        lines.append(f"There is another mod.json inside the mod ({', '.join(code(p) for p in nested[:3])}); the game "
                     "reads only the one at the mod's top. A second mod goes in its own submission.")
    report.add(status, "It holds one mod", lines)

    manifest = _check_manifest(report, kept.get("mod.json"), site, have_description)
    _mod_id(report, manifest.get("name") if manifest else None)

    # programs, native code, archives
    refused, refused_paths = [], set()
    for f in report.files:
        what = REFUSED_EXTENSIONS.get(f.ext)
        content = _content_type(f.head, f.ext)
        if what or content:
            refused_paths.add(f.path)
            refused.append(f"{code(f.path)} is {content or what}. Mods may hold only scripts (Lua source) and "
                           "data: remove it. (If it is a data file that only happens to look like this, say so in "
                           "the issue and a maintainer will look.)")
    report.add("fail" if refused else "ok", "No programs, native code or archives",
               refused or ["Only scripts and data files."])

    # Lua
    report.lua_files = [f.path for f in report.files if f.ext == ".lua"]
    if report.lua_files:
        luac_path = find_luac() if luac == "auto" else luac
        if not luac_path:
            report.add("warn", "Lua files parse", [
                f"Not checked: no luac 5.4 here ({common.plural(len(report.lua_files), 'Lua file')}). The site's own "
                "check runs it."])
        else:
            errors = []
            for path in report.lua_files:
                message = lua_error(luac_path, kept[path], path)
                if message:
                    errors.append(f"{code(path)} {message}. Fix it (the game would show the same error) and zip the "
                                  "mod again.")
            report.add("fail" if errors else "ok", "Lua files parse",
                       errors or [f"{common.plural(len(report.lua_files), 'Lua file')}, Lua 5.4"])

    # the games' own files
    by_hash, by_name = gamefiles()
    copies = []
    for f in report.files:
        game_file = by_hash.get(f.sha256)
        if game_file and game_file["size"] == f.size:
            copies.append(f"{code(f.path)} is the game's own file {code(game_file['path'])}. Mods may only contain "
                          "their own files (players have the game's already): remove it, or ship your changed "
                          "version.")
        elif f.path.rsplit("/", 1)[-1].lower() in by_name:
            report.replaced.append((f.path, by_name[f.path.rsplit("/", 1)[-1].lower()]["path"]))
    if not by_hash:
        report.add("warn", "No original game files", ["Not checked: tools/gamefiles.json is missing."])
    else:
        report.add("fail" if copies else "ok", "No original game files", copies or ["None of the games' files."])

    # only what can be checked, and every file the game reads within the game's limits
    gltf_dirs = {posixpath.dirname(f.path) for f in report.files if f.ext == ".gltf"}
    report.unusual = [f.path for f in report.files if f.path not in refused_paths and (
        f.ext not in KNOWN_TYPES or (f.ext == ".bin" and posixpath.dirname(f.path) not in gltf_dirs))]
    if report.unusual:
        shown = ", ".join(code(p) for p in report.unusual[:8]) + (" ..." if len(report.unusual) > 8 else "")
        report.add("fail", "Only file types the site can check", [
            f"{common.plural(len(report.unusual), 'file')} of a type the site cannot check: {shown}. Uploads go "
            "out without a person looking at them, so the site takes only scripts (.lua), text (.json, .txt, .md, "
            ".gltf, .vsh, .fsh), pictures (.png, .jpg, .tga), sounds (.wav), models (.3dn, .glb, .gltf with its .bin, "
            ".blend), animations (.ani) and .cat files. Remove the others and zip the mod again."])
    else:
        report.add("ok", "Only file types the site can check", ["Every file is of a type the site checks."])
    broken, notes = _check_contents(report.files, kept)
    report.add("fail" if broken else ("warn" if notes else "ok"), "Game files are safe to load",
               broken + notes or ["Every model, animation, picture and sound is within the game's limits."])
    if report.replaced:
        shown = ", ".join(code(p) for p, _ in report.replaced[:8]) + (" ..." if len(report.replaced) > 8 else "")
        report.add("note", "Replaces game files", [f"Own files with a game file's name (in the game they replace "
                                                   f"it): {shown}"])

    # the game version it needs
    if report.api and str(report.api) in site["api_versions"]:
        version, reason = site["api_versions"][str(report.api)], f"Mod API {report.api}"
        exts = {f.ext for f in report.files}
        for needs, at, what in FEATURE_VERSIONS:
            if exts & needs and common.game_version_key(at) > common.game_version_key(version):
                version, reason = at, what
        report.min_game_version, report.min_game_reason = version, reason


def _check_contents(files, kept):
    """(problems, notes): every file of a type the game reads, checked the way the game reads it (tools/formats.py),
    and every animation against its model when both are in the mod."""
    problems, notes = [], []
    by_name = {posixpath.basename(f.path).lower(): f for f in files}
    for f in files:
        data = kept.get(f.path)
        if data is None:
            continue
        check = CHECKED_TYPES.get(f.ext)
        found = check(data) if check else []
        if f.ext in TEXT_TYPES:
            try:
                text = data.decode("utf-8")
                if f.ext in (".json", ".gltf"):
                    common.loads_lenient(text)  # comments and trailing commas: the game reads them
            except (UnicodeDecodeError, ValueError):
                found = ["it is not UTF-8 text" if f.ext not in (".json", ".gltf") else "it is not valid JSON"]
        problems += [f"{code(f.path)}: {p}. Fix it in your tool and zip the mod again." for p in found[:3]]
    for f in files:
        if f.ext != ".cat" or f.path not in kept:
            continue
        _, info = formats.check_cat(kept[f.path])
        model = (info["model"] or "").lower()
        model_file = by_name.get(model)
        points = formats.check_3dn(kept[model_file.path])[1] if model_file and model_file.path in kept else None
        for name in info["animations"]:
            ani = by_name.get(name.lower() + ".ani")
            if not ani or ani.path not in kept:
                continue
            ani_points = formats.check_ani(kept[ani.path])[1]
            if points is None:
                if model_file is None and by_name.get(model[:-4] + ".glb") is not None:
                    notes.append(f"{code(ani.path)} animates the glTF model {code(model[:-4] + '.glb')}: not compared.")
                continue
            if ani_points is not None and ani_points != points:
                problems.append(f"{code(ani.path)} moves {ani_points} points, but its model {code(model_file.path)} "
                                f"has {points}. Export the animation from the same model and zip the mod again.")
    return problems, notes


# ---- repacking ----

def repack(report, source):
    """The zip the site publishes: <id>/<the mod's files>, clutter left out, entries sorted, fixed dates, so the same
    mod always gives the same bytes (and sha256)."""
    if not report.ok or not report.mod_id:
        raise ValueError("only a mod that passed the checks is repacked")
    archive = zipfile.ZipFile(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source)
    out = io.BytesIO()
    with archive, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as packed:
        for f in sorted(report.files, key=lambda f: f.path):
            info = zipfile.ZipInfo(f"{report.mod_id}/{f.path}", date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            data = archive.read(f.member)
            if hashlib.sha256(data).hexdigest() != f.sha256:
                raise ValueError(f"{f.path} changed while repacking")
            packed.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return out.getvalue()


def zip_listing(source):
    """{path inside the mod: (size, sha256)} of a zip the site packed (<id>/...)."""
    listing = {}
    with zipfile.ZipFile(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            rel = info.filename.split("/", 1)[1] if "/" in info.filename else info.filename
            data = archive.read(info)
            listing[rel] = (len(data), hashlib.sha256(data).hexdigest())
    return listing


# ---- command line ----

MARKS = {"ok": "[ok]  ", "fail": "[FAIL]", "warn": "[ok*] ", "note": "[note]"}


def print_report(report, stream=sys.stdout):
    for check in report.checks:
        print(f"{MARKS[check.status]} {check.title}", file=stream)
        for line in check.lines:
            print(f"         {line}", file=stream)
    if report.ok:
        print(f"\nPassed: {report.mod_id} {report.version}, needs game {report.min_game_version} or newer "
              f"({report.min_game_reason}).", file=stream)
    else:
        print("\nNot accepted yet: fix the points marked FAIL.", file=stream)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check a mod zip for the Carnivores Community Mods site.")
    parser.add_argument("zip", help="the mod's .zip")
    parser.add_argument("--repack", metavar="DIR", help="also write the zip the site would publish into DIR")
    parser.add_argument("--with-description", action="store_true",
                        help="the page has its own description (mod.json may go without one)")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    args = parser.parse_args(argv)
    report = validate(args.zip, have_description=args.with_description)
    if args.json:
        print(json.dumps(report.summary(), indent=2))
    else:
        print_report(report)
    if report.ok and args.repack:
        data = repack(report, args.zip)
        out = Path(args.repack) / common.asset_name(report.mod_id, report.version)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        print(f"Repacked: {out} ({common.human_size(len(data))}, sha256 {common.sha256(data)})")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
