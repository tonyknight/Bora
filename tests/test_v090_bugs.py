"""0.9.0: the release train's Backlog_Bugs.md."""

from __future__ import annotations

import pytest

from bora.bugs import backlog_file, load_bugs, train_dir
from tests.gitrepo import PROJECT, bora, complete_ticket, git, repo, ticket_file  # noqa: F401

FEATURE = "MetadataOptimization"


def add(title="Dates shift by one day", *extra):
    result = bora("bug", "add", PROJECT, title, "--details", "Import a file.\n\nThe date is wrong.", *extra)
    assert result.exit_code == 0, result.output
    return load_bugs(backlog_file(repo_root(), PROJECT))[-1]


def repo_root():
    from pathlib import Path
    return Path.cwd()


def bugs():
    return load_bugs(backlog_file(repo_root(), PROJECT))


@pytest.mark.parametrize("path,expected", [
    ("Istanbul/Meta", "docs/ai/Istanbul"),
    ("QromaCore/Istanbul/Meta", "docs/ai/QromaCore/Istanbul"),
    ("Istanbul/~Backlog/Realm", "docs/ai/Istanbul"),
])
def test_train_root(tmp_path, path, expected):
    assert train_dir(tmp_path, path) == tmp_path / expected


def test_add_for_ticket(repo):
    bug = add("Dates shift", "--ticket", "01", "--severity", "high")
    ticket = ticket_file(repo).stem
    assert bug.id == f"{FEATURE}-{ticket[:11]}-b1"
    assert (bug.status, bug.severity) == ("open", "high")
    text = (repo / "docs/ai/Istanbul/Backlog_Bugs.md").read_text()
    assert f"ticket {ticket}" in text and "The date is wrong." in text
    assert add("Second", "--ticket", "01").id.endswith("-b2")


def test_add_without_ticket(repo):
    assert add().id == f"{FEATURE}-b1"


def test_details_required(repo):
    assert bora("bug", "add", PROJECT, "x").exit_code != 0


def test_hand_written_notes_survive(repo):
    add()
    path = backlog_file(repo, PROJECT)
    path.write_text(path.read_text() + "\n## A note of my own\n\nKeep me.\n")
    add("Another")
    assert "## A note of my own\n\nKeep me." in path.read_text()


def test_set_status(repo):
    bug = add()
    assert bora("bug", "set", PROJECT, bug.id, "wont-fix").exit_code == 0
    assert bugs()[0].status == "wont-fix"
    assert bora("bug", "set", PROJECT, bug.id, "nope").exit_code != 0
    assert bora("bug", "set", PROJECT, "missing-b9", "open").exit_code == 1


def test_fixed_needs_ticket(repo):
    bug = add()
    assert bora("bug", "set", PROJECT, bug.id, "fixed").exit_code == 1
    assert bora("bug", "set", PROJECT, bug.id, "fixed", "--by", "01").exit_code == 0
    assert ticket_file(repo).stem in bugs()[0].fixed_by


def test_move(repo):
    a, b, c = add("a"), add("b"), add("c")
    assert bora("bug", "move", PROJECT, c.id, "--first").exit_code == 0
    assert [x.title for x in bugs()] == ["c", "a", "b"]
    assert bora("bug", "move", PROJECT, a.id, "--after", b.id).exit_code == 0
    assert [x.title for x in bugs()] == ["c", "b", "a"]
    assert bora("bug", "move", PROJECT, a.id).exit_code == 1


def test_schedule_then_ticket_done_fixes(repo):
    bug = add()
    result = bora("bug", "schedule", PROJECT, bug.id)
    assert result.exit_code == 0, result.output
    path = ticket_file(repo, 2)
    assert "type: bug" in path.read_text() and "The date is wrong." in path.read_text() and bug.id in path.read_text()
    assert bugs()[0].status == "scheduled"
    bora("ticket", "set", PROJECT, path.stem, "status", "done")
    assert bugs()[0].status == "fixed"


def test_schedule_only_open(repo):
    bug = add()
    bora("bug", "schedule", PROJECT, bug.id)
    assert bora("bug", "schedule", PROJECT, bug.id).exit_code == 1


