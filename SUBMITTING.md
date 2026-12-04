# Submitting a mod: the rules

Carnivores Community Mods lists mods for **Carnivores: Dinosaur Hunter** and **Carnivores: Ice Age** made with the
[Mod API](https://dinohunter213.github.io/Carnivores-Modding-API/). Anyone with a GitHub account can submit one:
[Submit a mod](https://github.com/DinoHunter213/Carnivores-Community-Mods/issues/new?template=submit-mod.yml).

## What a submission must be

1. **Your own work**, or work you have permission to share. Credit what you used (in the description), and respect
   its license.
2. **None of the games' original files**, unchanged or renamed: players have them already, and they belong to Tatem
   Games. A file you changed is fine (that is how mods replace models, textures and sounds). Files identical to an
   original are refused automatically.
3. **Scripts and data only, of the types the site can check**: Lua, JSON, text (`.txt`, `.md`, `.vsh`, `.fsh`),
   pictures (`.png`, `.jpg`, `.tga`), sounds (`.wav`), models (`.3dn`, `.glb`, `.gltf` with its `.bin`, `.blend`),
   animations (`.ani`) and `.cat` files. Every one of them is checked the way the game reads it, so a broken or
   oversized file is refused. No programs, no native code (`.exe`, `.dll`, `.so` ...), no installers, no compiled
   Lua, no archives inside the zip, and no other file types. Files are checked by their content, not only their
   names.
4. **One mod per submission**, as a `.zip` of the mod's folder (up to 25 MB dragged into the form, or up to 100 MB
   by a direct https link). Unpacked at most 300 MB and 5000 files.
5. **A `mod.json`** with at least `name`, `version` and `description` (the form's description can stand in for the
   last), plus `games` and `api` as the Mod API docs say. The `version` is numbers with dots (`1.0`, `2.3.1`,
   `1.0-beta`).
6. **The id** is the mod's folder name: 2 to 40 characters, lower-case letters `a-z`, digits, `-` and `_`. It is
   what other mods list in `requires`, so it stays the same for every version.
7. **Lua that parses**: every `.lua` file is parsed (never run) with Lua 5.4, the game's.
8. **Nothing illegal, hateful or sexual**, no ads, no tracking, nothing that harms players or their computers.
9. **Screenshots** are your own, from the game, and show the mod (PNG or JPG, at least 320 x 180, up to 8).
10. **A license** from the list: CC0 (anything goes), CC BY 4.0 (anything, with credit), MIT, or another one named in
    the description.
11. **A GitHub account at least 30 days old**, and at most 5 issues a day: uploads go out without a person looking at
    them, so throwaway accounts wait.

The maintainers may remove a mod at any time: when its author asks, when a rule is broken, or when it no longer
works and nobody fixes it.

## How it goes

1. Fill in the form and create the issue. Within a few minutes the site answers there with a checklist.
2. Something to fix? Fix it and **edit the issue** (its first post's **...** menu, *Edit*): saving runs the checks
   again. You can drag in a new zip or paste a new link there.
3. Everything passed? It is published right away: you get a comment in the issue with the link to the mod's page,
   and it shows on the site within a few minutes.

## Updates

Use the same submit form with the new zip: same folder name (id), a **newer** `version` (compared part by part:
1.10 is newer than 1.9), and a few words in *What changed*. Only the mod's owner (whoever submitted it first) or a
maintainer can update it. Fields you leave empty keep what the page has; new screenshots replace the old ones. Older
versions stay listed and downloadable: a published version never changes.

## Changing the page only

The [Edit my mod page](https://github.com/DinoHunter213/Carnivores-Community-Mods/issues/new?template=edit-mod-page.yml)
form changes the description, summary, screenshots, tags, license or links without a new version. It goes through the
same checks and is published the same way.

## Check your zip yourself

```sh
python tools/validate.py MyMod.zip
```

runs the same checks on your computer (Python 3.10 or newer; with `luac5.4` installed it parses your Lua too).
