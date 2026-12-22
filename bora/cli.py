"""CLI entry point and subcommands."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

import click

from . import __version__
from .branch import BranchError, infer_branch, use_branch
from . import bugs as backlog
from .context import assemble_context, estimate_tokens
from .create import create_ticket
from .git import SUBJECT_LIMIT, CommitError, GitError, commit_ticket, run_git
from . import worktree as worktrees
from .hook import install_hook
from .history import lint_commits
from .lint import lint_all
from .probe import ProbeError, probe_models, strip_userinfo
from .report import build_completion_report
from .paths import (
    AGENTS_FILE,
    ProjectPathError,
    VALID_PRIORITIES,
    VALID_STATUSES,
    VALID_TYPES,
    discover_project_file,
    find_repo_root,
    parse_project_path,
    parse_tags,
    project_dir,
    project_file,
    project_name,
    project_tickets_dir,
    require_repo_root,
    requirements_file,
    split_trailing_tags,
    status_file,
)
from .profile import read_profile, require_profile, write_profile
from .upgrade import agents_template_is_stale, apply_upgrade, inspect_upgrade
from .plan import (
    VALID_PLAN_STATUSES,
    extract_plan_section,
    next_open_task_id,
    parse_plan_tasks,
    set_current_task_line,
    set_plan_status_line,
    set_task_checkbox,
)
from .writer_chapter import create_chapter
from .writer_init import init_writer_project
from .writer_skill import install_obsidian, uninstall_obsidian
from .writer_status import compile_status as compile_write_status
from .skill import TOOLS, install as install_skill, list_status as skill_list_status, uninstall as uninstall_skill
from .status import write_status_md
from .templates import AGENTS_MD, REQUIREMENTS_MD_TEMPLATE, render_project_frontmatter, render_project_md
from .ticket import find_ticket, load_all_tickets, parse_ticket
from .routing import (
    MATCH_MATCHED,
    VALID_TIERS,
    ProjectRouting,
    RoutingConfigError,
    briefing_frontmatter,
    load_routing_file,
    match_tier,
    project_is_routing_opted_in,
    resolve_effective_routing,
    resolve_session,
    routing_cache_for_host,
    write_routing_file,
)


# =============================================================================
# Helpers
# =============================================================================


def _open_in_editor(path: Path) -> None:
    editor = os.environ.get("EDITOR") or os.environ.get("VISUAL")
    if not editor or not sys.stdin.isatty():
        return
    if not shutil.which(editor.split()[0]):
        return
    try:
        subprocess.run([*editor.split(), str(path)], check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def _regenerate_status(root: Path, project_path: Optional[str] = None, *, quiet: bool = False) -> None:
    if not project_path:
        return
    path = write_status_md(root, project_path)
    if not quiet:
        try:
            rel = path.relative_to(root)
        except ValueError:
            rel = path
        click.echo(f"Status.md updated → {rel}", err=True)


def _install_hook(root: Path) -> None:
    result = install_hook(root)
    if result.action == "installed":
        click.echo("Installed the commit-msg hook (keeps agents out of commit authorship).")
    elif result.action == "blocked":
        click.echo(f"Note: {result.advice}", err=True)


def _warn_stale_agents(root: Path) -> None:
    if agents_template_is_stale(root):
        click.echo(
            f"Note: AGENTS.md is not in sync with bora {__version__}. "
            "Run `bora dev upgrade`.",
            err=True,
        )


def _dev_project(project_path: str) -> tuple[Path, str]:
    root = require_repo_root()
    _warn_stale_agents(root)
    try:
        segments = parse_project_path(project_path)
    except ProjectPathError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)
    directory = project_dir(root, project_path)
    name = project_name(segments)
    if not directory.is_dir() or discover_project_file(directory, name) is None:
        click.echo(
            f"Error: missing project briefing for {project_path}; "
            f"expected '(YYYY-MM-DD) {name}.md'",
            err=True,
        )
        sys.exit(1)
    return root, project_path


def _print_lint_issues(issues, root: Path, header: Optional[str] = None) -> bool:
    if not issues:
        return False
    if header:
        click.echo(header, err=True)
    has_errors = False
    for issue in issues:
        click.echo(issue.format(root), err=True)
        if issue.severity == "error":
            has_errors = True
    return has_errors


_TOOL_CHOICES = sorted(TOOLS.keys()) + ["all"]


def _resolve_tools(*names: str):
    seen: dict[str, object] = {}
    for raw in names:
        key = raw.lower()
        if key == "all":
            for t in TOOLS.values():
                seen.setdefault(t.key, t)
        else:
            seen.setdefault(key, TOOLS[key])
    return list(seen.values())


def _project_root_or_none(project: bool) -> Optional[Path]:
    if not project:
        return None
    return require_repo_root()


def _stdin_is_tty() -> bool:
    return sys.stdin.isatty()


def _get_skip_flag(ctx: click.Context) -> bool:
    """Walk up the context chain to find skip_profile_check from the root."""
    obj = ctx.obj
    if isinstance(obj, dict):
        return obj.get("skip_profile_check", False)
    return False


def _parse_init_path_and_tags(project_path: str, tags_option: Optional[str]) -> tuple[str, Optional[list[str]]]:
    path, trailing = split_trailing_tags(project_path)
    if tags_option and trailing:
        click.echo("Error: pass tags via --tags or trailing [brackets], not both.", err=True)
        sys.exit(1)
    raw_tags = tags_option or trailing
    parsed = parse_tags(raw_tags) if raw_tags else None
    segments = parse_project_path(path)
    if parsed is not None and len(parsed) != len(segments):
        click.echo(
            f"Error: --tags has {len(parsed)} values but path has {len(segments)} segments.",
            err=True,
        )
        sys.exit(1)
    return path, parsed


# =============================================================================
# Root group — profile-aware help filtering
# =============================================================================


class _ProfileAwareGroup(click.Group):
    """Root Click group with profile-aware help filtering and expanded command listing."""

    def list_commands(self, ctx: click.Context):
        commands = super().list_commands(ctx)
        root = find_repo_root()
        if root is None:
            return commands
        data = read_profile(root)
        if data is None:
            return commands
        profile = data.get("profile")
        if profile == "dev":
            return [c for c in commands if c != "write"]
        if profile == "write":
            return [c for c in commands if c != "dev"]
        return commands

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        root = find_repo_root()
        profile = None
        if root:
            data = read_profile(root)
            if data:
                profile = data.get("profile")
        if profile != "write":
            self._format_profile_section(ctx, formatter, "dev", "Dev Profile Commands")
        if profile != "dev":
            self._format_profile_section(ctx, formatter, "write", "Write Profile Commands")

    def _format_profile_section(
        self,
        ctx: click.Context,
        formatter: click.HelpFormatter,
        group_name: str,
        section_title: str,
    ) -> None:
        group = self.commands.get(group_name)
        if group is None:
            return
        visible = [
            (name, group.commands[name])
            for name in group.list_commands(ctx)
            if name in group.commands and not group.commands[name].hidden
        ]
        if not visible:
            return
        col_width = max(len(f"{group_name} {name}") for name, _ in visible)
        limit = max(formatter.width - col_width - 6, 20)
        rows = [
            (f"{group_name} {name}", cmd.get_short_help_str(limit=limit))
            for name, cmd in visible
        ]
        with formatter.section(section_title):
            formatter.write_dl(rows)


@click.group(cls=_ProfileAwareGroup, context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(version=__version__, prog_name="bora")
@click.option(
    "--skip-profile-check",
    is_flag=True,
    default=False,
    hidden=True,
    help="Bypass profile locking (advanced users only).",
)
@click.pass_context
def main(ctx: click.Context, skip_profile_check: bool) -> None:
    """A structured collaboration framework for human-AI projects.

    Use 'bora dev' for software development projects (tickets, context,
    lint) or 'bora write' for creative writing projects (chapters, status).
    Run any command with -h for full details.
    """
    ctx.ensure_object(dict)
    ctx.obj["skip_profile_check"] = skip_profile_check


# =============================================================================
# dev group
# =============================================================================


@main.group()
@click.pass_context
def dev(ctx: click.Context) -> None:
    """Dev profile commands (tickets, status, lint, context, skills)."""
    if ctx.invoked_subcommand == "init":
        return
    root = find_repo_root()
    if root is not None:
        require_profile(root, "dev", skip_check=_get_skip_flag(ctx))


# =============================================================================
# dev init
# =============================================================================


@dev.command("init")
@click.argument("project_path")
@click.option("--tags", default=None, help="CSV labels matching path segments.")
@click.option("--force", is_flag=True, help="Overwrite existing scaffold files.")
@click.option(
    "--routing/--no-routing",
    "routing_opt_in",
    default=None,
    help="Opt this project into cost-efficiency routing (default: no).",
)
def dev_init(
    project_path: str,
    tags: Optional[str],
    force: bool,
    routing_opt_in: Optional[bool],
) -> None:
    """Scaffold a hierarchical dev project under docs/ai/<project_path>/.

    PROJECT_PATH is required (Codebase/Target/Project, depth >= 2).
    Creates a dated project briefing, a dated Requirements file,
    Status.md, and tickets/ inside that path. Writes root AGENTS.md
    only if it does not already exist (use --force to overwrite it).
    """
    try:
        path, parsed_tags = _parse_init_path_and_tags(project_path, tags)
    except ProjectPathError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)

    root = Path.cwd()
    briefing = project_file(root, path)
    reqs = requirements_file(root, path)
    status = status_file(root, path)
    tickets = project_tickets_dir(root, path)

    if not force:
        existing = [p for p in (briefing, reqs, status) if p.exists()]
        if existing:
            click.echo("Refusing to overwrite existing files:", err=True)
            for p in existing:
                click.echo(f"  {p.relative_to(root)}", err=True)
            click.echo("Use --force to overwrite.", err=True)
            sys.exit(1)

    write_profile(root, "dev")
    click.echo("Created .bora/profile.json")

    agents = root / AGENTS_FILE
    if not agents.exists() or force:
        agents.write_text(AGENTS_MD, encoding="utf-8")
        click.echo(f"Created {AGENTS_FILE}")

    tickets.mkdir(parents=True, exist_ok=True)
    gitkeep = tickets / ".gitkeep"
    if not gitkeep.exists():
        gitkeep.write_text("", encoding="utf-8")

    if routing_opt_in is None:
        if _stdin_is_tty():
            routing_opt_in = click.confirm(
                "Use cost-efficiency routing for this project?",
                default=False,
            )
        else:
            routing_opt_in = False

    segments = parse_project_path(path)
    name = project_name(segments)
    today = date.today().isoformat()
    hierarchy = list(segments)
    briefing.write_text(
        render_project_md(hierarchy, parsed_tags, today, routing=routing_opt_in),
        encoding="utf-8",
    )
    reqs_body = REQUIREMENTS_MD_TEMPLATE.split("---", 2)[-1].format(project_name=name)
    reqs.write_text(
        render_project_frontmatter(hierarchy, parsed_tags, today) + reqs_body,
        encoding="utf-8",
    )
    write_status_md(root, path)

    click.echo(f"Created {briefing.relative_to(root)}")
    click.echo(f"Created {reqs.relative_to(root)}")
    click.echo(f"Created {status.relative_to(root)}")
    click.echo(f"Created {tickets.relative_to(root)}")
    _install_hook(root)
    if routing_opt_in:
        stub = ProjectRouting(
            version=1,
            host=None,
            synced=None,
            source=None,
            tiers={tier: None for tier in VALID_TIERS},
            pinned=[],
            available=[],
            unmatched_aliases={},
        )
        write_routing_file(root, path, stub)
        routing_path = briefing.parent / "routing.yaml"
        click.echo(f"Created {routing_path.relative_to(root)}")
        if not (root / ".bora" / "models.yaml").exists():
            click.echo(
                "Note: add .bora/models.yaml with ordered aliases per tier. "
                "Session resolve will ask until that file exists."
            )

    click.echo("\nDev project scaffolded. Next steps:")
    click.echo(f"  1. Edit {briefing.relative_to(root)}")
    click.echo("     (or point your AI agent at it) so it describes what you're building.")
    click.echo("  2. Discuss architecture with the agent. Approve the Requirements file")
    click.echo("     when it looks right. Do not create tickets yourself.")
    click.echo('  3. Tell the agent to go. It will:')
    click.echo("       - create tickets from the Requirements Tasks Breakdown")
    click.echo("       - work in a worktree named after the release train and feature")
    click.echo("       - for each ticket: plan, TDD, verify, then review")
    click.echo("       - show completed vs remaining after each ticket")
    click.echo("         (it will not ask \"should I continue?\")")
    click.echo("       - when the board is done, offer merge, PR, or keep")
    click.echo("\n  You run bora for setup (init, skill install, upgrade).")
    click.echo("  The agent runs ticket, plan, status, and lint commands.")
    click.echo("  If skills are not installed yet: bora dev skill install all")


# =============================================================================
# dev project
# =============================================================================


@dev.command("project", hidden=True)
@click.argument("args", nargs=-1)
def dev_project(args: tuple[str, ...]) -> None:
    """Removed in 0.4.5 — use bora dev init <path> --tags ..."""
    click.echo(
        "bora dev project is removed in 0.4.5 — use bora dev init <path> --tags ...",
        err=True,
    )
    sys.exit(1)


# =============================================================================
# dev ticket
# =============================================================================


@dev.group()
def ticket() -> None:
    """Create, update, list, and search tickets."""


@ticket.command("new")
@click.argument("project_path")
@click.argument("title")
@click.option(
    "--type", "ticket_type",
    type=click.Choice(sorted(VALID_TYPES)),
    default="feature", show_default=True,
)
@click.option("--priority", type=click.Choice(sorted(VALID_PRIORITIES)), default="medium", show_default=True)
@click.option("--parent", default="", help="Parent ticket id (for child tickets).")
@click.option("--no-edit", is_flag=True, help="Don't open the new ticket in $EDITOR.")
def ticket_new(project_path: str, title: str, ticket_type: str, priority: str, parent: str, no_edit: bool) -> None:
    """Create a new ticket in a project's tickets/ directory."""
    root, project_path = _dev_project(project_path)
    tdir = project_tickets_dir(root, project_path)
    if parent:
        parent_ticket = find_ticket(tdir, parent)
        if parent_ticket is None:
            click.echo(f"Error: parent ticket not found: {parent}", err=True)
            sys.exit(1)
        parent = parent_ticket.id
    path = create_ticket(tdir, title=title, ticket_type=ticket_type, priority=priority, parent=parent)
    click.echo(f"Created {path.relative_to(root)}")
    if not no_edit:
        _open_in_editor(path)
    _regenerate_status(root, project_path)


