# Carnivores Community Mods

[![Mod downloads](https://img.shields.io/github/downloads/DinoHunter213/Carnivores-Community-Mods/total?label=mod%20downloads)](https://dinohunter213.github.io/Carnivores-Community-Mods/)

A free community site for mods of **Carnivores: Dinosaur Hunter** and **Carnivores: Ice Age**, made with the
[Mod API](https://dinohunter213.github.io/Carnivores-Modding-API/):
**https://dinohunter213.github.io/Carnivores-Community-Mods/**

Players browse, search and download mods there. Modders submit them with a GitHub issue form; every upload is checked
automatically, and one that passes every check is published by the site's bot within minutes, with nobody needing to
be there. It all runs on GitHub (issues, Actions, releases, Pages): no server, nothing to pay.

- **Submitting a mod**: the [submit page](https://dinohunter213.github.io/Carnivores-Community-Mods/submit/) and
  [SUBMITTING.md](SUBMITTING.md) (the rules).
- **Making mods**: the [Mod API docs](https://dinohunter213.github.io/Carnivores-Modding-API/).

## How it works

```text
mods/<id>/entry.json        the registry: one folder per mod, with its screenshots
GitHub releases             one release per mod version: tag <id>-v<version>, asset <id>.zip
.github/ISSUE_TEMPLATE/     the two forms: "Submit a mod" (label submission), "Edit my mod page" (label page-edit)
.github/workflows/          submission.yml, decision.yml, publish.yml, pages.yml
tools/                      the Python behind them (standard library, plus Pillow for screenshots)
site/                       the site's stylesheet, script and icon
site.json                   the site's settings (title, games, API versions, tags, licenses, comments)
```

1. **Submitting.** A modder opens an issue with the *Submit a mod* form: the zip dragged in (GitHub takes files up to
   25 MB) or a direct https link to it (up to 100 MB), screenshots dragged in, a description, tags, a license, and
   three rules ticked. Name, version, author, games, api and requires come from the zip's `mod.json`; the id is the
   mod's folder name in the zip (else made from its name).
2. **Checking** (`submission.yml` → `tools/submission.py`). Who uploads is checked first (`site.json`
   `auto_approve`): GitHub accounts newer than 30 days wait until they are 30 days old, and one person opens at most 5
   issues a day (maintainers are not limited). Then the issue's text is parsed, the zip and screenshots are
   downloaded and checked (`tools/validate.py`, below), and the result is a checklist comment on the issue. When
   something fails, the uploader edits the issue, which runs everything again. When everything passes: the zip is
   repacked (always `<id>/...`, junk left out, sorted, fixed dates, so the same mod gives the same sha256) and
   uploaded to a **draft** release; `mods/<id>/entry.json` and the screenshots (saved again by Pillow at 1280 px at
   most, plus a 480 x 270 thumbnail) are pushed to a branch `submission/<id>-<version>`; a **pull request** opens
   (or is updated) with "Closes #issue". A new version of an existing id is taken only from the entry's `owner` or a
   maintainer, and only when its version is newer (compared part by part: 1.10 > 1.9). Older versions stay listed.
3. **Approving.** With `auto_approve` on, the bot merges a pull request whose checks all passed right away, comments
   the link to the mod's page on the issue, closes it and starts Publish. With it off (or when GitHub refuses the
   merge because `main` asks for a review) the pull request waits and is the review screen: the page as it will look,
   the checks, the files and, for an update, what changed since the last version. **Merge** = approve, **Close** =
   reject.
4. **Deciding** (`decision.yml` → `tools/decide.py`, after a maintainer merged or closed a pull request). Merged: the
   issue gets the link to the mod's page and is closed.
   Closed without merging: the draft release is deleted, the issue gets a short "not approved this time" and is
   closed.
5. **Publishing** (`publish.yml` → `tools/publish.py`, on a push to main that touches `mods/`, or started by the bot
   after an automatic approval, which then also starts the site's build). Every entry version
   whose release is still a draft is published, after checking that the draft's zip has the sha256 the entry names.
6. **The site** (`pages.yml` → `tools/build_site.py`, after Publish, on other pushes to main, daily, and by hand).
   It builds `_site/` and deploys it to GitHub Pages; the download counts come from the releases. Only published
   versions are listed.
7. **Page edits.** The *Edit my mod page* form changes the description, summary, screenshots, tags, license or links
   (owner or maintainer only). It goes the same way, on a branch `page-edit/<id>-<issue>`; no release is touched.

### The checks (`tools/validate.py`)

- the download: https only, 100 MB at most; it must be a zip, not a web page;
- the zip opens; no absolute paths, no `..` (zip slip), no links or passwords; at most 5000 files and 300 MB
  unpacked, counted while reading (headers can lie), and no zip-bomb packing ratios;
- one mod: `mod.json` at the zip's top or in the one folder that holds the mod (also through extra wrapping folders,
  and a GitHub "Download ZIP" of a repo with one mod); several mods are refused ("one mod per submission");
- `mod.json` parses (comments and trailing commas allowed, as in the game) and has `name`, `version` (numbers with
  dots) and `description` (or the form gives one); `games` are `dinohunter` / `iceage`; `api` is a version the site
  knows (`site.json`); `main`, `requires` and `optional` are well-formed;
- the id: 2 to 40 characters `a-z 0-9 - _`;
- refused by name: programs, native code, installers, scripts of the system, compiled Lua, archives (`.exe .dll .so
  .dylib .apk .xapk .apks .jar .msi .bat .cmd .ps1 .sh .com .scr .zip .rar .7z .tar .gz` and more);
- refused **by content, whatever the name**: files that start like a Windows, Linux or macOS program or library, Java
  or Android code, an archive (zip, RAR, 7z, gzip, xz, bzip2, cab), compiled Lua, or a `#!` script (outside `.lua`);
- every Lua file parses (`luac5.4 -p`: parsed, never run);
- **no original game files**: `tools/gamefiles.json` holds the names, sizes and sha256 of the original files of both
  games (no files); a mod file identical to one of them is refused. A file with a game file's name and its own
  content is fine (that is how mods replace things);
- **only file types it can check**: Lua, JSON and text (`.txt .md .vsh .fsh`), pictures (`.png .jpg .tga`), sounds
  (`.wav`), models (`.3dn .glb`, `.gltf` with its `.bin`, `.blend`), animations (`.ani`) and `.cat` files. Anything
  else is refused, since nobody looks at it before it goes out;
- **every file the game reads is read the way the game reads it** (`tools/formats.py`): `.cat` files (ids 0 to 63,
  counts up to 64, every name within the game's 32-byte fields, every slot it counts filled), `.3dn` models (counts
  within the game's limits, every face on points that exist, the texture name within its field, nothing cut off),
  `.ani` animations (a sane header, nothing cut off, as many points as their model), `.tga` pictures (the kinds the
  game reads, at most 8192 pixels a side, no missing pixels), every picture decoded in full, `.wav` chunks inside the
  file, `.glb` headers that match the file, JSON that parses. Every file of both games passes these checks;
- the game version a mod needs: from its `api` (`site.json` maps API versions to releases), raised to 2.4.0 when it
  holds glTF models.

Run it on a zip yourself: `python tools/validate.py MyMod.zip` (add `--repack out/` to get the zip the site would
publish). Without a `luac5.4` installed, the Lua check is skipped with a note.

## Security

- **The checks do not depend on secrecy.** Everything is public, including this code. Files are judged by their
  content, not only their names; nothing from a submission is ever run (Lua files are only parsed, pictures are
  decoded and saved again, never copied).
- **Nobody reviews uploads by hand** (`site.json` `auto_approve`). What makes publishing safe is the checks above,
  which refuse every file they cannot check completely, and who may upload: GitHub accounts older than 30 days, at
  most 5 issues a day each, updates only from a mod's owner. The bot merges only its own pull requests, and only after
  every check passed; it pushes only `submission/*` and `page-edit/*` branches and draft releases, and Publish checks
  each zip against its entry again. Maintainers can still remove any mod.
- **A published version never changes.** Its zip's sha256 is in the entry (and in `index.json`); `publish.py`
  publishes a draft only when its zip matches it, and the game can check it after downloading.
- **The game's Lua sandbox is the main protection**: mods run in their own environments with no file access outside
  the game's own functions, no programs and no native code. These checks are an extra layer on top.
- The workflows never put issue text into shell commands (the scripts read the event file themselves), use the least
  permissions they need, and the site escapes every text people write (descriptions go through a small safe Markdown
  subset: paragraphs, lists, bold, italic, http(s) links with `rel="nofollow noopener ugc"`).

## index.json (for the game)

`https://dinohunter213.github.io/Carnivores-Community-Mods/index.json` lists every published mod, for an in-game
browser (one-click install, sha256 check, update notices). The format is versioned: `schema` changes only when a
field changes meaning or goes away; new fields may be added at any time, so readers should ignore fields they do not
know.

```json
{
  "schema": 1,
  "generated": "2026-12-03T12:00:00Z",
  "site": "https://dinohunter213.github.io/Carnivores-Community-Mods/",
  "mods": [
    {
      "id": "creature_labels",
      "name": "Creature Labels",
      "author": "Carnivores Mod API examples",
      "owner": "DinoHunter213",
      "summary": "Names, distances and health bars over nearby creatures, and which of them are alert, hunting you or fleeing.",
      "description": "Markdown text (the safe subset described above)",
      "games": ["dinohunter", "iceage"],
      "tags": ["hud"],
      "license": "MIT",
      "homepage": null,
      "video": null,
      "page": "https://dinohunter213.github.io/Carnivores-Community-Mods/mods/creature_labels/",
      "thumbnail": "https://dinohunter213.github.io/Carnivores-Community-Mods/mods/creature_labels/thumb.jpg",
      "screenshots": ["https://dinohunter213.github.io/Carnivores-Community-Mods/mods/creature_labels/shot-1.jpg"],
      "downloads": 0,
      "added": "2026-12-03",
      "updated": "2026-12-03",
      "latest": "2.0",
      "versions": [
        {
          "version": "2.0",
          "api": 3,
          "min_game_version": "2.2.0",
          "url": "https://github.com/DinoHunter213/Carnivores-Community-Mods/releases/download/creature_labels-v2.0/creature_labels-2.0.zip",
          "sha256": "87a60241762951657da32c563e541eb47d0de335b013a92e6522478d86e4f99c",
          "size": 1227,
          "date": "2026-12-03",
          "changes": "",
          "requires": [],
          "optional": [],
          "downloads": 0
        }
      ]
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `schema` | 1 |
| `generated` | when the site was built (UTC) |
| `site` | the site's address |
| `mods[]` | newest update first |
| `id` | the mod's id: its folder name, what other mods list in `requires` |
| `name`, `author` | from the latest version's mod.json (`author` falls back to the owner) |
| `owner` | the GitHub login allowed to update it |
| `summary` | one line for a list (under 160 characters) |
| `description` | the page's text, Markdown (paragraphs, lists, `**bold**`, `*italic*`, `` `code` ``, http(s) links) |
| `games` | `dinohunter` and/or `iceage` |
| `tags` | tag ids from `site.json` |
| `license` | `CC0-1.0`, `CC-BY-4.0`, `MIT` or `other` (see the description) |
| `homepage`, `video` | links, or null |
| `page` | the mod's page on the site |
| `thumbnail` | a 480 x 270 JPEG, or null |
| `screenshots` | JPEGs, at most 1280 px wide; the first is the thumbnail's source |
| `downloads` | all versions' downloads together; null when the build could not read them |
| `added`, `updated` | dates (YYYY-MM-DD) of the first and the latest version |
| `latest` | the newest version's `version` |
| `versions[]` | newest first; older versions stay downloadable |
| `versions[].version` | the version (numbers with dots, maybe `-suffix`; compared part by part) |
| `versions[].api` | the mod.json `api` (lowest Mod API version it needs) |
| `versions[].min_game_version` | the oldest game release it runs on |
| `versions[].url` | the zip; it never changes, nor does its content |
| `versions[].sha256`, `size` | of the zip |
| `versions[].date` | when it was published |
| `versions[].changes` | what changed (Markdown), may be empty |
| `versions[].requires`, `optional` | mod ids, from mod.json |
| `versions[].downloads` | this version's downloads, or null |

The zip holds one folder, `<id>/`, with the mod's files (`<id>/mod.json` ...), so unpacking it into the `mods`
folder gives the mod its id.

## Working on the site locally

Python 3.10 or newer; Pillow only for screenshots (`pip install -r tools/requirements.txt`).

```sh
python tools/build_site.py --offline          # builds _site/ (without --offline it asks GitHub for downloads)
cd _site && python -m http.server 8000         # then open http://localhost:8000/
python tools/validate.py SomeMod.zip           # check a zip
python tools/submission.py --parse-issue issue.md      # how an issue's text is read
python tools/submission.py --local-zip SomeMod.zip --owner LOGIN --no-github --release-dir ../releases \
    --license MIT --tags creatures --screenshot shot.png  # add a mod by hand (then upload the zip as its release)
```

## Maintainer setup

1. Create the public repo `DinoHunter213/Carnivores-Community-Mods` and push this folder to `main`.
2. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
3. **Issues → Labels**: create `submission` and `page-edit` (the forms add them; the workflows only act on issues
   that have them).
4. **Settings → Actions → General → Workflow permissions**: *Read and write permissions*, and tick *Allow GitHub
   Actions to create and approve pull requests* (the bot opens and merges its pull requests; it never approves one).
5. **Protect `main`** (Settings → Rules → Rulesets → New branch ruleset, target the default branch, active):
   *Restrict deletions*, *Block force pushes*, *Require a pull request before merging* with **0** required approvals
   (with `auto_approve` on; set 1 and *Require review from Code Owners*, with a `.github/CODEOWNERS` naming you, to
   review every upload by hand instead). Put only yourself (the *Repository admin* role) in the bypass list.
   Optionally tick *Automatically delete head branches* in Settings → General.
6. **The three example mods** in `mods/` point at releases that do not exist yet. Upload their zips (made by the same
   pipeline; they are not in the repo) as releases, then run the *Site* workflow (Actions → Site → Run workflow):

   ```sh
   gh release create extra_dinos-v1.0 extra_dinos.zip --title "Extra Dinos 1.0" --notes "Extra Dinos 1.0."
   # and the same for extra_guns-v1.0 and creature_labels-v2.0
   ```

   Until a version's release is published, the site leaves it out.
7. **Comments (optional)**: enable Discussions (Settings → General → Features), install the
   [giscus app](https://github.com/apps/giscus) on the repo, get the ids from https://giscus.app and fill the
   `giscus` block of `site.json` (`repo`, `repo_id`, `category`, `category_id`). Comments then show on every mod's page
   (they load giscus's script from giscus.app; nothing else on the site loads anything from elsewhere).

### Reviewing by hand (only with `auto_approve` off, or a pull request the bot could not merge)

- **Where you hear about it**: watch the repo, or list the open pull requests.
- **What to look at**: the pull request's text. The page preview (is the description fine, are the screenshots
  real screenshots of the mod?), the checks (all ticked; notes are worth reading), the files (unusual types, replaced
  game files, the Lua files: the pull request links the draft release, where you download the zip to read them)
  and, for an update, what changed since the last version and the uploader's notes.
- **Deciding**: *Merge* to approve (the release is published and the site rebuilt within minutes). To ask for
  changes, comment or request changes; the uploader edits the issue and the pull request updates. *Close* to reject;
  say why in a comment first.
- Two pull requests for the same mod (a page edit and an update) can conflict: merge one, then ask the other's
  uploader to edit their issue, which rebuilds the pull request on the new `main`.
- `tools/gamefiles.json` is regenerated by a maintainer from their own installed copies of the games when a game
  update brings new files (names, sizes and sha256 only).
- To add a new Mod API version, add it to `api_versions` (and `game_versions`) in `site.json`.

## License

The site's code (`tools/`, `site/`, `.github/`) is under the MIT license ([LICENSE](LICENSE)). Each mod is made and
licensed by its author: its license is on its page and in its entry. Not affiliated with or endorsed by Tatem Games.
