#!/usr/bin/env python3
"""After a maintainer decided on a submission's pull request (.github/workflows/decision.yml, pull_request closed):

- merged: the issue gets a comment with the mod's page and is closed (publish.yml publishes the release; the site is
  rebuilt after it);
- closed without merging: the draft release is deleted, the issue gets a short comment and is closed.
The pull request's branch is deleted either way.

    python tools/decide.py --event "$GITHUB_EVENT_PATH"
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
from submission import BOT, delete_draft, marker  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description="Act on a merged or closed submission pull request.")
    parser.add_argument("--event", required=True)
    args = parser.parse_args(argv)
    pr = common.read_json(args.event)["pull_request"]
    meta = marker(pr)
    if not meta or pr["user"]["login"] != BOT:
        print("Not a submission pull request: nothing to do.")
        return 0
    site = common.load_site()
    gh = common.GitHub(site["repo"], os.environ["GITHUB_TOKEN"])
    issue, mod_id, tag = meta.get("issue"), meta.get("id"), meta.get("tag")
    if pr["merged"]:
        page = f"{site['base_url']}mods/{mod_id}/"
        if meta.get("kind") == "submission":
            text = (f"Approved: thank you! It is published on its page, {page}, in a few minutes (the release goes "
                    "out first, then the site is rebuilt).")
        else:
            text = f"Approved: the page {page} changes in a few minutes."
        reason = "completed"
    else:
        if tag:
            delete_draft(gh, tag)
        text = (f"Not approved this time: see the review in #{pr['number']} for why. You are welcome to submit "
                "again once it is fixed.")
        reason = "not_planned"
    if issue and issue.isdigit():
        gh.api("POST", f"/issues/{issue}/comments", {"body": text})
        gh.api("PATCH", f"/issues/{issue}", {"state": "closed", "state_reason": reason})
    try:
        gh.api("DELETE", f"/git/refs/heads/{pr['head']['ref']}")
    except common.GitHubError:
        pass  # already deleted (the repo setting does it too)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