@ticket.command("list")
@click.argument("project_path")
@click.option("--status", type=click.Choice(sorted(VALID_STATUSES)), help="Filter by status.")
@click.option("--type", "ticket_type", type=click.Choice(sorted(VALID_TYPES)), help="Filter by type.")
@click.option("--priority", type=click.Choice(sorted(VALID_PRIORITIES)), help="Filter by priority.")
@click.option("--blocked", is_flag=True, help="Show only tickets with unfinished dependencies.")
def ticket_list(project_path: str, status: Optional[str], ticket_type: Optional[str], priority: Optional[str], blocked: bool) -> None:
    """List tickets in a table."""
    root, project_path = _dev_project(project_path)
    tickets = load_all_tickets(project_tickets_dir(root, project_path))

    if status:
        tickets = [t for t in tickets if t.status == status]
    if ticket_type:
        tickets = [t for t in tickets if t.type == ticket_type]
    if priority:
        tickets = [t for t in tickets if t.priority == priority]
    if blocked:
        from .lint import get_blocked_tickets
        blocked_ids = set(get_blocked_tickets(tickets).keys())
        tickets = [t for t in tickets if t.id in blocked_ids]

    if not tickets:
        click.echo("No tickets match.")
        return

    rows = [(t.id, t.status, t.priority, t.type, t.title) for t in tickets]
    headers = ("ID", "STATUS", "PRIORITY", "TYPE", "TITLE")
    widths = [max(len(headers[i]), max(len(row[i]) for row in rows)) for i in range(len(headers))]
    widths[-1] = min(widths[-1], 60)

    def fmt(row):
        return "  ".join(
            (cell if i == len(row) - 1 else cell.ljust(widths[i]))
            if len(cell) <= widths[i]
            else cell[:widths[i] - 1] + "…"
            for i, cell in enumerate(row)
        )

    click.echo(fmt(headers))
    click.echo("  ".join("-" * w for w in widths))
    for row in rows:
        click.echo(fmt(row))


