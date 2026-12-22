"""The release train's bug backlog: one Backlog_Bugs.md beside the features.

Each bug is a Markdown section, appended when it is found. File order is the
backlog order. Everything Bora does not recognise is left exactly as written.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .branch import ref_component
from .git import GitError, git_ok, run_git
from .lint import LintIssue
from .paths import parse_project_path, project_name
from .ticket import Ticket

FILENAME = "Backlog_Bugs.md"
STATUSES = ("open", "scheduled", "fixed", "wont-fix")
SEVERITIES = ("critical", "high", "medium", "low")
UNION_RULE = f"{FILENAME} merge=union"

_HEADER = """# Bug backlog

Bugs discovered while working on this release train, in order. New entries go
at the end. Use `bora dev bug` to update them.
"""
_HEADING_RE = re.compile(r"^## (?P<id>\S+-b\d+): (?P<title>.+?)[ \t]*$", re.MULTILINE)
_ANY_H2_RE = re.compile(r"^## ", re.MULTILINE)
_TICKET_REF_RE = re.compile(r"^(?P<feature>.+), ticket (?P<ticket>\S+)$")
_CONFLICT_RE = re.compile(r"^(<{7} |={7}$|>{7} )", re.MULTILINE)


class BugError(ValueError):
    """The backlog cannot be changed as asked."""


@dataclass
class Bug:
    id: str
    title: str
    text: str  # the whole section, heading included

    def values(self, name: str) -> list[str]:
        found = re.findall(rf"^- \*\*{re.escape(name)}:\*\*[ \t]*(.*?)[ \t]*$", self.text, re.MULTILINE)
        return [str(v) for v in found]

    def field(self, name: str) -> str:
        return next(iter(self.values(name)), "")

    def set_field(self, name: str, value: str) -> None:
        line = f"- **{name}:** {value}".rstrip()
        pattern = re.compile(rf"^- \*\*{re.escape(name)}:\*\*.*$", re.MULTILINE)
        if pattern.search(self.text):
            self.text = pattern.sub(lambda _: line, self.text, count=1)
        else:
            last = list(re.finditer(r"^- \*\*[^*]+:\*\*.*$", self.text, re.MULTILINE))
            at = last[-1].end() if last else self.text.index("\n")
            self.text = f"{self.text[:at]}\n{line}{self.text[at:]}"

    @property
    def status(self) -> str:
        return self.field("Status")

    @property
    def severity(self) -> str:
        return self.field("Severity")

    @property
    def fixed_by(self) -> str:
        return self.field("Fixed by")

    @property
    def from_train(self) -> str:
        return self.field("From train")

    @property
    def details(self) -> str:
        lines = self.text.split("\n")[1:]
        return "\n".join(x for x in lines if not re.match(r"^- \*\*[^*]+:\*\*", x)).strip()


# ---- locations -------------------------------------------------------------


def train_dir(root: Path, project_path: str) -> Path:
    """The release train root: the parent of the feature, skipping ``~`` folders."""
    parents = list(parse_project_path(project_path))[:-1]
    while len(parents) > 1 and parents[-1].startswith("~"):
        parents.pop()
    return root.joinpath("docs", "ai", *parents)


def backlog_file(root: Path, project_path: str) -> Path:
    return train_dir(root, project_path) / FILENAME


def other_train(root: Path, project_path: str, train: str) -> Path:
    """A sibling release train of this project's train."""
    if not train.strip() or "/" in train or "\\" in train or train.startswith((".", "~")):
        raise BugError(f"{train!r} is not a release train name")
    return train_dir(root, project_path).parent / train


# ---- reading and writing ---------------------------------------------------


def _split(text: str) -> list[str | Bug]:
    """Split into Bora's bug sections and any other text, in order."""
    parts: list[str | Bug] = []
    starts = [m.start() for m in _ANY_H2_RE.finditer(text)]
    bounds = [0, *starts, len(text)]
    for begin, end in zip(bounds, bounds[1:]):
        chunk = text[begin:end]
        match = _HEADING_RE.match(chunk)
        if match:
            parts.append(Bug(match["id"], match["title"], chunk))
        elif parts and isinstance(parts[-1], Bug) and not chunk.startswith("## "):
            parts[-1].text += chunk
        elif chunk:
            parts.append(chunk)
    return parts


