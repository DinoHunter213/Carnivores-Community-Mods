"""Strict checks of the game files a mod may ship, the way the game itself reads them.

The game reads its own .cat, .3dn, .ani and .tga files with loaders that trust every count, index and name in them.
A mod's files go through the same loaders, so the site publishes such a file only when every value the game uses is
inside the limits the game was built for. Each check returns a list of problems (empty: the file is fine).

    check_cat(data) -> problems, info      info: {"model", "animations", "sounds"} (names as the game opens them)
    check_3dn(data) -> problems, points    points: the model's vertex count (None when it cannot be read)
    check_ani(data) -> problems, points
    check_tga(data) -> problems
    check_picture(data) -> problems        .png / .jpg / .jpeg (and .tga's pixels), decoded in full with Pillow
    check_wav(data), check_glb(data), check_blend(data) -> problems
"""

import io
import re
import struct

# The game's limits (src/Sources: Characters.h, Characters.cpp CharacterInfo_Load, ModelManager.cpp AddModel,
# ImageData.cpp CreateFromFile).
NAME_SIZE = 32          # char name[32]: animation and model names, sound file names (".wav" is added to those)
SLOTS = 64              # ModelAnimation animations[64], soundFiles[64][32]
MAX_FACES = 21845       # face i's vertices are numbered i*3 .. i*3+2 in a 16-bit index buffer
MAX_POINTS = 65535
MAX_FRAMES = 10000
MAX_SIDE = 8192         # pictures: width and height
CAT_DELIMITERS = " \n\r=\t\","
SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


def _tokens(text):
    """The .cat's words exactly as strtok(buffer, " \\n\\r=\\t\\",") gives them (the text ends at a NUL byte)."""
    text = text.split(b"\0", 1)[0].decode("latin-1")
    return [t for t in re.split("[" + re.escape(CAT_DELIMITERS) + "]", text) if t]


def _atoi(token):
    """C's atoi: optional blanks and sign, then digits; anything else stops it (no digits: 0). Only C's own blanks and
    the ASCII digits count (Python's \\s and \\d also take characters like \\xa0, which stop atoi)."""
    m = re.match(r"[ \t\n\v\f\r]*([+-]?[0-9]+)", token)
    return int(m.group(1)) if m else 0


def _name_problem(what, name, room):
    if len(name.encode("latin-1")) > room:
        return f"{what} `{name[:40]}` is too long: at most {room} characters"
    if not SAFE_NAME.fullmatch(name) or ".." in name:
        return f"{what} `{name[:40]}` may only use letters, digits, `_`, `-` and `.`"
    return None


