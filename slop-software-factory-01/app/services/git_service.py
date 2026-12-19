"""Git workspace management for Software Factory projects."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from app.config import SHELL_EXEC_TIMEOUT, WORKSPACES_DIR
from app.models import GitStatusInfo


def slugify(text: str, max_len: int = 40) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return (slug or "workspace")[:max_len].strip("-")


def resolve_workspace_path(project_name: str, repo_path: str = "") -> Path:
    if repo_path and repo_path.strip():
        return Path(repo_path.strip()).expanduser().resolve()
    WORKSPACES_DIR.mkdir(parents=True, exist_ok=True)
    base_slug = slugify(project_name)
    candidate = WORKSPACES_DIR / base_slug
    counter = 1
    while candidate.exists():
        counter += 1
        candidate = WORKSPACES_DIR / f"{base_slug}-{counter}"
    return candidate.resolve()


async def _run_git(
    args: list[str],
    cwd: Path,
    timeout: int = 60,
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "", f"git {' '.join(args)} timed out after {timeout}s"
    return (
        proc.returncode or 0,
        stdout_b.decode("utf-8", errors="replace").strip(),
        stderr_b.decode("utf-8", errors="replace").strip(),
    )


async def ensure_project_repo(
    repo_path: Path,
    repo_url: str = "",
    default_branch: str = "main",
    project_name: str = "Project",
) -> GitStatusInfo:
    """Ensure the project has a valid local git repository (clone or init)."""
    repo_path = Path(repo_path).resolve()
    branch = default_branch.strip() or "main"

    if repo_url.strip() and (not repo_path.exists() or not any(repo_path.iterdir())):
        repo_path.parent.mkdir(parents=True, exist_ok=True)
        code, _, err = await _run_git(
            ["clone", repo_url.strip(), str(repo_path)],
            cwd=repo_path.parent,
            timeout=120,
        )
        if code != 0:
            raise RuntimeError(f"Failed to clone repository '{repo_url}': {err}")
        return await get_git_status(repo_path)

    repo_path.mkdir(parents=True, exist_ok=True)
    if not (repo_path / ".git").exists():
        code, _, err = await _run_git(["init", "-b", branch], cwd=repo_path)
        if code != 0:
            # Older git fallback without -b
            code, _, err = await _run_git(["init"], cwd=repo_path)
            if code != 0:
                raise RuntimeError(f"Failed to initialize git repo: {err}")
            await _run_git(["checkout", "-b", branch], cwd=repo_path)

        readme = repo_path / "README.md"
        if not readme.exists():
            readme.write_text(
                f"# {project_name}\n\nManaged by Kanban Agents Software Factory.\n",
                encoding="utf-8",
            )
            await _run_git(["add", "README.md"], cwd=repo_path)
            await _run_git(
                [
                    "-c", "user.name=Software Factory",
                    "-c", "user.email=factory@local.invalid",
                    "commit", "-m", "Initial project repository commit",
                ],
                cwd=repo_path,
            )

    return await get_git_status(repo_path)


async def get_git_status(repo_path: Path) -> GitStatusInfo:
    repo_path = Path(repo_path)
    if not repo_path.exists():
        return GitStatusInfo(exists=False, is_git_repo=False)

    is_git = (repo_path / ".git").exists()
    if not is_git:
        code, out, _ = await _run_git(["rev-parse", "--is-inside-work-tree"], cwd=repo_path)
        is_git = code == 0 and out == "true"

    if not is_git:
        return GitStatusInfo(exists=True, is_git_repo=False)

    _, branch, _ = await _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_path)
    _, sha, _ = await _run_git(["rev-parse", "--short", "HEAD"], cwd=repo_path)
    _, msg, _ = await _run_git(["log", "-1", "--pretty=%s"], cwd=repo_path)
    _, status_out, _ = await _run_git(["status", "--porcelain"], cwd=repo_path)
    _, remote_url, _ = await _run_git(["config", "--get", "remote.origin.url"], cwd=repo_path)

    dirty_files = [line.strip() for line in status_out.splitlines() if line.strip()][:25]
    return GitStatusInfo(
        exists=True,
        is_git_repo=True,
        current_branch=branch or "",
        head_commit=sha or "",
        head_message=msg or "",
        dirty_files=dirty_files,
        remote_url=remote_url or "",
    )


async def prepare_task_branch(
    repo_path: Path,
    task_id: str,
    task_title: str,
    create_branch: bool = True,
) -> str:
    """Create or switch to a task branch when clean, returning the active branch name."""
    status = await get_git_status(repo_path)
    if not status.is_git_repo:
        return ""
    if not create_branch or not status.head_commit:
        return status.current_branch

    branch_name = f"agent/{slugify(task_title, 28)}-{task_id[:6]}"
    # If working tree has uncommitted edits from another task, stay on current branch to avoid clobbering
    if status.dirty_files:
        return status.current_branch

    code, _, _ = await _run_git(["checkout", "-b", branch_name], cwd=repo_path)
    if code == 0:
        return branch_name
    code2, _, _ = await _run_git(["checkout", branch_name], cwd=repo_path)
    if code2 == 0:
        return branch_name
    return status.current_branch


async def get_diff_summary(repo_path: Path) -> str:
    status = await get_git_status(repo_path)
    if not status.is_git_repo:
        return "Not a git repository."
    _, short_stat, _ = await _run_git(["status", "--short"], cwd=repo_path)
    _, diff_stat, _ = await _run_git(["diff", "--stat"], cwd=repo_path)
    parts = []
    if short_stat:
        parts.append(f"Changed files:\n{short_stat}")
    if diff_stat:
        parts.append(f"Diff summary:\n{diff_stat}")
    return "\n\n".join(parts) if parts else "No uncommitted file changes detected."


async def commit_changes(repo_path: Path, message: str) -> tuple[bool, str]:
    status = await get_git_status(repo_path)
    if not status.is_git_repo or not status.dirty_files:
        return False, "No changes to commit."
    await _run_git(["add", "-A"], cwd=repo_path)
    code, out, err = await _run_git(
        [
            "-c", "user.name=Software Factory Agent",
            "-c", "user.email=agent@factory.local",
            "commit", "-m", message,
        ],
        cwd=repo_path,
    )
    if code == 0:
        return True, out or "Committed changes."
    return False, err or out or "Commit failed."


async def run_test_command(
    repo_path: Path,
    test_command: str,
    timeout: int = SHELL_EXEC_TIMEOUT,
) -> tuple[bool, str]:
    """Run the project's verification/test command inside the repo directory."""
    cmd = test_command.strip()
    if not cmd:
        return True, "No project test command configured; skipping automated test command."

    proc = await asyncio.create_subprocess_shell(
        cmd,
        cwd=str(repo_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output_b, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return False, f"Test command '{cmd}' timed out after {timeout}s."

    output = output_b.decode("utf-8", errors="replace").strip()
    if len(output) > 4000:
        output = output[:2000] + "\n... [truncated] ...\n" + output[-1800:]
    return proc.returncode == 0, output or f"Command exited with status {proc.returncode}."
