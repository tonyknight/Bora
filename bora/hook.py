"""Install the commit-msg hook that keeps agents out of commit authorship.

The hook is plain shell and awk, so it works when Bora is not on PATH. It is
never written over a hook Bora does not own, nor into a custom hooks path.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .git import AGENT_EMAIL_ERE, GitError, run_git

MARKER = "bora-managed-hook"

_HOOK = r"""#!/bin/sh
# @MARKER@: written by `bora dev init` and `bora dev upgrade`.
# Commits belong to the user, who can be contacted. An agent is recorded in
# plain text on the last line, never as an author or co-author.
agents='@AGENTS@'

for role in AUTHOR COMMITTER; do
  email=$(git var "GIT_${role}_IDENT" 2>/dev/null | sed 's/^.*<\(.*\)>.*$/\1/' | tr 'A-Z' 'a-z')
  if printf '%s\n' "$email" | grep -Eq "$agents"; then
    echo "bora: refusing this commit: $email belongs to an agent. Commits must belong to the user." >&2
    exit 1
  fi
done

tmp="$1.bora"
awk -v agents="$agents" '
  function trim(s) { gsub(/^[ \t]+|[ \t]+$/, "", s); return s }
  function add(name) {
    name = trim(name)
    if (name == "" || (name in seen)) return
    seen[name] = 1
    found = found == "" ? name : found ", " name
  }
  scissors || /^. -+ >8 -+$/ { scissors = 1; tail[++m] = $0; next }
  {
    line = $0
    low = tolower(line)
    if (low ~ /^co-authored-by:/ && match(line, /<[^>]*>/)) {
      email = tolower(substr(line, RSTART + 1, RLENGTH - 2))
      if (email ~ agents) {
        add(substr(line, 16, RSTART - 16))
        next
      }
    }
    body[++n] = line
  }
  END {
    while (n > 0 && body[n] ~ /^[ \t]*$/) n--
    # Read Agent: only from the closing paragraphs made up of trailers, so a
    # sentence in the body that wraps to start with "Agent:" is kept.
    first = n + 1
    for (i = n; i > 1; i--) {
      if (body[i] ~ /^[ \t]*$/) { first = i + 1; continue }
      if (body[i] !~ /^[A-Za-z][A-Za-z-]*: /) break
    }
    if (i <= 1) first = 2  # trailers directly under the subject
    for (i = 1; i <= n; i++) {
      if (i >= first && body[i] ~ /^Agent:/) {
        name = substr(body[i], 7)
        gsub(/<[^>]*>/, "", name)
        stated = trim(name)
      } else kept[++k] = body[i]
    }
    n = k + 0
    for (i = 1; i <= n; i++) body[i] = kept[i]
    if (stated != "") found = stated
    if (found == "") {
      for (i = 1; i <= n; i++) print body[i]
    } else {
      while (n > 0 && body[n] ~ /^[ \t]*$/) n--
      for (i = 1; i <= n; i++) print body[i]
      # Join an existing trailer block; otherwise start a new paragraph.
      block = 0
      for (i = n; i > 1 && body[i] !~ /^[ \t]*$/; i--) {
        if (body[i] !~ /^[A-Za-z][A-Za-z-]*: /) break
      }
      if (n > 1 && i > 1 && i < n && body[i] ~ /^[ \t]*$/) block = 1
      if (n > 0 && !block) print ""
      print "Agent: " found
    }
    for (i = 1; i <= m; i++) print tail[i]
  }
' "$1" > "$tmp" && cat "$tmp" > "$1"
status=$?
rm -f "$tmp"
exit $status
"""


@dataclass
class HookResult:
    action: str  # "installed" | "current" | "blocked" | "skipped"
    path: Path | None = None
    advice: str = ""


def render_hook() -> str:
    return _HOOK.replace("@MARKER@", MARKER).replace("@AGENTS@", AGENT_EMAIL_ERE)


def _write_script(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(render_hook().encode("utf-8"))  # keep Unix line endings
    path.chmod(0o755)


def common_dir(root: Path) -> Path:
    """The .git directory shared by every worktree of this repository."""
    return (root / run_git(root, "rev-parse", "--git-common-dir").strip()).resolve()


def _custom_hooks_path(root: Path) -> str:
    try:
        return run_git(root, "config", "--get", "core.hooksPath").strip()
    except GitError:
        return ""


def install_hook(root: Path) -> HookResult:
    """Install or refresh the hook, leaving anyone else's hook unchanged."""
    try:
        shared = common_dir(root)
    except (GitError, OSError):
        return HookResult("skipped")
    hook = shared / "hooks" / "commit-msg"
    custom = _custom_hooks_path(root)
    foreign = hook.exists() and MARKER not in hook.read_text(encoding="utf-8", errors="replace")
    if custom or foreign:
        script = shared / "bora" / "commit-msg"
        _write_script(script)
        where = f"core.hooksPath is {custom}" if custom else "a commit-msg hook already exists"
        return HookResult("blocked", script, (
            f"{where}, so Bora left it unchanged. To add Bora's check, put this in your commit-msg hook:\n"
            '  sh "$(git rev-parse --git-common-dir)/bora/commit-msg" "$1" || exit 1'
        ))
    if hook.exists() and hook.read_text(encoding="utf-8") == render_hook():
        return HookResult("current", hook)
    _write_script(hook)
    return HookResult("installed", hook)
