"""Tests for tools/publish.py, with a local bare repo as the github remote.

The site denylist and gitleaks are small fake scripts, so no test reads site
files or needs gitleaks installed. The fake denylist finds SITE_DETAIL in the
tree at the commit it is given, or in the text on stdin with --text; the fake
gitleaks finds LEAKED_TOKEN in the files, in text on stdin, or in a line that
the history it is given adds.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
SCAN = """\
import subprocess
import sys
if sys.argv[1] == "--text":
    found = int("SITE_DETAIL" in sys.stdin.read())
else:
    grep = subprocess.run(["git", "-C", sys.argv[1], "grep", "-q", "SITE_DETAIL", sys.argv[2], "--"])
    if grep.returncode > 1:
        sys.exit("git grep failed")
    found = int(grep.returncode == 0)
print(f"FAIL   host              {found} lines in    {found} files")
print("REVIEW site name          0 lines in    0 files")
sys.exit(found)
"""
GITLEAKS = """\
#!/bin/sh
for arg; do
    case $arg in --log-opts=*) log_opts=${arg#--log-opts=} ;; esac
    last=$arg
done
if [ "$1" = dir ]; then
    ! grep -rq LEAKED_TOKEN "$last"
elif [ "$1" = stdin ]; then
    ! grep -q LEAKED_TOKEN
else
    ! git log -p $log_opts | grep -q "^+.*LEAKED_TOKEN"
fi
"""
PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"
INSTALL_HOOK = ('hook=$(git rev-parse --git-path hooks/pre-push) && rm -f "$hook"'
                ' && cp tools/pre_push.py "$hook" && chmod 755 "$hook"')


def git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return result.stdout.strip()


def ref(repo, name):
    result = subprocess.run(["git", "-C", str(repo), "rev-parse", "-q", "--verify", name],
                            capture_output=True, text=True)
    return result.stdout.strip() or None


def commit(repo, name, data="data\n"):
    path = repo / name
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", f"Add {name}")
    return git(repo, "rev-parse", "HEAD")


def remove(repo, name):
    git(repo, "rm", "-q", name)
    git(repo, "commit", "-q", "-m", f"Remove {name}")


def merge_adding(repo, name, data):
    """Merge a side branch into main; the merge commit itself adds name."""
    git(repo, "switch", "-q", "-c", "side")
    commit(repo, "side.txt")
    git(repo, "switch", "-q", "main")
    commit(repo, "main.txt")
    git(repo, "merge", "-q", "--no-commit", "side")
    (repo / name).write_text(data)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", "Merge side")
    return git(repo, "rev-parse", "HEAD")


def write_script(path, text):
    path.write_text(text)
    path.chmod(0o755)


def publish(repo, *args, answer="y\n"):
    return subprocess.run([sys.executable, "tools/publish.py", *args], cwd=repo, input=answer,
                          capture_output=True, text=True)


@pytest.fixture
def github(tmp_path):
    path = tmp_path / "github.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(path)], check=True)
    return path


@pytest.fixture
def repo(tmp_path, github, monkeypatch):
    """A clone with the publish tools, the fakes, github as its remote, the
    pre-push hook, and its one commit's tree set as the reviewed tree."""
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_script(bin_dir / "gitleaks", GITLEAKS)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    (tmp_path / "scan.py").write_text(SCAN)

    path = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    (path / "tools").mkdir()
    for name in ("publish.py", "pre_push.py", "site_guard.py"):
        shutil.copy(TOOLS / name, path / "tools" / name)
    git(path, "add", "tools")
    git(path, "commit", "-q", "-m", "Start")
    git(path, "remote", "add", "github", str(github))
    git(path, "config", "casm.siteScan", str(tmp_path / "scan.py"))
    git(path, "config", "casm.reviewedTree", git(path, "rev-parse", "HEAD^{tree}"))
    # The pre-push hook, installed as CONTRIBUTING.md says.
    subprocess.run(INSTALL_HOOK, shell=True, cwd=path, check=True)
    return path


@pytest.fixture
def hooked(repo):
    return repo


@pytest.fixture
def published(repo, github):
    """The repo after its first publish; returns the published commit."""
    assert publish(repo).returncode == 0
    return ref(repo, "HEAD")


@pytest.mark.parametrize("args", [(), ("--branch", "main")])
def test_first_publish_pushes_and_records(repo, github, args):
    result = publish(repo, *args)
    assert result.returncode == 0, result.stderr
    assert "Push 1 commits to github/main? [y/N]" in result.stdout
    head = ref(repo, "HEAD")
    assert ref(github, "main") == head
    assert ref(repo, "refs/publish/main") == head


def test_first_publish_of_two_commits_refused(repo, github):
    commit(repo, "a.txt")
    git(repo, "config", "casm.reviewedTree", git(repo, "rev-parse", "HEAD^{tree}"))
    result = publish(repo)
    assert result.returncode == 1
    assert "one root commit, and main has 2 commits" in result.stderr
    assert ref(github, "main") is None


def test_first_publish_of_a_commit_with_a_parent_refused(repo, github, tmp_path):
    commit(repo, "a.txt")
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow)], check=True)
    git(shallow, "remote", "add", "github", str(github))
    git(shallow, "config", "casm.siteScan", str(tmp_path / "scan.py"))
    git(shallow, "config", "casm.reviewedTree", git(shallow, "rev-parse", "HEAD^{tree}"))
    subprocess.run(INSTALL_HOOK, shell=True, cwd=shallow, check=True)
    result = publish(shallow)
    assert result.returncode == 1
    assert "a commit with no parent" in result.stderr
    assert ref(github, "main") is None