@ticket.command("show")
@click.argument("project_path")
@click.argument("ticket_id")
def ticket_show(project_path: str, ticket_id: str) -> None:
    """Print a ticket's full contents (fuzzy id match)."""
    root, project_path = _dev_project(project_path)
    t = find_ticket(project_tickets_dir(root, project_path), ticket_id)
    if t is None:
        click.echo(f"No ticket matched: {ticket_id}", err=True)
        sys.exit(1)
    click.echo(t.path.read_text(encoding="utf-8"))


@ticket.command("set")
@click.argument("project_path")
@click.argument("ticket_id")
@click.argument("field")
@click.argument("value")
def ticket_set(project_path: str, ticket_id: str, field: str, value: str) -> None:
    """Update a frontmatter field on a ticket."""
    root, project_path = _dev_project(project_path)
    tdir = project_tickets_dir(root, project_path)
    t = find_ticket(tdir, ticket_id)
    if t is None:
        click.echo(f"No ticket matched: {ticket_id}", err=True)
        sys.exit(1)

    settable = {"title", "type", "priority", "status", "notes", "parent"}
    if field not in settable:
        click.echo(f"Error: cannot set field {field!r}. Settable fields: {sorted(settable)}", err=True)
        sys.exit(1)

    if field == "type" and value not in VALID_TYPES:
        click.echo(f"Error: invalid type {value!r}. Expected one of {sorted(VALID_TYPES)}", err=True)
        sys.exit(1)
    if field == "priority" and value not in VALID_PRIORITIES:
        click.echo(f"Error: invalid priority {value!r}. Expected one of {sorted(VALID_PRIORITIES)}", err=True)
        sys.exit(1)
    if field == "status" and value not in VALID_STATUSES:
        click.echo(f"Error: invalid status {value!r}. Expected one of {sorted(VALID_STATUSES)}", err=True)
        sys.exit(1)
    if field == "parent" and value:
        parent = find_ticket(tdir, value)
        if parent is None:
            click.echo(f"Error: parent ticket not found: {value}", err=True)
            sys.exit(1)
        value = parent.id

    t.set_field(field, value)
    if field == "status":
        if value == "done" and not t.frontmatter.get("closed"):
            t.frontmatter["closed"] = date.today()
        elif value != "done" and t.frontmatter.get("closed"):
            t.frontmatter["closed"] = None
    t.save()
    click.echo(f"Updated {t.id}: {field} = {value}")
    if field == "status" and value == "done":
        for bug in backlog.close_scheduled(root, project_path, t.id):
            click.echo(f"Bug {bug.id} is now fixed.")
    _regenerate_status(root, project_path)


@ticket.command("note")
@click.argument("project_path")
@click.argument("ticket_id")
@click.argument("text")
def ticket_note(project_path: str, ticket_id: str, text: str) -> None:
    """Append a dated entry to a ticket's body Notes section."""
    root, project_path = _dev_project(project_path)
    t = find_ticket(project_tickets_dir(root, project_path), ticket_id)
    if t is None:
        click.echo(f"No ticket matched: {ticket_id}", err=True)
        sys.exit(1)
    t.append_note(text)
    t.save()
    click.echo(f"Appended note to {t.id}")
    _regenerate_status(root, project_path)


@ticket.command("subtask")
@click.argument("project_path")
@click.argument("ticket_id")
@click.argument("subtask_id")
@click.argument("status")
def ticket_subtask(project_path: str, ticket_id: str, subtask_id: str, status: str) -> None:
    """Update a frontmatter subtask's status."""
    from .paths import VALID_SUBTASK_STATUSES
    root, project_path = _dev_project(project_path)
    t = find_ticket(project_tickets_dir(root, project_path), ticket_id)
    if t is None:
        click.echo(f"No ticket matched: {ticket_id}", err=True)
        sys.exit(1)
    if status not in VALID_SUBTASK_STATUSES:
        click.echo(
            f"Error: invalid subtask status {status!r}. Expected one of {sorted(VALID_SUBTASK_STATUSES)}",
            err=True,
        )
        sys.exit(1)
    if not t.set_subtask_status(subtask_id, status):
        click.echo(f"Error: subtask {subtask_id!r} not found in {t.id}", err=True)
        sys.exit(1)
    t.save()
    click.echo(f"Updated {t.id}: subtask {subtask_id} = {status}")
    _regenerate_status(root, project_path)


# =============================================================================
# dev status
# =============================================================================


@dev.command("status")
@click.argument("project_path")
def dev_status(project_path: str) -> None:
    """Regenerate Status.md from current ticket state for PROJECT_PATH."""
    root, project_path = _dev_project(project_path)
    path = write_status_md(root, project_path)
    click.echo(f"Wrote {path.relative_to(root)}")


# =============================================================================
# dev context
# =============================================================================