def _read(path: Path) -> list[str | Bug]:
    return _split(path.read_text(encoding="utf-8") if path.is_file() else _HEADER)


def _write(path: Path, parts: list[str | Bug]) -> None:
    chunks = [(p.text if isinstance(p, Bug) else p).strip("\n") for p in parts]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n\n".join(c for c in chunks if c) + "\n", encoding="utf-8")


def load_bugs(path: Path) -> list[Bug]:
    return [p for p in _read(path) if isinstance(p, Bug)]


def _find(parts: list[str | Bug], bug_id: str) -> Bug:
    for part in parts:
        if isinstance(part, Bug) and part.id == bug_id:
            return part
    raise BugError(f"no bug {bug_id} in this release train's backlog")


def ticket_ref(project_path: str, ticket_id: str) -> str:
    return f"{project_name(parse_project_path(project_path))}, ticket {ticket_id}"


def _share_merges(root: Path, path: Path) -> bool:
    """Let parallel branches append to the file. True if the rule was added."""
    if not path.resolve().is_relative_to(root.resolve()):
        return False  # gitignored docs, linked from the main checkout
    rel = path.relative_to(root).as_posix()
    if not git_ok(root, "rev-parse", "--git-dir") or git_ok(root, "check-ignore", "-q", rel):
        return False
    try:
        if run_git(root, "check-attr", "merge", "--", rel).strip().endswith(": union"):
            return False
    except GitError:
        return False
    attributes = root / ".gitattributes"
    text = attributes.read_text(encoding="utf-8") if attributes.exists() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    attributes.write_text(f"{text}{UNION_RULE}\n", encoding="utf-8")
    return True


# ---- changes ---------------------------------------------------------------


def add_bug(
    root: Path, project_path: str, title: str, *, details: str, severity: str = "medium", ticket_id: str = ""
) -> tuple[Bug, bool]:
    """Append a bug. Also returns whether .gitattributes changed."""
    title = " ".join(title.split())
    if not title or not details.strip():
        raise BugError("a bug needs a title and details")
    # A second-level heading would end the entry early.
    details = re.sub(r"^## ", "### ", details.strip(), flags=re.MULTILINE)
    path = backlog_file(root, project_path)
    parts = _read(path)
    name = project_name(parse_project_path(project_path))
    prefix = ref_component(name)
    if ticket_id:
        prefix += "-" + "-".join(ticket_id.split("-")[:2])
    used = [
        int(m.group(1)) for p in parts if isinstance(p, Bug)
        if (m := re.fullmatch(rf"{re.escape(prefix)}-b(\d+)", p.id))
    ]
    bug_id = f"{prefix}-b{max(used, default=0) + 1}"
    found = f"{date.today().isoformat()}, " + (ticket_ref(project_path, ticket_id) if ticket_id else name)
    bug = Bug(bug_id, title, (
        f"## {bug_id}: {title}\n\n"
        f"- **Status:** open\n- **Severity:** {severity}\n- **Found:** {found}\n- **Fixed by:**\n\n"
        f"{details}\n"
    ))
    _write(path, [*parts, bug])
    return bug, _share_merges(root, path)


def set_status(root: Path, project_path: str, bug_id: str, status: str, *, by: str = "") -> Bug:
    if status not in STATUSES:
        raise BugError(f"invalid status {status!r}; expected one of {', '.join(STATUSES)}")
    path = backlog_file(root, project_path)
    parts = _read(path)
    bug = _find(parts, bug_id)
    if status in ("fixed", "scheduled") and not (by or bug.fixed_by):
        raise BugError(f"{status} needs the ticket: --by <ticket-id>")
    bug.set_field("Status", status)
    if by:
        bug.set_field("Fixed by", by)
    elif status in ("open", "wont-fix"):
        bug.set_field("Fixed by", "")
    _write(path, parts)
    return bug


def close_scheduled(root: Path, project_path: str, ticket_id: str) -> list[Bug]:
    """Mark bugs fixed once the ticket scheduled for them is done."""
    path = backlog_file(root, project_path)
    if not path.is_file():
        return []
    parts, reference = _read(path), ticket_ref(project_path, ticket_id)
    closed = [p for p in parts if isinstance(p, Bug) and p.status == "scheduled" and p.fixed_by == reference]
    for bug in closed:
        bug.set_field("Status", "fixed")
    if closed:
        _write(path, parts)
    return closed