def test_first_publish_without_reviewed_tree_refused(repo, github):
    git(repo, "config", "--unset", "casm.reviewedTree")
    result = publish(repo)
    assert result.returncode == 1
    assert "git config casm.reviewedTree" in result.stderr
    assert ref(github, "main") is None


def test_first_publish_of_another_tree_refused(repo, github):
    git(repo, "config", "casm.reviewedTree", "0" * 40)
    result = publish(repo)
    assert result.returncode == 1
    assert "is not the reviewed tree" in result.stderr
    assert ref(github, "main") is None


def test_second_publish_sends_the_new_commit(repo, github, published):
    head = commit(repo, "a.txt")
    result = publish(repo)
    assert result.returncode == 0, result.stderr
    assert "Push 1 commits to github/main?" in result.stdout
    assert ref(github, "main") == head
    assert ref(repo, "refs/publish/main") == head


def test_head_moved_during_checks_refused(repo, github, published, tmp_path):
    commit(repo, "a.txt")
    write_script(tmp_path / "bin" / "gitleaks", "#!/bin/sh\ngit commit -q --allow-empty -m moved\n")
    result = publish(repo)
    assert result.returncode == 1
    assert "main moved during the checks" in result.stderr
    assert ref(github, "main") == published
    assert ref(repo, "refs/publish/main") == published


def test_branch_push_sends_no_tags(repo, github):
    git(repo, "config", "push.followTags", "true")
    git(repo, "tag", "-a", "pkg/v1.0.0", "-m", "pkg 1.0.0")
    assert publish(repo).returncode == 0
    assert ref(github, "main") == ref(repo, "HEAD")
    assert ref(github, "refs/tags/pkg/v1.0.0") is None


def test_uncommitted_files_are_neither_checked_nor_pushed(repo, github):
    (repo / "hosts.txt").write_text("server " + ".".join(["10", "0", "0", "7"]) + "\n")
    result = publish(repo)
    assert result.returncode == 0, result.stderr
    assert ref(github, "main") == ref(repo, "HEAD")
    assert git(github, "ls-tree", "-r", "--name-only", "main").splitlines() == [
        "tools/pre_push.py", "tools/publish.py", "tools/site_guard.py"]


def test_branch_need_not_be_checked_out(repo, github):
    main = ref(repo, "HEAD")
    git(repo, "switch", "-q", "-c", "feature")
    commit(repo, "a.txt")
    result = publish(repo)
    assert result.returncode == 0, result.stderr
    assert ref(github, "main") == main
    assert ref(github, "feature") is None


def test_unknown_branch_refused(repo, github, published):
    result = publish(repo, "--branch", "nosuch")
    assert result.returncode == 1
    assert "there is no branch nosuch" in result.stderr


def test_file_left_out_of_the_archive_refused(repo, github, published):
    commit(repo, ".gitattributes", "key.txt export-ignore\n")
    commit(repo, "key.txt", "LEAKED_TOKEN\n")
    result = publish(repo)
    assert result.returncode == 1
    assert "git archive left out 1 files of main" in result.stderr
    assert ref(github, "main") == published