@dev.command("context")
@click.argument("project_path")
@click.option("--budget", type=int, default=None, help="Maximum approximate token count.")
def dev_context(project_path: str, budget: Optional[int]) -> None:
    """Print briefing content for a fresh model session.

    Pipe to your clipboard or paste into a chat to brief a model:
        bora dev context <project_path> | pbcopy
        bora dev context <project_path> --budget 8000
    """
    root, project_path = _dev_project(project_path)
    content = assemble_context(root, project_path, budget=budget)
    click.echo(content, nl=False)
    if budget is not None:
        click.echo(f"\n[~{estimate_tokens(content)} tokens, budget {budget}]", err=True)


# =============================================================================
# dev lint
# =============================================================================


@dev.command("lint")
@click.argument("project_path")
def dev_lint(project_path: str) -> None:
    """Validate tickets, the bug backlog, and the feature branch's commits."""
    root, project_path = _dev_project(project_path)
    issues = lint_all(project_tickets_dir(root, project_path))
    issues.extend(backlog.lint_bugs(root, project_path))
    issues.extend(lint_commits(root, project_path))
    if not issues:
        click.echo("OK — no issues found.")
        return
    has_errors = _print_lint_issues(issues, root, header=f"Found {len(issues)} issue(s):")
    if has_errors:
        sys.exit(1)


# =============================================================================
# dev plan
# =============================================================================


@dev.group()
def plan() -> None:
    """Show or update a ticket's ## Implementation plan section."""


def _load_ticket_or_exit(root: Path, project_path: str, ticket_id: str):
    t = find_ticket(project_tickets_dir(root, project_path), ticket_id)
    if t is None:
        click.echo(f"No ticket matched: {ticket_id}", err=True)
        sys.exit(1)
    return t


@plan.command("show")
@click.argument("project_path")
@click.argument("ticket_id")
def plan_show(project_path: str, ticket_id: str) -> None:
    """Print a ticket's ## Implementation plan section."""
    root, project_path = _dev_project(project_path)
    t = _load_ticket_or_exit(root, project_path, ticket_id)
    section = extract_plan_section(t.body)
    if section is None:
        click.echo(
            f"Error: {t.id} has no ## Implementation plan section. "
            "Add one to the ticket (see the ticket template).",
            err=True,
        )
        sys.exit(1)
    click.echo(section, nl=False)
    if not section.endswith("\n"):
        click.echo()


@plan.command("set")
@click.argument("project_path")
@click.argument("ticket_id")
@click.argument("field")
@click.argument("value")
def plan_set(project_path: str, ticket_id: str, field: str, value: str) -> None:
    """Set plan_status (field=status) or current_task on a ticket."""
    root, project_path = _dev_project(project_path)
    t = _load_ticket_or_exit(root, project_path, ticket_id)
    if field not in {"status", "current_task"}:
        click.echo(
            f"Error: cannot set field {field!r}. Settable fields: current_task, status",
            err=True,
        )
        sys.exit(1)
    if field == "status":
        if value not in VALID_PLAN_STATUSES:
            click.echo(
                f"Error: invalid plan status {value!r}. "
                f"Expected one of {sorted(VALID_PLAN_STATUSES)}",
                err=True,
            )
            sys.exit(1)
        t.set_field("plan_status", value)
        t.body = set_plan_status_line(t.body, value)
        if value == "in-progress" and t.status == "todo":
            t.set_field("status", "in-progress")
        elif value == "blocked":
            t.set_field("status", "blocked")
        click.echo(f"Updated {t.id}: plan_status = {value}")
    else:
        t.set_field("current_task", value)
        t.body = set_current_task_line(t.body, value)
        click.echo(f"Updated {t.id}: current_task = {value}")
    t.save()
    _regenerate_status(root, project_path)


@plan.command("task")
@click.argument("project_path")
@click.argument("ticket_id")
@click.argument("task_id")
@click.argument("status")
def plan_task(project_path: str, ticket_id: str, task_id: str, status: str) -> None:
    """Mark a plan task todo or done."""
    root, project_path = _dev_project(project_path)
    t = _load_ticket_or_exit(root, project_path, ticket_id)
    if status not in {"todo", "done"}:
        click.echo("Error: task status must be todo or done", err=True)
        sys.exit(1)
    try:
        t.body = set_task_checkbox(t.body, task_id, done=(status == "done"))
    except ValueError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)
    section = extract_plan_section(t.body)
    nxt = next_open_task_id(section or "")
    t.set_field("current_task", nxt or None)
    if section and parse_plan_tasks(section):
        if nxt:
            t.set_field("plan_status", "in-progress")
            t.body = set_plan_status_line(t.body, "in-progress")
            if t.status == "todo":
                t.set_field("status", "in-progress")
        else:
            t.set_field("plan_status", "done")
            t.body = set_plan_status_line(t.body, "done")
    t.save()
    click.echo(f"Updated {t.id}: {task_id} = {status}")
    _regenerate_status(root, project_path)


# =============================================================================
# dev commit
# =============================================================================


@dev.command("commit")
@click.argument("project_path")
@click.argument("ticket_id")
@click.option("--agent", required=True, help="Agent that did the work, in plain text. Becomes the last line.")
@click.option("--partial", default=None, metavar="SUMMARY", help="Commit unfinished work under this summary.")
@click.option("--fixes", multiple=True, metavar="BUG_ID", help="Backlog bug fixed by this commit (repeatable).")
def dev_commit(project_path: str, ticket_id: str, agent: str, partial: Optional[str], fixes: tuple[str, ...]) -> None:
    """Commit staged files for one ticket, owned by the user.

    Without --partial, the ticket must be done: its title and Completion
    report become the commit message.
    """
    root, project_path = _dev_project(project_path)
    t = _load_ticket_or_exit(root, project_path, ticket_id)
    try:
        for bug_id in fixes:
            entry = next((b for b in backlog.load_bugs(backlog.backlog_file(root, project_path)) if b.id == bug_id), None)
            if entry is None or entry.status != "fixed":
                raise CommitError(f"{bug_id} is not marked fixed in {backlog.FILENAME}. Use `bora dev bug set` first.")
        message = commit_ticket(root, project_path, t, agent=agent, partial=partial, fixes=fixes)
        sha = run_git(root, "rev-parse", "--short", "HEAD").strip()
        leftover = run_git(root, "status", "--porcelain").strip()
    except (CommitError, GitError) as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)
    subject = message.splitlines()[0]
    click.echo(f"Committed {sha}: {subject}")
    if len(subject) > SUBJECT_LIMIT:
        click.echo(f"Note: the subject is {len(subject)} characters; {SUBJECT_LIMIT} or fewer reads better.", err=True)
    if partial is None and leftover:
        click.echo("Warning: the ticket is done but some changes are still uncommitted.", err=True)


# =============================================================================
# dev branch
# =============================================================================