def check_cat(data):
    """A creature's or weapon's .cat, read the way CharacterInfo_Load reads it."""
    problems = []
    tokens = _tokens(data)
    info = {"model": None, "animations": {}, "sounds": {}}
    counts = {"animations": None, "sounds": None}
    sound_index = []
    section, ident, i = 0, 0, 1  # the first word (the file's header) is skipped
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if token == "[general]":
            section = 1
            continue
        if token == "[animations]":
            section = 2
            continue
        if token == "[sounds]":
            section = 3
            continue
        if section == 0:
            continue
        value = tokens[i] if i < len(tokens) else None
        i += 1  # every other word in a section takes the next word as its value
        if value is None:
            if section == 1 and token == "model" or section in (2, 3) and token in (
                    "count", "animation_id", "sound_id", "file", "sound_index"):
                problems.append(f"`{token}` at the end of the file has no value")
            break
        if section == 1:
            if token == "model":
                problem = _name_problem("The model", value, NAME_SIZE - 1)
                if problem:
                    problems.append(problem)
                elif not value.lower().endswith(".3dn"):
                    problems.append(f"The model `{value}` must be a .3dn name (a .glb model is named .3dn here too)")
                info["model"] = value
            continue
        kind = "animations" if section == 2 else "sounds"
        if token == "count":
            n = _atoi(value)
            if not 0 <= n <= SLOTS:
                problems.append(f"[{kind}] count = {n}: it must be 0 to {SLOTS}")
            counts[kind] = n
        elif token == ("animation_id" if section == 2 else "sound_id"):
            ident = _atoi(value)
            if not 0 <= ident < SLOTS:
                problems.append(f"{token} {ident}: it must be 0 to {SLOTS - 1}")
        elif token == "file":
            room = NAME_SIZE - 1 if section == 2 else NAME_SIZE - 1 - len(".wav")
            problem = _name_problem("The animation" if section == 2 else "The sound", value, room)
            if problem:
                problems.append(problem)
            if 0 <= ident < SLOTS:
                info[kind][ident] = value
        elif section == 2 and token == "sound_index":
            sound_index.append((ident, _atoi(value)))
    for kind in ("animations", "sounds"):
        n = counts[kind]
        if n is None:
            if info[kind]:
                problems.append(f"[{kind}] has no `count`")
            continue
        missing = [k for k in range(min(n, SLOTS)) if k not in info[kind]]
        if missing:
            problems.append(f"[{kind}] count = {n}, but {', '.join(map(str, missing[:8]))} "
                            f"{'has' if len(missing) == 1 else 'have'} no file")
    for ident, index in sound_index:  # an index into the creature's 64 sound slots (the game's own files point past
        if not -1 <= index < SLOTS:   # their sound list now and then, which is harmless inside the slots)
            problems.append(f"animation_id {ident}: sound_index {index} must be -1 (none) to {SLOTS - 1}")
    if info["model"] is None and counts["animations"]:
        problems.append("[general] names no model")
    info["animations"] = [info["animations"][k] for k in sorted(info["animations"])]
    info["sounds"] = [info["sounds"][k] for k in sorted(info["sounds"])]
    return problems, info


def check_3dn(data):
    """A model: the header, then 16 bytes per point and 52 per face (ModelManager::AddModel)."""
    if len(data) < 48:
        return ["it is shorter than a model's header (48 bytes)"], None
    points, faces = struct.unpack_from("<ii", data, 0)
    texture = data[12:44]
    sprite = struct.unpack_from("<i", data, 44)[0]
    problems = []
    if not 1 <= points <= MAX_POINTS:
        problems.append(f"{points} points: a model has 1 to {MAX_POINTS}")
    if not 0 <= faces <= MAX_FACES:
        problems.append(f"{faces} faces: a model has 0 to {MAX_FACES}")
    end = texture.find(b"\0")
    if end < 0 or end > NAME_SIZE - 1 - len(".tga"):
        problems.append(f"its texture name is longer than {NAME_SIZE - 1 - len('.tga')} characters")
    elif end:
        problem = _name_problem("Its texture", texture[:end].decode("latin-1"), NAME_SIZE - 1 - len(".tga"))
        if problem:
            problems.append(problem)
    if problems:
        return problems, None
    start = 48 + (32 if sprite else 0)
    need = start + 16 * points + 52 * faces
    if len(data) < need:
        return [f"it is cut off: {points} points and {faces} faces need {need} bytes, the file has {len(data)}"], None
    bad = []
    for f in range(faces):
        a, b, c = struct.unpack_from("<iii", data, start + 16 * points + 52 * f)
        if not (0 <= a < points and 0 <= b < points and 0 <= c < points):
            bad.append(f)
    if bad:
        problems.append(f"{len(bad)} face(s) use a point that does not exist (face {bad[0]}: points must be 0 to "
                        f"{points - 1})")
    return problems, points


def check_ani(data):
    """An animation: kps, frames, points, then frames x points x 3 16-bit values."""
    if len(data) < 12:
        return ["it is shorter than an animation's header (12 bytes)"], None
    kps, frames, points = struct.unpack_from("<iii", data, 0)
    problems = []
    if not 1 <= kps <= 1000:
        problems.append(f"{kps} frames a second: an animation has 1 to 1000")
    if not 1 <= frames <= MAX_FRAMES:
        problems.append(f"{frames} frames: an animation has 1 to {MAX_FRAMES}")
    if not 1 <= points <= MAX_POINTS:
        problems.append(f"{points} points: an animation moves 1 to {MAX_POINTS}")
    if problems:
        return problems, None
    need = 12 + 6 * frames * points
    if len(data) < need:
        return [f"it is cut off: {frames} frames of {points} points need {need} bytes, the file has {len(data)}"], None
    return [], points