def test_remote_moved_refused_until_merged(repo, github, published, tmp_path):
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(github), str(other)], check=True)
    theirs = commit(other, "theirs.txt")
    git(other, "push", "-q", "origin", "main")
    commit(repo, "ours.txt")

    result = publish(repo)
    assert result.returncode == 1
    assert "someone else pushed" in result.stderr
    assert ref(github, "main") == theirs

    git(repo, "merge", "-q", "--no-edit", "github/main")
    result = publish(repo)
    assert result.returncode == 0, result.stderr
    assert ref(github, "main") == ref(repo, "HEAD")


def test_declined_prompt_pushes_nothing(repo, github):
    result = publish(repo, answer="n\n")
    assert result.returncode == 1
    assert ref(github, "main") is None
    assert ref(repo, "refs/publish/main") is None


def test_unset_site_scan_refused(repo, github):
    git(repo, "config", "--unset", "casm.siteScan")
    result = publish(repo)
    assert result.returncode == 1
    assert "casm.siteScan" in result.stderr
    assert ref(github, "main") is None


def test_site_scan_finding_refused(repo, github, published):
    commit(repo, "site.txt", "SITE_DETAIL\n")
    result = publish(repo)
    assert result.returncode == 1
    assert "site denylist found site details at" in result.stderr
    assert "Add site.txt" in result.stderr
    assert ref(github, "main") == published


def test_site_detail_added_then_removed_refused(repo, github, published):
    commit(repo, "a.txt")
    added = commit(repo, "site.txt", "SITE_DETAIL\n")
    remove(repo, "site.txt")
    result = publish(repo)
    assert result.returncode == 1
    assert f"at {added[:7]}" in result.stderr
    assert "Add site.txt" in result.stderr
    assert ref(github, "main") == published


def test_site_detail_added_by_a_merge_then_removed_refused(repo, github, published):
    merge = merge_adding(repo, "site.txt", "SITE_DETAIL\n")
    remove(repo, "site.txt")
    result = publish(repo)
    assert result.returncode == 1
    assert f"at {merge[:7]}" in result.stderr
    assert "Merge side" in result.stderr
    assert ref(github, "main") == published


def test_site_detail_hidden_by_a_replace_ref_refused(repo, github, published):
    added = commit(repo, "site.txt", "SITE_DETAIL\n")
    remove(repo, "site.txt")
    git(repo, "replace", added, published)
    result = publish(repo)
    assert result.returncode == 1
    assert "site denylist found site details at" in result.stderr
    assert ref(github, "main") == published


@pytest.mark.parametrize("args", [
    ("-m", "Fix SITE_DETAIL reader"),
    ("-m", "Fix the reader", "-m", "It read from SITE_DETAIL."),
    ("-m", "Fix the reader", "--author", "SITE_DETAIL <a@example.com>"),
])
def test_site_detail_in_commit_metadata_refused(repo, github, published, args):
    (repo / "a.txt").write_text("data\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-q", *args)
    result = publish(repo)
    assert result.returncode == 1
    assert "in the message, author or committer of" in result.stderr
    assert ref(github, "main") == published


# The addresses are joined from parts so that they do not sit in the tree.
@pytest.mark.parametrize("args", [
    ("-m", "Fix the reader", "-m", "Co-Authored-By: " + "Cl" + "aude <a@example.com>"),
    ("-m", "Fix the reader", "-m", "co-authored-by: Chat" + "GPT <a@example.com>"),
    ("-m", "Fix the reader", "-m", "Generated with [" + "Cl" + "aude Code](https://example.com)"),
    ("-m", "Fix the reader", "-m", "Claude" + "-Session: 1"),
    ("-m", "Fix the reader", "-m", "See https://" + ".".join(["claude", "ai"]) + "/x"),
    ("-m", "Fix the reader", "--author", "Bot <bot@" + ".".join(["anthropic", "com"]) + ">"),
])
def test_attribution_in_commit_metadata_refused(repo, github, published, args):
    (repo / "a.txt").write_text("data\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-q", *args)
    result = publish(repo)
    assert result.returncode == 1
    assert "carries an AI attribution" in result.stderr
    assert ref(github, "main") == published


def test_site_detail_in_branch_name_refused(repo, github):
    git(repo, "switch", "-q", "-c", "SITE_DETAIL-fix")
    result = publish(repo, "--branch", "SITE_DETAIL-fix")
    assert result.returncode == 1
    assert "site details in the branch or tag name" in result.stderr
    assert "SITE_DETAIL" not in result.stderr
    assert git(github, "for-each-ref") == ""