@dev.command("branch")
@click.argument("project_path")
@click.option("--create", is_flag=True, help="Switch to the inferred branch here, without a worktree.")
@click.option("--use", "use_name", default=None, metavar="BRANCH", help="Work on this branch instead, without a worktree.")
def dev_branch(project_path: str, create: bool, use_name: Optional[str]) -> None:
    """Show the ReleaseTrain/Feature branch for a project.

    Shows the name only, unless --create or --use is given. Worktrees are the
    default way to work: see `bora dev worktree create`.
    """
    root, project_path = _dev_project(project_path)
    if create and use_name:
        click.echo("Error: pass --create or --use, not both.", err=True)
        sys.exit(1)
    try:
        if use_name is None:
            found = infer_branch(root, project_path)
            name = found.name
            click.echo(f"{name}  ({found.reason})")
            if not create:
                return
        else:
            name = use_name
        created = use_branch(root, project_path, name)
    except (BranchError, GitError) as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)
    click.echo(f"{'Created' if created else 'Using'} {name} in this folder, without a worktree.")


# =============================================================================
# dev worktree
# =============================================================================

_WORKTREE_ERRORS = (worktrees.WorktreeError, BranchError, GitError)
_ticket_option = click.option("--ticket", "ticket_id", default="", help="Name it for one ticket, for parallel work.")
_from_option = click.option("--from", "start_from", default="", metavar="BRANCH", help="Branch the feature starts from and merges into.")


@dev.group()
def worktree() -> None:
    """Create, name, and clean up a project's worktrees."""


def _full_ticket_id(root: Path, project_path: str, ticket_id: str) -> str:
    return _load_ticket_or_exit(root, project_path, ticket_id).id if ticket_id else ""


def _fail(exc: Exception) -> None:
    click.echo(f"Error: {exc}", err=True)
    sys.exit(1)


@worktree.command("name")
@click.argument("project_path")
@_ticket_option
def worktree_name(project_path: str, ticket_id: str) -> None:
    """Print the branch and folder names, without creating anything."""
    root, project_path = _dev_project(project_path)
    try:
        branch, folder = worktrees.names(root, project_path, _full_ticket_id(root, project_path, ticket_id))
    except _WORKTREE_ERRORS as exc:
        _fail(exc)
    click.echo(f"Branch: {branch}\nFolder: {folder}")


@worktree.command("create")
@click.argument("project_path")
@_ticket_option
@_from_option
@click.option("--tool", type=click.Choice(["auto", "orca", "git"]), default="auto", show_default=True, help="auto uses Orca when it manages this repository.")
def worktree_create(project_path: str, ticket_id: str, start_from: str, tool: str) -> None:
    """Create the feature worktree, or one for a ticket worked in parallel."""
    root, project_path = _dev_project(project_path)
    try:
        result = worktrees.create(
            root, project_path, ticket_id=_full_ticket_id(root, project_path, ticket_id),
            start_from=start_from, tool=tool,
        )
    except _WORKTREE_ERRORS as exc:
        _fail(exc)
    if result.warning:
        click.echo(f"Warning: {result.warning}.", err=True)
    if result.reused:
        click.echo(f"{result.record.branch} already has a worktree.")
    else:
        click.echo(f"Created {result.record.branch} from {result.record.target}.")
    click.echo(f"Work in: {result.record.path}")


@worktree.command("adopt")
@click.argument("project_path")
@_ticket_option
@_from_option
@click.option("--yes", is_flag=True, help="Rename the branch. Only after the user approves.")
def worktree_adopt(project_path: str, ticket_id: str, start_from: str, yes: bool) -> None:
    """Give the current worktree's branch its proper name. The folder stays."""
    root, project_path = _dev_project(project_path)
    try:
        old, new = worktrees.adopt(
            root, project_path, ticket_id=_full_ticket_id(root, project_path, ticket_id),
            start_from=start_from, apply=yes,
        )
    except _WORKTREE_ERRORS as exc:
        _fail(exc)
    if yes:
        click.echo(f"Adopted this worktree as {new}.")
    else:
        click.echo(f"Would rename {old} to {new}. Re-run with --yes once the user approves.")


@worktree.command("list")
@click.argument("project_path")
def worktree_list(project_path: str) -> None:
    """List the project's worktrees that Bora recorded."""
    root, project_path = _dev_project(project_path)
    try:
        found = worktrees.review(root, project_path)
    except _WORKTREE_ERRORS as exc:
        _fail(exc)
    if not found:
        click.echo("No worktrees recorded for this project.")
    for record, blocker in found:
        click.echo(f"{record.branch}\n  {record.path}\n  {'in use: ' + blocker if blocker else 'finished: safe to clean up'}")


@worktree.command("clean")
@click.argument("project_path")
@click.option("--yes", is_flag=True, help="Remove them. Only after the user approves.")
def worktree_clean(project_path: str, yes: bool) -> None:
    """Remove finished worktrees: recorded by Bora, committed, and merged."""
    root, project_path = _dev_project(project_path)
    try:
        found = worktrees.review(root, project_path)
        for record, blocker in found:
            if blocker:
                click.echo(f"Keeping {record.branch}: {blocker}.")
            elif not yes:
                click.echo(f"Would remove {record.branch} at {record.path}")
            else:
                note = worktrees.remove(root, record)
                click.echo(f"Removed {record.branch}{'; ' + note if note else ''}.")
    except _WORKTREE_ERRORS as exc:
        _fail(exc)
    if not found:
        click.echo("No worktrees recorded for this project.")
    elif not yes and any(not blocker for _, blocker in found):
        click.echo("Re-run with --yes once the user approves.")


# =============================================================================
# dev bug
# =============================================================================


@dev.group()
def bug() -> None:
    """Keep the release train's Backlog_Bugs.md."""


@bug.command("add")
@click.argument("project_path")
@click.argument("title")
@click.option("--details", required=True, help="What happens, how to reproduce it, files, likely cause, suggested fix.")
@click.option("--severity", type=click.Choice(backlog.SEVERITIES), default="medium", show_default=True)
@click.option("--ticket", "ticket_id", default="", help="Ticket being worked on when the bug was found.")
def bug_add(project_path: str, title: str, details: str, severity: str, ticket_id: str) -> None:
    """Record a newly discovered bug as open. Then ask the user what to do."""
    root, project_path = _dev_project(project_path)
    try:
        entry, attributes = backlog.add_bug(
            root, project_path, title, details=details, severity=severity,
            ticket_id=_full_ticket_id(root, project_path, ticket_id),
        )
    except backlog.BugError as exc:
        _fail(exc)
    click.echo(f"Recorded {entry.id} in {backlog.backlog_file(root, project_path).relative_to(root)}")
    if attributes:
        click.echo(f"Added '{backlog.UNION_RULE}' to .gitattributes, so parallel branches can both add bugs.")
    click.echo("Ask the user: fix it in this ticket, or leave it in the backlog?")


@bug.command("list")
@click.argument("project_path")
@click.option("--all", "show_all", is_flag=True, help="Include fixed and wont-fix bugs.")
def bug_list(project_path: str, show_all: bool) -> None:
    """List the release train's bugs in backlog order."""
    root, project_path = _dev_project(project_path)
    found = backlog.load_bugs(backlog.backlog_file(root, project_path))
    if not show_all:
        found = [b for b in found if b.status in ("open", "scheduled")]
    if not found:
        click.echo("No bugs recorded." if show_all else "No open bugs.")
    for entry in found:
        click.echo(f"{entry.id}  [{entry.status}, {entry.severity}]  {entry.title}")