def move_bug(root: Path, project_path: str, bug_id: str, *, first: bool = False, after: str = "") -> None:
    path = backlog_file(root, project_path)
    parts = _read(path)
    bug = _find(parts, bug_id)
    if first == bool(after):
        raise BugError("say where: --first or --after <bug-id>")
    if after == bug_id:
        raise BugError("a bug cannot be moved after itself")
    anchor = None if first else _find(parts, after)
    parts = [p for p in parts if p is not bug]
    if anchor is not None:
        at = next(i for i, p in enumerate(parts) if p is anchor) + 1
    else:
        at = next((i for i, p in enumerate(parts) if isinstance(p, Bug)), len(parts))
    parts.insert(at, bug)
    _write(path, parts)


def carry_bugs(root: Path, project_path: str, train: str, bug_ids: list[str]) -> tuple[Path, list[Bug]]:
    """Move chosen open bugs to another train, noting where they came from."""
    source = backlog_file(root, project_path)
    target = other_train(root, project_path, train) / FILENAME
    if target == source:
        raise BugError("the bugs are already in that release train")
    parts, target_parts = _read(source), _read(target)
    chosen = [_find(parts, bug_id) for bug_id in dict.fromkeys(bug_ids)]
    existing = {p.id for p in target_parts if isinstance(p, Bug)}
    for bug in chosen:
        if bug.status != "open":
            raise BugError(f"{bug.id} is {bug.status}; only open bugs carry over")
        if bug.id in existing:
            raise BugError(f"{bug.id} is already in {train}")
        if not bug.from_train:
            bug.set_field("From train", source.parent.name)
    # Write the destination first, so a failure cannot lose a bug.
    _write(target, [*target_parts, *chosen])
    _write(source, [p for p in parts if not any(p is bug for bug in chosen)])
    _share_merges(root, target)
    return target, chosen


# ---- lint ------------------------------------------------------------------


def lint_bugs(root: Path, project_path: str) -> list[LintIssue]:
    path = backlog_file(root, project_path)
    if not path.is_file():
        return []
    issues: list[LintIssue] = []

    def error(message: str) -> None:
        issues.append(LintIssue(path, "error", message))

    if _CONFLICT_RE.search(path.read_text(encoding="utf-8")):
        error("unresolved merge conflict markers")
    seen: set[str] = set()
    for bug in load_bugs(path):
        if bug.id in seen:
            error(f"duplicate bug id: {bug.id}")
        seen.add(bug.id)
        for name in ("Status", "Severity"):
            count = len(bug.values(name))
            if count != 1:
                error(f"{bug.id} has {count} {name} lines")
        if bug.status not in STATUSES:
            error(f"{bug.id} has an invalid status: {bug.status!r}")
        if bug.severity not in SEVERITIES:
            error(f"{bug.id} has an invalid severity: {bug.severity!r}")
        if bug.status in ("scheduled", "fixed") and not bug.fixed_by:
            error(f"{bug.id} is {bug.status} but names no ticket")
        reference = _TICKET_REF_RE.match(bug.fixed_by)
        if bug.fixed_by and not _ticket_exists(path.parent, reference):
            error(f"{bug.id} names an unknown ticket: {bug.fixed_by}")
    return issues


def _ticket_exists(train: Path, reference: re.Match[str] | None) -> bool:
    if reference is None:
        return False
    folders = [train / reference["feature"], *train.glob(f"~*/{reference['feature']}")]
    return any((f / "tickets" / f"{reference['ticket']}.md").is_file() for f in folders)


def schedule_body(ticket: Ticket, bug: Bug) -> None:
    """Fill a new ticket's Description from the bug."""
    match = re.search(r"^## Description[ \t]*$\n(.*?)(?=^## )", ticket.body, re.MULTILINE | re.DOTALL)
    if match:
        text = f"\nFixes backlog bug {bug.id}.\n\n{bug.details}\n\n"
        ticket.body = ticket.body[: match.start(1)] + text + ticket.body[match.end(1):]


def feature_bugs(root: Path, project_path: str) -> list[Bug]:
    """Bugs this feature found or fixed."""
    name = project_name(parse_project_path(project_path))
    path = backlog_file(root, project_path)
    pattern = re.compile(rf"(?:^|, ){re.escape(name)}(?:, ticket |$)")
    return [b for b in load_bugs(path) if pattern.search(b.field("Found")) or pattern.search(b.fixed_by)]