def test_site_detail_in_tag_name_refused(repo, github, published):
    # The tag object names pkg/v1.0.0, so only the ref name carries the detail.
    git(repo, "tag", "-a", "pkg/v1.0.0", "-m", "pkg 1.0.0")
    git(repo, "update-ref", "refs/tags/SITE_DETAIL/v1.0.0", "refs/tags/pkg/v1.0.0")
    result = publish(repo, "--tag", "SITE_DETAIL/v1.0.0")
    assert result.returncode == 1
    assert "site details in the branch or tag name" in result.stderr
    assert "SITE_DETAIL" not in result.stderr
    assert ref(github, "refs/tags/SITE_DETAIL/v1.0.0") is None


def test_secret_in_branch_name_refused(repo, github):
    git(repo, "switch", "-q", "-c", "LEAKED_TOKEN-fix")
    result = publish(repo, "--branch", "LEAKED_TOKEN-fix")
    assert result.returncode == 1
    assert "gitleaks found a secret in the branch or tag name" in result.stderr
    assert "LEAKED_TOKEN" not in result.stderr
    assert git(github, "for-each-ref") == ""


def test_secret_in_tag_name_refused(repo, github, published):
    git(repo, "tag", "-a", "pkg/v1.0.0", "-m", "pkg 1.0.0")
    git(repo, "update-ref", "refs/tags/LEAKED_TOKEN/v1.0.0", "refs/tags/pkg/v1.0.0")
    result = publish(repo, "--tag", "LEAKED_TOKEN/v1.0.0")
    assert result.returncode == 1
    assert "gitleaks found a secret in the branch or tag name" in result.stderr
    assert "LEAKED_TOKEN" not in result.stderr
    assert ref(github, "refs/tags/LEAKED_TOKEN/v1.0.0") is None


@pytest.mark.parametrize("script, message", [
    ("import sys\nsys.exit('git grep failed')\n", "git grep failed"),
    ("print('nothing')\n", "it printed no FAIL lines"),
])
def test_failing_site_scan_refused(repo, github, published, tmp_path, script, message):
    (tmp_path / "broken.py").write_text(script)
    git(repo, "config", "casm.siteScan", str(tmp_path / "broken.py"))
    commit(repo, "a.txt")
    result = publish(repo)
    assert result.returncode == 1
    assert f"the site denylist script failed: {message}" in result.stderr
    assert ref(github, "main") == published


def test_site_guard_finding_refused(repo, github):
    commit(repo, "hosts.txt", "server " + ".".join(["10", "0", "0", "7"]) + "\n")
    result = publish(repo)
    assert result.returncode == 1
    assert "site_guard found site details" in result.stderr
    assert ref(github, "main") is None


def test_gitleaks_finding_refused(repo, github, published):
    commit(repo, "key.txt", "LEAKED_TOKEN\n")
    result = publish(repo)
    assert result.returncode == 1
    assert "gitleaks found secrets in the files of main" in result.stderr
    assert ref(github, "main") == published


def test_secret_added_then_removed_refused(repo, github, published):
    commit(repo, "key.txt", "LEAKED_TOKEN\n")
    remove(repo, "key.txt")
    result = publish(repo)
    assert result.returncode == 1
    assert "gitleaks found secrets in the commits to push" in result.stderr
    assert ref(github, "main") == published


def test_secret_added_by_a_merge_then_removed_refused(repo, github, published):
    merge_adding(repo, "key.txt", "LEAKED_TOKEN\n")
    remove(repo, "key.txt")
    result = publish(repo)
    assert result.returncode == 1
    assert "gitleaks found secrets in the commits to push" in result.stderr
    assert ref(github, "main") == published


def test_merged_branch_publishes(repo, github, published):
    merge_adding(repo, "a.txt", "data\n")
    result = publish(repo)
    assert result.returncode == 0, result.stderr
    assert "no site details in 3 commits" in result.stdout
    assert ref(github, "main") == ref(repo, "HEAD")


def test_clean_range_of_commits_publishes(repo, github, published):
    for name in ("a.txt", "b.txt", "c.txt"):
        commit(repo, name)
    result = publish(repo)
    assert result.returncode == 0, result.stderr
    assert "no site details in 3 commits" in result.stdout
    assert "Push 3 commits to github/main?" in result.stdout
    assert ref(github, "main") == ref(repo, "HEAD")