@bug.command("set")
@click.argument("project_path")
@click.argument("bug_id")
@click.argument("status", type=click.Choice(backlog.STATUSES))
@click.option("--by", "ticket_id", default="", help="Ticket that fixes the bug.")
def bug_set(project_path: str, bug_id: str, status: str, ticket_id: str) -> None:
    """Change a bug's status, following the user's decision."""
    root, project_path = _dev_project(project_path)
    full_id = _full_ticket_id(root, project_path, ticket_id)
    try:
        backlog.set_status(
            root, project_path, bug_id, status,
            by=backlog.ticket_ref(project_path, full_id) if full_id else "",
        )
    except backlog.BugError as exc:
        _fail(exc)
    click.echo(f"{bug_id} is now {status}.")


@bug.command("move")
@click.argument("project_path")
@click.argument("bug_id")
@click.option("--first", is_flag=True, help="Move to the top of the backlog.")
@click.option("--after", default="", metavar="BUG_ID", help="Move directly below this bug.")
def bug_move(project_path: str, bug_id: str, first: bool, after: str) -> None:
    """Change a bug's place in the backlog."""
    root, project_path = _dev_project(project_path)
    try:
        backlog.move_bug(root, project_path, bug_id, first=first, after=after)
    except backlog.BugError as exc:
        _fail(exc)
    click.echo(f"Moved {bug_id}.")


@bug.command("schedule")
@click.argument("project_path")
@click.argument("bug_id")
def bug_schedule(project_path: str, bug_id: str) -> None:
    """Create a ticket in PROJECT_PATH for an open bug of its release train."""
    root, project_path = _dev_project(project_path)
    entry = next((b for b in backlog.load_bugs(backlog.backlog_file(root, project_path)) if b.id == bug_id), None)
    if entry is None or entry.status != "open":
        _fail(backlog.BugError(f"{bug_id} is not an open bug in this release train"))
    priority = {"critical": "high"}.get(entry.severity, entry.severity)
    path = create_ticket(
        project_tickets_dir(root, project_path), title=entry.title, ticket_type="bug",
        priority=priority if priority in VALID_PRIORITIES else "medium", parent="",
    )
    t = parse_ticket(path)
    backlog.schedule_body(t, entry)
    t.save()
    backlog.set_status(root, project_path, bug_id, "scheduled", by=backlog.ticket_ref(project_path, t.id))
    click.echo(f"Created {path.relative_to(root)} for {bug_id}.")
    _regenerate_status(root, project_path)


@bug.command("carry")
@click.argument("project_path")
@click.argument("train")
@click.argument("bug_ids", nargs=-1, required=True)
def bug_carry(project_path: str, train: str, bug_ids: tuple[str, ...]) -> None:
    """Move open bugs the user chose to another release train."""
    root, project_path = _dev_project(project_path)
    try:
        target, moved = backlog.carry_bugs(root, project_path, train, list(bug_ids))
    except backlog.BugError as exc:
        _fail(exc)
    for entry in moved:
        click.echo(f"Moved {entry.id} to {target.relative_to(root)}")


# =============================================================================
# dev upgrade
# =============================================================================


@dev.command("upgrade")
@click.option("--dry-run", is_flag=True, help="Show what would change without writing.")
@click.option("--agents-only", is_flag=True, help="Only refresh AGENTS.md.")
@click.option("--skills-only", is_flag=True, help="Only refresh already-installed skills.")
@click.option("--force", is_flag=True, help="Overwrite a dirty unmarked AGENTS.md.")
def dev_upgrade(dry_run: bool, agents_only: bool, skills_only: bool, force: bool) -> None:
    """Refresh AGENTS.md and the skill pack to match this CLI version."""
    root = find_repo_root()
    if root is None:
        click.echo(
            "Error: not inside a bora project. Run `bora dev init` first.",
            err=True,
        )
        sys.exit(1)
    profile = read_profile(root)
    agents = root / AGENTS_FILE
    if not agents.exists() and (profile or {}).get("profile") != "dev":
        click.echo(
            "Error: no AGENTS.md and no dev profile. Run `bora dev init <project_path>` first.",
            err=True,
        )
        sys.exit(1)
    if dry_run:
        plan = inspect_upgrade(root)
        click.echo(f"AGENTS.md: {plan.agents_action} (version={plan.agents_version!r})")
        if plan.dirty_unmarked:
            click.echo("AGENTS.md has uncommitted changes (would refuse without --force).")
        if plan.skill_paths:
            click.echo("Skills that would be rewritten:")
            for p in plan.skill_paths:
                click.echo(f"  {p}")
        else:
            click.echo("No installed skills found. Hint: bora dev skill install <tool>")
        return
    try:
        apply_upgrade(
            root,
            dry_run=False,
            agents_only=agents_only,
            skills_only=skills_only,
            force=force,
        )
    except PermissionError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)
    _install_hook(root)
    click.echo(f"Updated AGENTS.md to bora {__version__}.")
    click.echo("Review `git diff AGENTS.md` and keep local rules under Project-specific instructions.")
    plan = inspect_upgrade(root)
    if not plan.skill_paths and not skills_only:
        click.echo("Hint: no skills installed. Run `bora dev skill install <tool>` (or all).")
    elif not agents_only:
        click.echo("Refreshed installed skill pack.")


# =============================================================================
# dev decision
# =============================================================================


@dev.command("decision", hidden=True)
@click.argument("args", nargs=-1)
def dev_decision(args: tuple[str, ...]) -> None:
    """Removed in 0.4.5 — record decisions in the project's Requirements file."""
    click.echo(
        "bora dev decision is removed in 0.4.5 — record decisions in the project's Requirements file",
        err=True,
    )
    sys.exit(1)


# =============================================================================
# dev skill
# =============================================================================


@dev.group()
def skill() -> None:
    """Install or remove the bora skill pack for AI coding tools."""


@skill.command("install")
@click.argument("tool", type=click.Choice(_TOOL_CHOICES, case_sensitive=False))
@click.option("--project", is_flag=True, help="Install into the current repo instead of user level.")
@click.option("--force", is_flag=True, help="Overwrite an existing SKILL.md even if it isn't ours.")
def skill_install(tool: str, project: bool, force: bool) -> None:
    """Install the bora skill pack for an AI tool (claude, opencode, all)."""
    root = _project_root_or_none(project)
    had_error = False
    for t in _resolve_tools(tool):
        try:
            result = install_skill(t, project_root=root, force=force)
        except FileExistsError as exc:
            click.echo(f"{t.display}: {exc}", err=True)
            had_error = True
            continue
        verb = "Updated" if result.overwritten else "Installed"
        click.echo(f"{verb} bora skill for {t.display} → {result.path}")
    if had_error:
        sys.exit(1)


@skill.command("uninstall")
@click.argument("tool", type=click.Choice(_TOOL_CHOICES, case_sensitive=False))
@click.option("--project", is_flag=True, help="Uninstall from the current repo instead of user level.")
@click.option("--force", is_flag=True, help="Remove the skill directory even if its SKILL.md isn't ours.")
def skill_uninstall(tool: str, project: bool, force: bool) -> None:
    """Uninstall the bora skill for an AI tool (claude, opencode, all)."""
    root = _project_root_or_none(project)
    for t in _resolve_tools(tool):
        result = uninstall_skill(t, project_root=root, force=force)
        if result.removed:
            click.echo(f"Removed bora skill for {t.display} ({result.path})")
        else:
            click.echo(f"{t.display}: {result.reason} ({result.path})", err=True)


