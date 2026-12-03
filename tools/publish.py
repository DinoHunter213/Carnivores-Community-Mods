#!/usr/bin/env python3
"""Publishes the draft release of every mod version in the registry that is still a draft.

Runs after a pull request is merged (.github/workflows/publish.yml, on a push to main that touches mods/): merging is
the approval. Before publishing, the draft's zip is downloaded and its sha256 compared with the entry's, so what goes
out is exactly what was reviewed. A published version is never changed again.

    python tools/publish.py            # in GitHub Actions (GITHUB_TOKEN, GITHUB_REPOSITORY, GITHUB_SHA)
    python tools/publish.py --dry-run  # only say what it would do
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description="Publish the draft releases of approved mod versions.")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    site = common.load_site()
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("No GITHUB_TOKEN: nothing can be published from here.")
        return 0 if args.dry_run else 1
    gh = common.GitHub(site["repo"], token)
    releases = gh.releases()
    failed = 0
    for mod_id, entry in common.load_entries().items():
        for version in entry["versions"]:
            tag = common.release_tag(mod_id, version["version"])
            release = common.find_release(releases, tag, version["file"], version["sha256"])
            if release is None:
                print(f"::warning::{tag}: no release with this tag; upload {version['file']} as its asset")
                continue
            if not release["draft"]:
                continue
            asset = next((a for a in release["assets"] if a["name"] == version["file"]), None)
            if asset is None:
                print(f"::error::{tag}: the draft has no asset {version['file']}")
                failed += 1
                continue
            data = gh.download_asset(asset["id"])
            if common.sha256(data) != version["sha256"] or len(data) != version["size"]:
                print(f"::error::{tag}: the draft's zip is not the one the entry names (sha256 differs); not "
                      "published")
                failed += 1
                continue
            if args.dry_run:
                print(f"would publish {tag}")
                continue
            gh.api("PATCH", f"/releases/{release['id']}", {
                "draft": False, "tag_name": tag, "target_commitish": os.environ.get("GITHUB_SHA", "main"),
                "make_latest": "false"})
            print(f"published {tag}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