def test_binary_files_named_and_asked(repo, github, published):
    commit(repo, "plot.png", PNG)
    result = publish(repo, answer="n\n")
    assert result.returncode == 1
    assert "  plot.png\n" in result.stdout
    assert "Have you checked these 1 binary files? [y/N]" in result.stdout
    assert "Push 1 commits" not in result.stdout
    assert ref(github, "main") == published

    result = publish(repo, answer="y\ny\n")
    assert result.returncode == 0, result.stderr
    assert ref(github, "main") == ref(repo, "HEAD")


def test_binary_file_added_then_removed_is_named(repo, github, published):
    commit(repo, "plot.png", PNG)
    remove(repo, "plot.png")
    result = publish(repo, answer="n\n")
    assert result.returncode == 1
    assert "  plot.png\n" in result.stdout
    assert ref(github, "main") == published


def test_tag_on_unpublished_commit_refused(repo, github, published):
    commit(repo, "a.txt")
    git(repo, "tag", "-a", "pkg/v1.0.0", "-m", "pkg 1.0.0")
    result = publish(repo, "--tag", "pkg/v1.0.0")
    assert result.returncode == 1
    assert "not published yet" in result.stderr
    assert ref(github, "refs/tags/pkg/v1.0.0") is None


def test_tag_on_published_commit_pushed(repo, github, published):
    git(repo, "tag", "-a", "pkg/v1.0.0", "-m", "pkg 1.0.0")
    result = publish(repo, "--tag", "pkg/v1.0.0")
    assert result.returncode == 0, result.stderr
    assert ref(github, "refs/tags/pkg/v1.0.0") == ref(repo, "refs/tags/pkg/v1.0.0")


def test_lightweight_tag_refused(repo, github, published):
    git(repo, "tag", "pkg/v1.0.0")
    result = publish(repo, "--tag", "pkg/v1.0.0")
    assert result.returncode == 1
    assert "is not an annotated tag" in result.stderr
    assert ref(github, "refs/tags/pkg/v1.0.0") is None


def test_tag_of_a_tag_refused(repo, github, published):
    git(repo, "tag", "-a", "inner", "-m", "SITE_DETAIL")
    git(repo, "tag", "-a", "pkg/v1.0.0", "-m", "pkg 1.0.0", "inner")
    result = publish(repo, "--tag", "pkg/v1.0.0")
    assert result.returncode == 1
    assert "does not tag a commit" in result.stderr
    assert ref(github, "refs/tags/pkg/v1.0.0") is None
    assert ref(github, "refs/tags/inner") is None


@pytest.mark.parametrize("message, error", [
    ("pkg 1.0.0 for SITE_DETAIL", "site denylist found site details in tag"),
    ("pkg 1.0.0\n\nClaude" + "-Session: x", "carries an AI attribution"),
])
def test_tag_message_checked(repo, github, published, message, error):
    git(repo, "tag", "-a", "pkg/v1.0.0", "-m", message)
    result = publish(repo, "--tag", "pkg/v1.0.0")
    assert result.returncode == 1
    assert error in result.stderr
    assert ref(github, "refs/tags/pkg/v1.0.0") is None


@pytest.mark.parametrize("name, email, error", [
    ("SITE_DETAIL", "test@example.com", "site denylist found site details in tag"),
    ("Bot", "bot@" + ".".join(["anthropic", "com"]), "carries an AI attribution"),
])
def test_tagger_checked(repo, github, published, monkeypatch, name, email, error):
    monkeypatch.setenv("GIT_COMMITTER_NAME", name)
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", email)
    git(repo, "tag", "-a", "pkg/v1.0.0", "-m", "pkg 1.0.0")
    result = publish(repo, "--tag", "pkg/v1.0.0")
    assert result.returncode == 1
    assert error in result.stderr
    assert ref(github, "refs/tags/pkg/v1.0.0") is None


def test_tag_moved_during_checks_refused(repo, github, published, tmp_path):
    git(repo, "tag", "-a", "pkg/v1.0.0", "-m", "pkg 1.0.0")
    moving_scan = "import subprocess\n" \
        "subprocess.run(['git', 'tag', '-f', '-a', 'pkg/v1.0.0', '-m', 'moved'], check=True)\n" + SCAN
    (tmp_path / "scan.py").write_text(moving_scan)
    result = publish(repo, "--tag", "pkg/v1.0.0")
    assert result.returncode == 1
    assert "moved during the checks" in result.stderr
    assert ref(github, "refs/tags/pkg/v1.0.0") is None


def test_human_co_author_publishes(repo, github, published):
    (repo / "a.txt").write_text("data\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-q", "-m", "Fix the reader", "-m", "Co-authored-by: Someone <a@example.com>")
    result = publish(repo)
    assert result.returncode == 0, result.stderr
    assert ref(github, "main") == ref(repo, "HEAD")