@skill.command("list")
def skill_list() -> None:
    """Show where the bora skill is installed for each known tool."""
    root = find_repo_root()
    rows = skill_list_status(project_root=root)
    width_tool = max(len(s.tool.display) for s in rows)
    width_scope = max(len(s.scope) for s in rows)
    for s in rows:
        if not s.installed:
            mark = "not installed"
        elif s.is_ours:
            mark = "installed"
        else:
            mark = "installed (foreign SKILL.md)"
        click.echo(f"{s.tool.display:<{width_tool}}  {s.scope:<{width_scope}}  {mark:<28}  {s.path}")


# =============================================================================
# dev routing
# =============================================================================

_ROUTING_TIER_ORDER = ("premium", "standard", "economy", "local")


@dev.group()
def routing() -> None:
    """Inspect model-tier routing (informational only)."""


@routing.command("show")
@click.argument("project_path")
def routing_show(project_path: str) -> None:
    """Print effective routing for a project.

    Informational only: does not contact a router or write models.yaml.
    """
    root, project_path = _dev_project(project_path)
    try:
        resolved = resolve_effective_routing(root)
    except RoutingConfigError as exc:
        click.echo(f"Configuration error: {exc}", err=True)
        sys.exit(1)

    status = "enabled" if resolved.enabled else "disabled"
    opted = "yes" if project_is_routing_opted_in(root, project_path) else "no"
    click.echo("Bora model routing")
    click.echo()
    click.echo(f"Status: {status}")
    click.echo(f"Project opt-in: {opted}")
    click.echo()
    click.echo(f"{'Tier':<9}  Candidates")
    click.echo(f"{'-' * 9}  {'-' * 16}")
    for tier in _ROUTING_TIER_ORDER:
        if resolved.enabled:
            aliases = resolved.tiers.get(tier) or []
            route = ", ".join(aliases) if aliases else "(unset)"
        else:
            route = "(unset)"
        click.echo(f"{tier:<9}  {route}")

    click.echo()
    routing_yaml = load_routing_file(root, project_path)
    if routing_yaml is None:
        click.echo("Project routing file: none (run bora dev routing sync)")
    else:
        click.echo(
            f"Project routing file: routing.yaml "
            f"(synced {routing_yaml.synced}, host {routing_yaml.host}, "
            f"{len(routing_yaml.available)} available)"
        )
        for tier in _ROUTING_TIER_ORDER:
            value = routing_yaml.tiers.get(tier)
            pin_mark = " [pinned]" if tier in routing_yaml.pinned else ""
            shown = value if value else "(unresolved)"
            click.echo(f"  {tier:<9} {shown}{pin_mark}")


