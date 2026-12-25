#!/usr/bin/env python3
"""A git pre-push hook: only tools/publish.py pushes to GitHub.

publish.py runs the site checks, then pushes with CASM_PUBLISH_OBJECTS set to
the objects it checked. The hook refuses every other push to a remote whose
name or URL holds "github". Install it once per clone, as a copy:

    hook=$(git rev-parse --git-path hooks/pre-push) && rm -f "$hook" && cp tools/pre_push.py "$hook" && chmod 755 "$hook"
"""

import os
import sys


def main():
    remote, url = sys.argv[1], sys.argv[2]
    if "github" not in f"{remote} {url}".lower():
        return
    checked = os.environ.get("CASM_PUBLISH_OBJECTS", "").split()
    # One line per ref to update: local ref, local object, remote ref, remote object.
    for line in sys.stdin:
        if line.split()[1] not in checked:
            sys.exit("pre-push: push to GitHub with make publish, which runs the site checks first.")


if __name__ == "__main__":
    main()