def test_secret_in_commit_message_refused(repo, github, published):
    (repo / "a.txt").write_text("data\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-q", "-m", "Fix the reader", "-m", "token LEAKED_TOKEN")
    result = publish(repo)
    assert result.returncode == 1
    assert "gitleaks found a secret in a commit message" in result.stderr
    assert ref(github, "main") == published


def test_secret_in_tag_message_refused(repo, github, published):
    git(repo, "tag", "-a", "pkg/v1.0.0", "-m", "pkg 1.0.0 LEAKED_TOKEN")
    result = publish(repo, "--tag", "pkg/v1.0.0")
    assert result.returncode == 1
    assert "gitleaks found a secret in tag pkg/v1.0.0" in result.stderr
    assert ref(github, "refs/tags/pkg/v1.0.0") is None


@pytest.mark.parametrize("hook", [None, "#!/bin/sh\nexit 0\n"])
def test_missing_or_changed_hook_refused(repo, github, hook):
    path = repo / git(repo, "rev-parse", "--git-path", "hooks/pre-push")
    if hook is None:
        path.unlink()
    else:
        path.write_text(hook)
    result = publish(repo)
    assert result.returncode == 1
    assert "the pre-push hook is missing or differs" in result.stderr
    assert git(github, "for-each-ref") == ""


def test_symlinked_hook_refused(repo, github, tmp_path):
    shared = tmp_path / "shared-pre-push"
    shutil.copy(TOOLS / "pre_push.py", shared)
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.unlink()
    hook.symlink_to(shared)
    result = publish(repo)
    assert result.returncode == 1
    assert "the pre-push hook is a symlink" in result.stderr
    assert INSTALL_HOOK in result.stderr
    assert git(github, "for-each-ref") == ""


def test_symlinked_hooks_folder_refused(repo, github, tmp_path):
    shared = tmp_path / "shared-hooks"
    hooks = repo / ".git" / "hooks"
    hooks.rename(shared)
    hooks.symlink_to(shared)
    result = publish(repo)
    assert result.returncode == 1
    assert "is not its own .git/hooks" in result.stderr
    assert INSTALL_HOOK not in result.stderr
    assert git(github, "for-each-ref") == ""


def test_shared_hooks_path_refused(repo, github, tmp_path):
    shared = tmp_path / "shared-hooks"
    shared.mkdir()
    git(repo, "config", "core.hooksPath", str(shared))
    result = publish(repo)
    assert result.returncode == 1
    assert "is not its own .git/hooks" in result.stderr
    assert INSTALL_HOOK not in result.stderr
    assert git(github, "for-each-ref") == ""


def test_empty_hooks_path_refused(repo, github):
    git(repo, "config", "core.hooksPath", "")
    result = publish(repo)
    assert result.returncode == 1
    assert "is not its own .git/hooks" in result.stderr
    assert INSTALL_HOOK not in result.stderr
    assert git(github, "for-each-ref") == ""


def test_hooks_path_naming_the_clones_own_folder_accepted(repo, github):
    git(repo, "config", "core.hooksPath", str(repo / ".git" / "hooks"))
    result = publish(repo)
    assert result.returncode == 0, result.stderr
    assert ref(github, "main") == ref(repo, "HEAD")


def test_hook_install_replaces_a_symlink_and_keeps_its_target(repo, github, tmp_path):
    shared = tmp_path / "shared-pre-push"
    shared.write_text("#!/bin/sh\nexit 0\n")
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.unlink()
    hook.symlink_to(shared)
    subprocess.run(INSTALL_HOOK, shell=True, cwd=repo, check=True)
    assert shared.read_text() == "#!/bin/sh\nexit 0\n"
    assert not hook.is_symlink()
    result = publish(repo)
    assert result.returncode == 0, result.stderr
    assert ref(github, "main") == ref(repo, "HEAD")


def test_pull_request_branch_sends_commits_after_main(repo, github, published):
    git(repo, "switch", "-q", "-c", "fix")
    commit(repo, "a.txt")
    head = commit(repo, "b.txt")
    result = publish(repo, "--branch", "fix")
    assert result.returncode == 0, result.stderr
    assert "no site details in 2 commits" in result.stdout
    assert "Push 2 commits to github/fix?" in result.stdout
    assert ref(github, "fix") == head
    assert ref(github, "main") == published
    assert ref(repo, "refs/publish/fix") == head