@routing.command("resolve")
@click.argument("project_path")
@click.option(
    "--host",
    type=click.Choice(["claude", "cursor", "opencode"]),
    required=True,
    help="Current agent host (cache key).",
)
@click.option(
    "--available",
    "available_path",
    required=True,
    type=click.Path(),
    help="Text file of model ids/names this host can run, one per line.",
)
def routing_resolve(project_path: str, host: str, available_path: str) -> None:
    """Match catalog aliases to an injected available-model list.

    Read-only: does not write briefing cache or contact a host.
    """
    root, project_path = _dev_project(project_path)
    available_file = Path(available_path)
    if not available_file.is_file():
        click.echo(f"Error: available-models file not found: {available_path}", err=True)
        sys.exit(1)

    try:
        resolved = resolve_effective_routing(root)
    except RoutingConfigError as exc:
        click.echo(f"Configuration error: {exc}", err=True)
        sys.exit(1)

    if not resolved.enabled:
        click.echo("Error: routing catalog is disabled or missing.", err=True)
        sys.exit(1)
    if not project_is_routing_opted_in(root, project_path):
        click.echo(
            "Error: project is not opted in (set briefing routing: true).",
            err=True,
        )
        sys.exit(1)

    available = [
        line.strip()
        for line in available_file.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    cache = routing_cache_for_host(briefing_frontmatter(root, project_path), host)
    routing_yaml = load_routing_file(root, project_path)
    session = resolve_session(
        resolved.tiers, available, host=host, cache={host: cache}, routing_yaml=routing_yaml
    )
    click.echo(f"Bora routing resolve ({host})")
    click.echo()
    click.echo(f"{'Tier':<9}  Result")
    click.echo(f"{'-' * 9}  {'-' * 16}")
    for tier in _ROUTING_TIER_ORDER:
        match = session.get(tier)
        if match is None:
            click.echo(f"{tier:<9}  (unset)")
        elif match.status == MATCH_MATCHED:
            click.echo(f"{tier:<9}  {match.slug}")
        elif match.suggest:
            click.echo(f"{tier:<9}  ASK (suggest: {match.suggest})")
        else:
            click.echo(f"{tier:<9}  ASK")
        if match is not None and match.stale_routing_slug:
            click.echo(
                f"{'':<9}  stale: routing.yaml had '{match.stale_routing_slug}', "
                "no longer available — suggest bora dev routing sync"
            )


@routing.command("sync")
@click.argument("project_path")
@click.option(
    "--host",
    required=True,
    help="Host label. cursor/claude/opencode for --available; free-form for --probe.",
)
@click.option(
    "--available",
    "available_path",
    default=None,
    type=click.Path(),
    help="Text file of model ids/names this host can run, one per line.",
)
@click.option(
    "--probe",
    "probe_url",
    default=None,
    help="Base URL of an OpenAI-compatible or Ollama endpoint to enumerate. The only network I/O in Bora.",
)
@click.option(
    "--probe-key-env",
    "probe_key_env",
    default=None,
    help="Environment variable holding a bearer credential for --probe.",
)
@click.option("--repin", is_flag=True, help="Discard existing pins and recompute every tier.")
@click.option("--dry-run", is_flag=True, help="Print the summary; write nothing.")
def routing_sync(
    project_path: str,
    host: str,
    available_path: Optional[str],
    probe_url: Optional[str],
    probe_key_env: Optional[str],
    repin: bool,
    dry_run: bool,
) -> None:
    """Match catalog aliases to an available-model list and write routing.yaml.

    The list comes from --available (agent-injected, offline) or --probe (the
    only network I/O anywhere in Bora, opt-in per invocation). Unmatched
    tiers are written with the full available inventory instead of prompting.
    """
    if bool(available_path) == bool(probe_url):
        click.echo("Error: pass exactly one of --available or --probe.", err=True)
        sys.exit(1)

    root, project_path = _dev_project(project_path)

    if available_path:
        if host not in {"claude", "cursor", "opencode"}:
            click.echo(
                "Error: --host must be one of claude, cursor, opencode when using --available.",
                err=True,
            )
            sys.exit(1)
        available_file = Path(available_path)
        if not available_file.is_file():
            click.echo(f"Error: available-models file not found: {available_path}", err=True)
            sys.exit(1)

    try:
        resolved = resolve_effective_routing(root)
    except RoutingConfigError as exc:
        click.echo(f"Configuration error: {exc}", err=True)
        sys.exit(1)

    if not resolved.enabled:
        click.echo("Error: routing catalog is disabled or missing.", err=True)
        sys.exit(1)
    if not project_is_routing_opted_in(root, project_path):
        click.echo(
            "Error: project is not opted in (set briefing routing: true).",
            err=True,
        )
        sys.exit(1)

    if available_path:
        available = [
            line.strip()
            for line in Path(available_path).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        source = "injected"
    else:
        token = None
        if probe_key_env:
            token = os.environ.get(probe_key_env)
            if not token:
                click.echo(
                    f"Error: environment variable '{probe_key_env}' is not set.",
                    err=True,
                )
                sys.exit(1)
        try:
            available = probe_models(probe_url, token=token)
        except ProbeError as exc:
            click.echo(f"Error: {exc}", err=True)
            sys.exit(1)
        source = f"probe:{strip_userinfo(probe_url)}"

    tiers: dict[str, Optional[str]] = {}
    unmatched_aliases: dict[str, list[str]] = {}
    for tier in VALID_TIERS:
        aliases = resolved.tiers.get(tier) or []
        if not aliases:
            tiers[tier] = None
            continue
        match = match_tier(aliases, available)
        if match.status == MATCH_MATCHED:
            tiers[tier] = match.slug
        else:
            tiers[tier] = None
            unmatched_aliases[tier] = list(aliases)

    existing = load_routing_file(root, project_path)
    existing_pinned = existing.pinned if existing else []
    if repin and existing_pinned:
        click.echo(f"Discarding {len(existing_pinned)} pin(s): {', '.join(sorted(existing_pinned))}")

    incoming = ProjectRouting(
        version=1,
        host=host,
        synced=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        source=source,
        tiers=tiers,
        pinned=[],
        available=available,
        unmatched_aliases=unmatched_aliases,
    )

    # Pin status is only known once merged against what's on disk — the
    # result of this single call (real or dry-run) is what warnings and
    # counts report, not a stale pre-read from before the merge.
    result = write_routing_file(root, project_path, incoming, repin=repin, dry_run=dry_run)

    for tier in result.pinned:
        slug = result.tiers.get(tier)
        if slug and slug not in available:
            click.echo(f"Warning: pinned tier '{tier}' slug '{slug}' is no longer available.")

    resolved_count = sum(1 for v in result.tiers.values() if v is not None)
    unresolved_count = sum(1 for v in result.tiers.values() if v is None)
    click.echo(
        f"Sync: {resolved_count} resolved, {unresolved_count} unresolved, "
        f"{len(result.pinned)} pinned, {len(available)} available"
    )


# =============================================================================
# dev report
# =============================================================================


@dev.group()
def report() -> None:
    """Assemble a project's Completion document from ticket fragments."""


@report.command("build")
@click.argument("project_path")
@click.option("--force", is_flag=True, help="Overwrite an existing Completion document.")
def report_build(project_path: str, force: bool) -> None:
    """Merge each ticket's `## Completion report` into the project's Completion.md.

    Written as (YYYY-MM-DD) {ProjectName} Completion.md, alongside the
    Requirements file. Draft for a human to edit — without --force, an
    existing document is never overwritten; a `.new` sibling is written
    instead.
    """
    root, project_path = _dev_project(project_path)
    result = build_completion_report(root, project_path, force=force)
    if result.written:
        click.echo(f"Created {result.path.relative_to(root)}")
    else:
        click.echo(f"{result.path.relative_to(root)} already exists — not overwritten.")
        click.echo(f"New draft written to {result.diff_path.relative_to(root)}")
        if result.diff_text:
            click.echo()
            click.echo(result.diff_text)
        click.echo()
        click.echo("Review the diff above and merge by hand, or re-run with --force to overwrite.")


# =============================================================================
# write group
# =============================================================================


@main.group()
@click.pass_context
def write(ctx: click.Context) -> None:
    """Write profile commands (chapters, research, status, skills)."""
    if ctx.invoked_subcommand == "init":
        return
    root = find_repo_root()
    if root is not None:
        require_profile(root, "write", skip_check=_get_skip_flag(ctx))


# =============================================================================
# write init
# =============================================================================


@write.command("init")
@click.option("--force", is_flag=True, help="Overwrite existing files. Use with caution.")
def write_init(force: bool) -> None:
    """Scaffold a new write project — AGENTS.md, Summary.md, chapters/."""
    init_writer_project(Path.cwd(), force=force)


# =============================================================================
# write chapter
# =============================================================================


@write.command("chapter")
@click.argument("name")
def write_chapter(name: str) -> None:
    """Create a numbered chapter directory with manuscript and research files."""
    root = find_repo_root()
    if root is None:
        click.echo("Error: not inside a bora write project. Run `bora write init` first.", err=True)
        sys.exit(1)
    create_chapter(root, name)


# =============================================================================
# write status
# =============================================================================


@write.command("status")
def write_status() -> None:
    """Compile project context and print a structured briefing for your AI model.

    Archives any existing Summary.md to Summary/ before printing. Safe to rerun.
    Pipe or paste the output to your AI model, then save its response as Summary.md.
    """
    root = find_repo_root()
    if root is None:
        click.echo("Error: not inside a bora write project. Run `bora write init` first.", err=True)
        sys.exit(1)
    click.echo(compile_write_status(root))


# =============================================================================
# write skill
# =============================================================================


@write.group(name="skill")
def write_skill() -> None:
    """Install or remove write-profile skills."""


@write_skill.command("install")
@click.argument("tool", type=click.Choice(["obsidian"], case_sensitive=False))
@click.option("--force", is_flag=True, help="Overwrite existing installation.")
def write_skill_install(tool: str, force: bool) -> None:
    """Install a write-profile skill (obsidian)."""
    root = find_repo_root()
    if root is None:
        click.echo("Error: not inside a bora write project. Run `bora write init` first.", err=True)
        sys.exit(1)
    if tool == "obsidian":
        try:
            result = install_obsidian(root, force=force)
        except FileExistsError as exc:
            click.echo(str(exc), err=True)
            sys.exit(1)
        verb = "Updated" if result.overwritten else "Installed"
        click.echo(f"{verb} Obsidian skill → {result.path.relative_to(root)}")


@write_skill.command("uninstall")
@click.argument("tool", type=click.Choice(["obsidian"], case_sensitive=False))
@click.option("--force", is_flag=True, help="Remove even if SKILL.md is missing.")
def write_skill_uninstall(tool: str, force: bool) -> None:
    """Uninstall a write-profile skill (obsidian)."""
    root = find_repo_root()
    if root is None:
        click.echo("Error: not inside a bora write project.", err=True)
        sys.exit(1)
    if tool == "obsidian":
        result = uninstall_obsidian(root, force=force)
        if result.removed:
            click.echo(f"Removed Obsidian skill ({result.path.relative_to(root)})")
        else:
            click.echo(f"obsidian: {result.reason} ({result.path})", err=True)


# =============================================================================
# Deprecated top-level bora init (migration stub)
# =============================================================================


@main.command("init", hidden=True)
def deprecated_init() -> None:
    """Deprecated. Use 'bora dev init' or 'bora write init'."""
    click.echo(
        "⚠️  bora init is deprecated in 0.3.0.\n"
        "Use 'bora dev init' for a developer project\n"
        " or 'bora write init' for a writer project."
    )


if __name__ == "__main__":
    main()