def check_tga(data):
    """A TGA picture: the kinds the game reads as textures (ImageData::CreateFromFile), or RLE ones for scripts."""
    if len(data) < 18:
        return ["it is shorter than a TGA header (18 bytes)"]
    id_length, colormap, kind = data[0], data[1], data[2]
    width, height = struct.unpack_from("<HH", data, 12)
    bits = data[16]
    problems = []
    if not (1 <= width <= MAX_SIDE and 1 <= height <= MAX_SIDE):
        problems.append(f"{width} x {height} pixels: a picture is 1 to {MAX_SIDE} on each side")
    if kind in (2, 3):
        if colormap != 0:
            problems.append("it has a colour map (palette): save it as true colour (24 or 32 bits) or grey (8 bits)")
        if bits not in (8, 24, 32):
            problems.append(f"{bits} bits a pixel: the game reads 8, 24 or 32")
        if not problems and len(data) < 18 + width * height * bits // 8:
            problems.append("it is cut off: there are fewer pixels than its size says")
        if not problems and id_length:
            problems.append("it has an image ID field, which the game reads as pixels: save it without one")
    elif kind not in (10, 11):
        problems.append(f"TGA type {kind}: save it as an uncompressed true-colour or grey TGA")
    return problems or check_picture(data, "TGA")


def check_picture(data, kind=None):
    """Decodes the whole picture with Pillow (a broken or oversized file fails here)."""
    try:
        from PIL import Image
    except ImportError:
        return []  # tools/requirements.txt installs Pillow where the site runs
    Image.MAX_IMAGE_PIXELS = MAX_SIDE * MAX_SIDE
    try:
        with Image.open(io.BytesIO(data), formats=[kind] if kind else None) as image:
            if image.width > MAX_SIDE or image.height > MAX_SIDE:
                return [f"{image.width} x {image.height} pixels: a picture is at most {MAX_SIDE} on each side"]
            image.load()
    except Exception as e:  # Pillow raises many kinds for broken files
        return [f"it does not decode as a picture ({type(e).__name__})"]
    return []


def check_wav(data):
    """A RIFF WAVE file whose chunks all fit in the file, with a fmt and a data chunk."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return ["it is not a WAV file (RIFF / WAVE)"]
    seen, at = set(), 12
    while at + 8 <= len(data):
        name, size = data[at:at + 4], struct.unpack_from("<I", data, at + 4)[0]
        if at + 8 + size > len(data):
            if name == b"data":
                break  # a data chunk cut short still plays (the game reads what is there)
            return [f"its {name.decode('latin-1', 'replace')!r} chunk runs past the end of the file"]
        seen.add(name)
        at += 8 + size + (size & 1)
    if b"fmt " not in seen or b"data" not in seen and not data[at:at + 4] == b"data":
        return ["it has no fmt or no data chunk"]
    return []


def check_glb(data):
    """A binary glTF 2.0 file whose length field matches the file (the game's own reader checks the rest)."""
    if len(data) < 12 or data[:4] != b"glTF":
        return ["it is not a binary glTF file"]
    version, length = struct.unpack_from("<II", data, 4)
    if version != 2:
        return [f"glTF version {version}: the game reads glTF 2.0"]
    if length != len(data):
        return [f"its header says {length} bytes, the file has {len(data)}"]
    return []


def check_blend(data):
    """A Blender file (the model's source; the game never reads it)."""
    if data[:7] == b"BLENDER" or data[:4] == b"\x28\xb5\x2f\xfd" or data[:2] == b"\x1f\x8b":
        return []
    return ["it is not a Blender file"]