def test_pull_request_branch_updated(repo, github, published):
    git(repo, "switch", "-q", "-c", "fix")
    commit(repo, "a.txt")
    assert publish(repo, "--branch", "fix").returncode == 0
    head = commit(repo, "b.txt")
    result = publish(repo, "--branch", "fix")
    assert result.returncode == 0, result.stderr
    assert ref(github, "fix") == head


def test_pull_request_branch_without_commits_pushes_nothing(repo, github, published):
    git(repo, "switch", "-q", "-c", "fix")
    result = publish(repo, "--branch", "fix")
    assert result.returncode == 0, result.stderr
    assert "No commits to send" in result.stdout
    assert ref(github, "fix") is None


def test_pull_request_branch_before_main_published_refused(repo, github):
    git(repo, "switch", "-q", "-c", "fix")
    commit(repo, "a.txt")
    result = publish(repo, "--branch", "fix")
    assert result.returncode == 1
    assert "main is not published yet" in result.stderr
    assert git(github, "for-each-ref") == ""


def test_pull_request_branch_without_published_main_refused(repo, github, published):
    git(repo, "checkout", "-q", "--orphan", "fix")
    git(repo, "commit", "-q", "-m", "Start again")
    result = publish(repo, "--branch", "fix")
    assert result.returncode == 1
    assert "shares no history with published main" in result.stderr
    assert ref(github, "fix") is None


def test_pull_request_branch_checks_every_commit_after_main(repo, github, published):
    git(repo, "switch", "-q", "-c", "fix")
    added = commit(repo, "site.txt", "SITE_DETAIL\n")
    remove(repo, "site.txt")
    result = publish(repo, "--branch", "fix")
    assert result.returncode == 1
    assert f"at {added[:7]}" in result.stderr
    assert ref(github, "fix") is None


def test_pull_request_branch_secret_in_history_refused(repo, github, published):
    git(repo, "switch", "-q", "-c", "fix")
    commit(repo, "key.txt", "LEAKED_TOKEN\n")
    remove(repo, "key.txt")
    result = publish(repo, "--branch", "fix")
    assert result.returncode == 1
    assert "gitleaks found secrets in the commits to push" in result.stderr
    assert ref(github, "fix") is None


def test_pull_request_branch_moved_on_github_refused(repo, github, published, tmp_path):
    git(repo, "switch", "-q", "-c", "fix")
    commit(repo, "a.txt")
    assert publish(repo, "--branch", "fix").returncode == 0
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", "-b", "fix", str(github), str(other)], check=True)
    theirs = commit(other, "theirs.txt")
    git(other, "push", "-q", "origin", "fix")
    commit(repo, "b.txt")
    result = publish(repo, "--branch", "fix")
    assert result.returncode == 1
    assert "someone else pushed" in result.stderr
    assert ref(github, "fix") == theirs


def test_pull_request_branch_deleted_on_github_published_again(repo, github, published):
    git(repo, "switch", "-q", "-c", "fix")
    commit(repo, "a.txt")
    assert publish(repo, "--branch", "fix").returncode == 0
    git(github, "branch", "-q", "-D", "fix")
    head = commit(repo, "b.txt")
    result = publish(repo, "--branch", "fix")
    assert result.returncode == 0, result.stderr
    assert ref(github, "fix") == head


def test_pull_request_merged_on_github_becomes_published_main(repo, github, published, tmp_path):
    git(repo, "switch", "-q", "-c", "fix")
    commit(repo, "a.txt")
    assert publish(repo, "--branch", "fix").returncode == 0
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(github), str(other)], check=True)
    git(other, "merge", "-q", "--no-ff", "-m", "Merge fix", "origin/fix")
    git(other, "push", "-q", "origin", "main")
    git(repo, "switch", "-q", "main")
    git(repo, "pull", "-q", "--ff-only", "github", "main")

    result = publish(repo)
    assert result.returncode == 0, result.stderr
    assert "already holds main" in result.stdout
    assert ref(repo, "refs/publish/main") == ref(github, "main")
    git(repo, "tag", "-a", "pkg/v1.0.0", "-m", "pkg 1.0.0")
    result = publish(repo, "--tag", "pkg/v1.0.0")
    assert result.returncode == 0, result.stderr


