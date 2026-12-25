#!/usr/bin/env python3
"""Push branches, or one release tag, to the github remote after the site checks.

    python3 tools/publish.py                          # publish main
    python3 tools/publish.py --branch NAME            # a pull-request branch
    python3 tools/publish.py --branch A --branch B    # several branches, one push
    python3 tools/publish.py --tag PKG/vX.Y.Z         # a release tag on published main

It reads the commit id of each branch (or the tag object id) once, checks that
id and pushes exactly it. The checks read committed files only, so a branch
need not be checked out. Stops at the first failed step:
1. The pre-push hook is installed.
Then for each branch:
2. tools/site_guard.py and gitleaks pass over the files of its commit.
3. github/BRANCH is the commit this tool pushed last (refs/publish/BRANCH)
   or is merged into the branch.
4. For main, the commits to send are those github/main lacks. When github has
   no main, this is the first publish: main must be one commit with no parent
   whose tree is git config casm.reviewedTree. Any other branch must share
   history with published main (refs/publish/main); every commit it has that
   published main lacks is checked, so it may start from an older main.
5. The site denylist and gitleaks pass over the branch name. The denylist
   passes at every commit to send over its files, message, author and
   committer. None of these carries an AI attribution.
6. gitleaks passes over the history of the commits to send, merge commits
   included, and over their messages.
7. It names the binary files the commits add or change and asks about them.
Then:
8. It lists the commits of every branch and asks once. No branch may have
   moved. One atomic push sends them all: every branch updates or none does,
   and the push key is asked for once.

The denylist script lives outside the repository. Name it once per clone:

    git config casm.siteScan /path/to/denylist_script.py

It is run as `script REPO COMMIT` for a tree and as `script --text` with text
on stdin, and prints one "FAIL <category> <n> lines in ..." line per category.

tools/pre_push.py, installed as the pre-push hook, refuses any other push to
github.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FAIL_LINE = re.compile(r"^FAIL\s.*?\s(\d+) lines in")
# AI co-author lines and AI tool links. A human co-author line is fine.
ATTRIBUTION = re.compile(
    r"co-authored-by:[^\n]*(claude|anthropic|openai|chatgpt|codex|copilot)"  # site-guard: allow
    r"|claude-session|claude\.ai|anthropic\.com|generated with \[?claude",  # site-guard: allow
    re.IGNORECASE,
)
HOOK_INSTALL = ('hook=$(git rev-parse --git-path hooks/pre-push) && rm -f "$hook"'
                ' && cp tools/pre_push.py "$hook" && chmod 755 "$hook"')


def stop(message):
    sys.exit(f"publish: {message}")


def git(*args):
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    if result.returncode:
        stop(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout.strip()


def git_config(*args):
    """A git config value, or "" when it is unset."""
    return subprocess.run(["git", "config", *args], capture_output=True, text=True).stdout.strip()


def ref_sha(ref):
    result = subprocess.run(["git", "rev-parse", "-q", "--verify", ref], capture_output=True, text=True)
    return result.stdout.strip() or None


def is_ancestor(commit, of):
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, of]).returncode == 0


def has_parent(sha):
    # The raw object: a shallow clone hides parents from rev-list and %P.
    header = git("cat-file", "commit", sha).split("\n\n", 1)[0]
    return any(line.startswith("parent ") for line in header.splitlines())


def check_hook(root):
    """Without the hook a plain git push would skip every check below."""
    hook = Path(git("rev-parse", "--git-path", "hooks/pre-push"))
    own = Path(git("rev-parse", "--git-common-dir")).resolve() / "hooks"
    # A hooks folder anywhere else (core.hooksPath, even an empty one, or a symlink on
    # the way) can be shared with other clones: installing the hook there would replace theirs.
    if hook.parent.resolve() != own:
        stop("this clone's hooks folder is not its own .git/hooks (core.hooksPath is set, "
             "or the folder is a symlink); unset core.hooksPath or replace the link with a "
             "folder, then install the hook.")
    # A symlinked hook is shared too; the install command removes the link, not its target.
    if hook.is_symlink():
        stop(f"the pre-push hook is a symlink; put a copy of tools/pre_push.py there:\n"
             f"    {HOOK_INSTALL}")
    wanted = (root / "tools" / "pre_push.py").read_bytes()
    if not (hook.is_file() and os.access(hook, os.X_OK) and hook.read_bytes() == wanted):
        stop(f"the pre-push hook is missing or differs from tools/pre_push.py; install it with\n"
             f"    {HOOK_INSTALL}")


def denylist_script(root):
    script = git_config("--path", "casm.siteScan")
    if not script:
        stop("name the site denylist first (git config casm.siteScan /path/to/script); "
             "publishing without it is not allowed.")
    if Path(script).resolve().is_relative_to(root):
        stop("casm.siteScan must name a script outside the repository.")
    return script


def denylist_passes(script, args, text=None):
    """Run the denylist; False when a FAIL category has hits (its summary is printed)."""
    scan = subprocess.run([sys.executable, script, *args], input=text, capture_output=True, text=True)
    counts = [int(m.group(1)) for line in scan.stdout.splitlines() if (m := FAIL_LINE.match(line))]
    if any(counts):
        print(scan.stdout, end="", flush=True)
        return False
    if scan.returncode or not counts:
        stop(f"the site denylist script failed: {scan.stderr.strip() or 'it printed no FAIL lines'}")
    return True


def check_ref_name(script, ref):
    if not denylist_passes(script, ["--text"], ref):
        stop("the site denylist found site details in the branch or tag name (FAIL lines above); "
             "rename it and run again.")
    # The name is not repeated: gitleaks has redacted what it found.
    check_text_secrets("the branch or tag name", ref)


def check_attribution(what, text):
    if ATTRIBUTION.search(text):
        stop(f"{what} carries an AI attribution line or link; remove it and run again.")


def check_commits(script, root, commits):
    """Scan each commit's files, message and identities, oldest first: a stop names the commit."""
    for sha in commits:
        name = git("log", "-1", "--format=%h %s", sha)
        if not denylist_passes(script, [str(root), sha]):
            stop(f"the site denylist found site details at {name} (FAIL lines above); "
                 "drop them from that commit with git rebase -i and run again.")
        text = git("show", "-s", "--format=%an <%ae>%n%cn <%ce>%n%B", sha)
        if not denylist_passes(script, ["--text"], text):
            stop(f"the site denylist found site details in the message, author or committer of {name} "
                 "(FAIL lines above); reword or re-author it with git rebase -i and run again.")
        check_attribution(f"commit {name}", text)
    print(f"Site denylist: no site details in {len(commits)} commits.", flush=True)