def test_schedule_in_another_feature_of_the_train(repo):
    bora("init", "Istanbul/Other", "--no-routing")
    bug = add()
    assert bora("bug", "schedule", "Istanbul/Other", bug.id).exit_code == 0
    assert "Other" in bugs()[0].fixed_by


def test_list_open_first_in_order(repo):
    a = add("alpha")
    add("beta")
    bora("bug", "set", PROJECT, a.id, "wont-fix")
    out = bora("bug", "list", PROJECT).output
    assert "beta" in out and "alpha" not in out
    assert "alpha" in bora("bug", "list", PROJECT, "--all").output


def test_carry(repo):
    a, b = add("alpha"), add("beta")
    preview = bora("bug", "carry", PROJECT, "Hamburg", a.id)
    assert preview.exit_code == 0, preview.output
    assert [x.title for x in bugs()] == ["beta"]
    moved = load_bugs(repo / "docs/ai/Hamburg/Backlog_Bugs.md")
    assert moved[0].id == a.id and moved[0].from_train == "Istanbul"
    assert "The date is wrong." in moved[0].text
    bora("bug", "set", PROJECT, b.id, "wont-fix")
    assert bora("bug", "carry", PROJECT, "Hamburg", b.id).exit_code == 1


def test_parking_folder_untouched(repo):
    parked = repo / "docs/ai/Istanbul/~Backlog/Realm"
    parked.mkdir(parents=True)
    (parked / "x.md").write_text("mine")
    add()
    assert [p.name for p in parked.parent.rglob("*")] == ["Realm", "x.md"]


def test_parallel_branches_merge(repo):
    bora("ticket", "new", PROJECT, "Two", "--no-edit")
    add("base")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "switch", "-q", "-c", "side")
    add("from side", "--ticket", "01")
    git(repo, "commit", "-qam", "side")
    git(repo, "switch", "-q", "main")
    add("from main", "--ticket", "02")
    git(repo, "commit", "-qam", "main")
    git(repo, "merge", "-q", "--no-edit", "side")
    assert sorted(b.title for b in bugs()) == ["base", "from main", "from side"]
    assert "OK" in bora("lint", PROJECT).output


def test_union_rule_only_when_docs_are_tracked(repo):
    assert not (repo / ".gitattributes").exists()
    add()
    assert "Backlog_Bugs.md merge=union" in (repo / ".gitattributes").read_text()


def test_no_union_rule_for_ignored_docs(repo):
    (repo / ".gitignore").write_text("docs/*\n")
    git(repo, "rm", "-rq", "--cached", "docs")
    add()
    assert not (repo / ".gitattributes").exists()


@pytest.mark.parametrize("old,new,message", [
    ("- **Status:** open", "- **Status:** maybe", "invalid status"),
    ("- **Status:** open", "- **Status:** open\n- **Status:** fixed", "2 Status lines"),
    ("- **Severity:** medium", "- **Severity:** huge", "invalid severity"),
    ("- **Fixed by:**", "- **Fixed by:** MetadataOptimization, ticket 20200101-01-x", "unknown ticket"),
    ("# Bug backlog", "<<<<<<< HEAD\n# Bug backlog", "conflict"),
])
def test_lint(repo, old, new, message):
    add()
    path = backlog_file(repo, PROJECT)
    path.write_text(path.read_text().replace(old, new, 1))
    result = bora("lint", PROJECT)
    assert result.exit_code == 1 and message in result.output


def test_lint_duplicate_id(repo):
    add()
    path = backlog_file(repo, PROJECT)
    text = path.read_text()
    path.write_text(text + "\n" + text[text.index("## Meta"):])
    assert "duplicate" in bora("lint", PROJECT).output


def test_commit_fixes_needs_fixed_entry(repo):
    bug = add("Dates", "--ticket", "01")
    (repo / "app.py").write_text("x")
    git(repo, "add", "-A")
    args = ("commit", PROJECT, "01", "--agent", "Claude Code", "--partial", "Fix dates", "--fixes", bug.id)
    result = bora(*args)
    assert result.exit_code == 1 and "fixed" in result.output
    bora("bug", "set", PROJECT, bug.id, "fixed", "--by", "01")
    git(repo, "add", "-A")
    assert bora(*args).exit_code == 0
    assert f"Fixes: {bug.id}" in git(repo, "log", "-1", "--format=%B")