def test_pull_request_branch_from_an_older_published_main(repo, github, published):
    git(repo, "switch", "-q", "-c", "fix")
    git(repo, "switch", "-q", "main")
    commit(repo, "a.txt")
    assert publish(repo).returncode == 0
    git(repo, "switch", "-q", "fix")
    head = commit(repo, "b.txt")
    result = publish(repo, "--branch", "fix")
    assert result.returncode == 0, result.stderr
    assert "Push 1 commits to github/fix?" in result.stdout
    assert ref(github, "fix") == head


def branches_from_main(repo, *names):
    """One branch per name, each with one new commit on main; returns their commits."""
    heads = []
    for name in names:
        git(repo, "switch", "-q", "-c", name, "main")
        heads.append(commit(repo, f"{name}.txt"))
    git(repo, "switch", "-q", "main")
    return heads


def test_several_branches_checked_and_pushed_together(repo, github, published):
    one, two = branches_from_main(repo, "fix-one", "fix-two")
    result = publish(repo, "--branch", "fix-one", "--branch", "fix-two")
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("[y/N]") == 1
    assert "Push 2 commits to github/fix-one, github/fix-two?" in result.stdout
    assert (ref(github, "fix-one"), ref(github, "fix-two")) == (one, two)
    assert (ref(repo, "refs/publish/fix-one"), ref(repo, "refs/publish/fix-two")) == (one, two)


def test_one_failing_branch_pushes_none(repo, github, published):
    branches_from_main(repo, "fix-one")
    git(repo, "switch", "-q", "-c", "fix-two", "main")
    commit(repo, "site.txt", "SITE_DETAIL\n")
    git(repo, "switch", "-q", "main")
    result = publish(repo, "--branch", "fix-one", "--branch", "fix-two")
    assert result.returncode == 1
    assert "site denylist found site details at" in result.stderr
    assert ref(github, "fix-one") is None
    assert ref(github, "fix-two") is None


def test_push_of_several_branches_is_atomic(repo, github, published):
    branches_from_main(repo, "fix-one", "fix-two")
    write_script(github / "hooks" / "update", '#!/bin/sh\n[ "$1" != refs/heads/fix-two ]\n')
    result = publish(repo, "--branch", "fix-one", "--branch", "fix-two")
    assert result.returncode == 1
    assert "the push failed" in result.stderr
    assert ref(github, "fix-one") is None
    assert ref(repo, "refs/publish/fix-one") is None


def test_hook_refuses_an_object_publish_did_not_name(hooked, github, monkeypatch):
    git(hooked, "branch", "other", "main")
    git(hooked, "switch", "-q", "other")
    commit(hooked, "a.txt")
    monkeypatch.setenv("CASM_PUBLISH_OBJECTS", ref(hooked, "main"))
    result = subprocess.run(["git", "-C", str(hooked), "push", "--atomic", "github", "main", "other"],
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "push to GitHub with make publish" in result.stderr
    assert git(github, "for-each-ref") == ""


@pytest.mark.parametrize("target", ["github", "url"])
def test_plain_push_to_github_refused_by_the_hook(hooked, github, target):
    remote = "github" if target == "github" else str(github)
    result = subprocess.run(["git", "-C", str(hooked), "push", remote, "main"], capture_output=True, text=True)
    assert result.returncode != 0
    assert "push to GitHub with make publish" in result.stderr
    assert ref(github, "main") is None


def test_push_of_another_object_refused_by_the_hook(hooked, github, monkeypatch):
    monkeypatch.setenv("CASM_PUBLISH_OBJECTS", "0" * 40)
    result = subprocess.run(["git", "-C", str(hooked), "push", "github", "main"], capture_output=True, text=True)
    assert result.returncode != 0
    assert "push to GitHub with make publish" in result.stderr
    assert ref(github, "main") is None


def test_publish_passes_the_hook(hooked, github):
    result = publish(hooked)
    assert result.returncode == 0, result.stderr
    assert ref(github, "main") == ref(hooked, "HEAD")
    git(hooked, "tag", "-a", "pkg/v1.0.0", "-m", "pkg 1.0.0")
    result = publish(hooked, "--tag", "pkg/v1.0.0")
    assert result.returncode == 0, result.stderr
    assert ref(github, "refs/tags/pkg/v1.0.0") == ref(hooked, "refs/tags/pkg/v1.0.0")


def test_hook_lets_other_remotes_through(hooked, tmp_path):
    site = tmp_path / "site.git"
    subprocess.run(["git", "init", "-q", "--bare", str(site)], check=True)
    git(hooked, "remote", "add", "site", str(site))
    git(hooked, "push", "-q", "site", "main")
    assert ref(site, "main") == ref(hooked, "HEAD")