def check_first_publish(sha, commits):
    """The first publish sends one parentless commit that holds the reviewed tree."""
    if len(commits) != 1:
        stop(f"the first publish sends one root commit, and main has {len(commits)} commits. "
             "Make a root commit from the reviewed tree first.")
    if has_parent(sha):
        stop("the first publish sends a commit with no parent, and main has one.")
    reviewed = git_config("casm.reviewedTree")
    if not reviewed:
        stop("set the reviewed tree first: git config casm.reviewedTree <tree id>.")
    tree = git("rev-parse", f"{sha}^{{tree}}")
    if tree != reviewed:
        stop(f"the tree of main ({tree}) is not the reviewed tree ({reviewed}).")


def check_files(root, sha, branch):
    """Run site_guard and gitleaks over the files of commit sha, unpacked with git archive."""
    if not shutil.which("gitleaks"):
        stop("gitleaks is not on PATH; install it and run again.")
    entries = git("ls-tree", "-r", "-z", sha).split("\0")
    names = [entry.split("\t", 1)[1] for entry in entries if entry and entry.split()[1] == "blob"]
    with tempfile.TemporaryDirectory(prefix="publish-") as tree_dir:  # under $TMPDIR
        tree = subprocess.run(["git", "archive", sha], check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", tree_dir], check=True, input=tree)
        # export-ignore in .gitattributes leaves a file out of the archive, not out of the push.
        missing = [name for name in names if not os.path.lexists(os.path.join(tree_dir, name))]
        if missing:
            stop(f"git archive left out {len(missing)} files of {branch}, so they cannot be checked "
                 f"(export-ignore in .gitattributes?): {', '.join(missing[:5])}")
        # This clone's guard, which main has reviewed, not the branch's own copy.
        guard = [sys.executable, str(root / "tools" / "site_guard.py"), *names]
        if names and subprocess.run(guard, cwd=tree_dir).returncode:
            stop(f"site_guard found site details in {branch} (listed above); "
                 "remove them, commit, and run again.")
        if subprocess.run(["gitleaks", "dir", "--redact=100", "--no-banner", tree_dir]).returncode:
            stop(f"gitleaks found secrets in the files of {branch} (listed above); "
                 "remove them and run again.")


def check_history(span):
    """gitleaks over the history of span. git log shows no diff for a merge commit
    unless asked, so each merge is scanned as its diff from its first parent."""
    history = ["gitleaks", "git", "--redact=100", "--no-banner",
               f"--log-opts=--diff-merges=first-parent {span}", "."]
    if subprocess.run(history).returncode:
        stop("gitleaks found secrets in the commits to push (listed above); "
             "drop them from those commits with git rebase -i and run again.")
    messages = git("log", "--format=%an <%ae>%n%cn <%ce>%n%B", span)
    check_text_secrets("a commit message, author or committer", messages)


def check_text_secrets(what, text):
    """gitleaks git reads diffs only, so messages, tag text and ref names are scanned here."""
    if not shutil.which("gitleaks"):
        stop("gitleaks is not on PATH; install it and run again.")
    if subprocess.run(["gitleaks", "stdin", "--redact=100", "--no-banner"], input=text, text=True).returncode:
        stop(f"gitleaks found a secret in {what} (listed above); reword it and run again.")


def binary_files(span):
    """Files a commit in span adds or changes that git shows as binary ("-" counts)."""
    log = git("log", "--root", "--numstat", "--no-renames", "--diff-filter=d",
              "--diff-merges=first-parent", "--format=", span)
    return list(dict.fromkeys(line[4:] for line in log.splitlines() if line.startswith("-\t-\t")))


def confirm_binaries(span):
    names = binary_files(span)
    if not names:
        return
    print("Binary files in the commits to push; open each one and check it:")
    for name in names:
        print(f"  {name}")
    if not confirm(f"Have you checked these {len(names)} binary files?"):
        stop("nothing pushed.")


def fetch_remote(branch):
    """Fetch github's BRANCH into github/BRANCH and return its sha, or None if github has none."""
    listed = subprocess.run(["git", "ls-remote", "github", f"refs/heads/{branch}"],
                            capture_output=True, text=True)
    if listed.returncode:
        stop(f"cannot read the github remote: {listed.stderr.strip()}")
    if not listed.stdout:
        return None
    git("fetch", "-q", "github", f"+refs/heads/{branch}:refs/remotes/github/{branch}")
    return listed.stdout.split()[0]


def check_remote(branch, sha):
    remote = fetch_remote(branch)
    published = ref_sha(f"refs/publish/{branch}")
    # A remote commit already merged into the branch has been reviewed.
    if remote and remote != published and not is_ancestor(remote, sha):
        stop(f"github/{branch} moved since the last publish: someone else pushed. "
             f"Review github/{branch} and merge it first.")
    # GitHub deletes a pull-request branch once it is merged, never main.
    if branch == "main" and published and not remote:
        stop(f"github has no {branch} although refs/publish/{branch} is set; check the github remote.")
    return remote


def outgoing_span(branch, sha, remote):
    """The commits to check: those github/main lacks, or on another branch every
    commit that published main lacks. That branch may start from an older main."""
    if branch == "main":
        return f"{remote}..{sha}" if remote else sha
    base = ref_sha("refs/publish/main")
    if not base:
        stop("main is not published yet (no refs/publish/main); run make publish on main first.")
    if subprocess.run(["git", "merge-base", base, sha], capture_output=True).returncode:
        stop(f"{branch} shares no history with published main (refs/publish/main); "
             "branch from main and run again.")
    return f"{base}..{sha}"


def confirm(question):
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def push(objects):
    """Push each (object id, remote ref) pair in one atomic push: every ref updates or none."""
    # The pre-push hook lets exactly these objects through.
    env = {**os.environ, "CASM_PUBLISH_OBJECTS": " ".join(object_id for object_id, _ in objects)}
    refspecs = [f"{object_id}:{ref}" for object_id, ref in objects]
    if subprocess.run(["git", "push", "--atomic", "--no-follow-tags", "github", *refspecs], env=env).returncode:
        stop("the push failed (see above); nothing was published.")


def check_branch(root, script, branch):
    """Run every check on one branch. Returns (sha, span, number of commits),
    or None when the branch has nothing to send."""
    sha = ref_sha(f"refs/heads/{branch}")
    if not sha:
        stop(f"there is no branch {branch} in this clone.")
    check_files(root, sha, branch)
    check_ref_name(script, f"refs/heads/{branch}")
    remote = check_remote(branch, sha)
    if remote == sha:
        # After GitHub merges a pull request, this records the merge as published main.
        git("update-ref", f"refs/publish/{branch}", sha)
        print(f"github/{branch} already holds {branch}; nothing to push.")
        return None
    span = outgoing_span(branch, sha, remote)
    commits = git("rev-list", "--reverse", span).splitlines()
    if not commits:
        print(f"No commits to send on {branch}; nothing to push.")
        return None
    if branch == "main" and not remote:
        check_first_publish(sha, commits)
    check_commits(script, root, commits)
    check_history(span)
    confirm_binaries(span)
    return sha, span, len(commits)


def publish_branches(root, branches):
    check_hook(root)
    script = denylist_script(root)
    ready = []
    for branch in branches:
        print(f"Checking {branch}", flush=True)
        checked = check_branch(root, script, branch)
        if checked:
            ready.append((branch, *checked))
    if not ready:
        return
    for branch, sha, span, count in ready:
        print(f"{branch}:")
        print(git("log", "--oneline", span))
    total = sum(count for *_, count in ready)
    targets = ", ".join(f"github/{branch}" for branch, *_ in ready)
    if not confirm(f"Push {total} commits to {targets}?"):
        stop("nothing pushed.")
    for branch, sha, *_ in ready:
        if ref_sha(f"refs/heads/{branch}") != sha:
            stop(f"{branch} moved during the checks; nothing pushed. Run again.")
    push([(sha, f"refs/heads/{branch}") for branch, sha, *_ in ready])
    for branch, sha, *_ in ready:
        git("update-ref", f"refs/publish/{branch}", sha)
        print(f"Published {branch} at {git('rev-parse', '--short', sha)}.")


def tag_text(tag, tag_id):
    """The tag object as text: its name, tagger and message."""
    if not tag_id or git("cat-file", "-t", tag_id) != "tag":
        stop(f"{tag} is not an annotated tag; make it with make release.")
    text = git("cat-file", "tag", tag_id)
    # The push would also send a tag that this one tags, unchecked.
    if "type commit" not in text.split("\n\n", 1)[0].splitlines():
        stop(f"{tag} does not tag a commit; make it with make release.")
    return text


def publish_tag(root, tag):
    check_hook(root)
    tag_id = ref_sha(f"refs/tags/{tag}")
    text = tag_text(tag, tag_id)
    published = ref_sha("refs/publish/main")
    if not published or not is_ancestor(f"{tag_id}^{{commit}}", published):
        stop(f"{tag} points at a commit that is not published yet; run make publish first.")
    script = denylist_script(root)
    check_ref_name(script, f"refs/tags/{tag}")
    if not denylist_passes(script, ["--text"], text):
        stop(f"the site denylist found site details in tag {tag}, its message or tagger (FAIL lines above); "
             "delete the tag, make it again and run again.")
    check_attribution(f"tag {tag}", text)
    check_text_secrets(f"tag {tag}, its message or tagger", text)
    if not confirm(f"Push tag {tag} to github?"):
        stop("nothing pushed.")
    if ref_sha(f"refs/tags/{tag}") != tag_id:
        stop(f"{tag} moved during the checks; nothing pushed. Run again.")
    push([(tag_id, f"refs/tags/{tag}")])
    print(f"Published tag {tag}.")


def main():
    parser = argparse.ArgumentParser(description="Push to the github remote after the site checks.")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--branch", action="append",
                        help="push this branch; repeat it to push several branches in one push. "
                             "A branch other than main must share history with published main")
    target.add_argument("--tag", help="push this annotated release tag instead of a branch")
    args = parser.parse_args()
    # Check the objects that get pushed: push ignores replace refs.
    os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"
    root = Path(git("rev-parse", "--show-toplevel")).resolve()
    os.chdir(root)
    if args.tag:
        publish_tag(root, args.tag)
    else:
        publish_branches(root, list(dict.fromkeys(args.branch or ["main"])))


if __name__ == "__main__":
    main()
