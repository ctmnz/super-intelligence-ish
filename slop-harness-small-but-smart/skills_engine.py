import ast
import asyncio
import contextlib
import hashlib
import importlib.metadata
import json
import os
import re
import shlex
import shutil
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent
WORKSPACE_DIR = ROOT_DIR / "workspace"
SKILLS_DIR = WORKSPACE_DIR / "skills"
SKILL_VENV_DIR = WORKSPACE_DIR / ".venv"
SKILL_REQUIREMENTS_FILE = SKILLS_DIR / "requirements.txt"
TMP_DIR = WORKSPACE_DIR / "tmp"
SKILLS_DIR.mkdir(parents=True, exist_ok=True)
TMP_DIR.mkdir(parents=True, exist_ok=True)
REGISTRY_FILE = SKILLS_DIR / "registry.json"

DEFAULT_SKILL_TIMEOUT = int(os.getenv("SKILL_TIMEOUT_SECONDS", "30"))
MAX_SKILL_TIMEOUT = int(os.getenv("SKILL_MAX_TIMEOUT_SECONDS", "120"))
PIP_INSTALL_TIMEOUT = int(os.getenv("PIP_INSTALL_TIMEOUT_SECONDS", "180"))
MAX_OUTPUT_CHARS = int(os.getenv("SKILL_MAX_OUTPUT_CHARS", "12000"))

_STRIP_PREFIXES = (
    "/workspace/skills/",
    "workspace/skills/",
    "/skills/",
    "skills/",
    "./",
)

_SAFE_ENV_KEYS = (
    "PATH",
    "HOME",
    "USER",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TZ",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
)

# Conservative PEP 508 package specifier pattern (blocks flags, paths, URLs, shell chars)
_PKG_SPEC_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*"
    r"(\[[A-Za-z0-9._,-]+\])?"
    r"(\s*(===|==|~=|!=|<=|>=|<|>)\s*[A-Za-z0-9.*+!_-]+"
    r"(\s*,\s*(===|==|~=|!=|<=|>=|<|>)\s*[A-Za-z0-9.*+!_-]+)*)?$"
)

# Approval hooks
ApprovalCallback = Callable[[str, Path, list[str], str, str], Awaitable[bool]]
PackageApprovalCallback = Callable[[list[str]], Awaitable[bool]]
ScratchApprovalCallback = Callable[[str, str], Awaitable[bool]]

# Track verified (exit 0) and human-approved script hashes in memory
_VERIFIED_HASHES: dict[str, str] = {}
_APPROVED_HASHES: dict[str, str] = {}
_APPROVAL_CALLBACK: ApprovalCallback | None = None
_PACKAGE_APPROVAL_CALLBACK: PackageApprovalCallback | None = None
_SCRATCH_APPROVAL_CALLBACK: ScratchApprovalCallback | None = None
_CONFIRM_REQUIRED: bool = False
_REGISTRY_VERSION: int = 0
_CACHED_ENV_SUMMARY: str | None = None
_VENV_LOCK: asyncio.Lock | None = None


@dataclass
class ExecutionResult:
    ok: bool
    returncode: int | None
    stdout: str
    stderr: str
    error: str = ""
    sha256: str = ""
    duration_ms: int = 0
    note: str = ""

    def format_output(self) -> str:
        if self.error:
            return self.error
        parts: list[str] = []
        if self.returncode not in (0, None):
            parts.append(f"EXIT_CODE={self.returncode}")
        if self.stdout:
            parts.append(f"STDOUT:\n{self.stdout}")
        if self.stderr:
            parts.append(f"STDERR:\n{self.stderr}")
        if not parts:
            parts.append("STDOUT:\n(empty)")
        if self.note:
            parts.append(self.note)
        return "\n\n".join(parts)


def configure_approval(
    required: bool,
    callback: ApprovalCallback | None = None,
    package_callback: PackageApprovalCallback | None = None,
    scratch_callback: ScratchApprovalCallback | None = None,
) -> None:
    """Enable/disable human confirmation before running skills, scratch code, or pip installs."""
    global _CONFIRM_REQUIRED, _APPROVAL_CALLBACK, _PACKAGE_APPROVAL_CALLBACK, _SCRATCH_APPROVAL_CALLBACK
    _CONFIRM_REQUIRED = required
    if callback is not None:
        _APPROVAL_CALLBACK = callback
    if package_callback is not None:
        _PACKAGE_APPROVAL_CALLBACK = package_callback
    if scratch_callback is not None:
        _SCRATCH_APPROVAL_CALLBACK = scratch_callback


def is_approval_required() -> bool:
    return _CONFIRM_REQUIRED


def get_registry_version() -> int:
    """Monotonically increases whenever registry.json schema/entries change."""
    return _REGISTRY_VERSION


def _bump_registry_version() -> None:
    global _REGISTRY_VERSION
    _REGISTRY_VERSION += 1


def _invalidate_env_cache() -> None:
    global _CACHED_ENV_SUMMARY
    _CACHED_ENV_SUMMARY = None


def _get_venv_lock() -> asyncio.Lock:
    global _VENV_LOCK
    if _VENV_LOCK is None:
        _VENV_LOCK = asyncio.Lock()
    return _VENV_LOCK


def get_skill_venv_python(venv_dir: Path | None = None) -> Path:
    """Return the Python executable path inside the isolated skills venv."""
    target = venv_dir or SKILL_VENV_DIR
    if os.name == "nt":
        return target / "Scripts" / "python.exe"
    return target / "bin" / "python"


def _find_venv_site_packages(venv_dir: Path | None = None) -> list[Path]:
    target = venv_dir or SKILL_VENV_DIR
    if not target.exists():
        return []
    candidates: list[Path] = []
    if os.name == "nt":
        sp = target / "Lib" / "site-packages"
        if sp.is_dir():
            candidates.append(sp)
    else:
        for sp in sorted(target.glob("lib/python*/site-packages")):
            if sp.is_dir():
                candidates.append(sp)
        for sp in sorted(target.glob("lib64/python*/site-packages")):
            if sp.is_dir() and sp not in candidates:
                candidates.append(sp)
    return candidates


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    return f"{text[:limit]}\n... [truncated {omitted} chars]"


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _normalize_script_name(script_name: str) -> str:
    name = script_name.strip()
    changed = True
    while changed:
        changed = False
        for prefix in _STRIP_PREFIXES:
            if name.startswith(prefix):
                name = name[len(prefix) :]
                changed = True
    return name


def resolve_skill_path(script_name: str) -> tuple[str, Path] | tuple[None, str]:
    """Normalize and safely confine a skill filename to SKILLS_DIR."""
    normalized = _normalize_script_name(script_name)
    if not normalized or normalized in (".", ".."):
        return None, "ERROR: Invalid script_name."

    skills_root = SKILLS_DIR.resolve()
    script_path = (skills_root / normalized).resolve()
    if not script_path.is_relative_to(skills_root):
        return None, "ERROR: Path traversal outside skills directory is not allowed."
    if script_path.suffix != ".py":
        return None, f"ERROR: '{normalized}' must be a .py Python script."

    rel_name = script_path.relative_to(skills_root).as_posix()
    return rel_name, script_path


def validate_syntax(script_path: Path) -> tuple[ast.Module | None, str | None]:
    """Parse a Python script with AST and return (tree, error_message)."""
    try:
        source = script_path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, f"ERROR: Could not read '{script_path.name}': {exc}"
    try:
        tree = ast.parse(source, filename=str(script_path))
        return tree, None
    except SyntaxError as exc:
        line = exc.lineno or "?"
        col = exc.offset or "?"
        return None, f"ERROR: SyntaxError in '{script_path.name}' at line {line}, col {col}: {exc.msg}"


def _uses_argparse(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name == "argparse" for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if node.module == "argparse":
                return True
    return False


def _inspect_argparse_args(tree: ast.Module) -> dict[str, dict[str, Any]]:
    """Inspect `*.add_argument(...)` calls in AST to detect positional args vs exact CLI flags."""
    detected: dict[str, dict[str, Any]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "add_argument"):
            continue
        str_args = [
            a.value
            for a in node.args
            if isinstance(a, ast.Constant) and isinstance(a.value, str)
        ]
        if not str_args:
            continue

        dest_override: str | None = None
        for kw in node.keywords:
            if (
                kw.arg == "dest"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
            ):
                dest_override = kw.value.value

        flags = [a for a in str_args if a.startswith("-")]
        if not flags:
            pos_name = dest_override or str_args[0]
            detected[pos_name.replace("-", "_")] = {"positional": True, "flag": ""}
        else:
            long_flags = [f for f in flags if f.startswith("--")]
            chosen_flag = long_flags[0] if long_flags else flags[0]
            dest = dest_override or chosen_flag.lstrip("-").replace("-", "_")
            detected[dest] = {"positional": False, "flag": chosen_flag}
    return detected


def _build_sanitized_env(activate_skill_venv: bool = True) -> dict[str, str]:
    """Build a minimal subprocess env without parent API keys or .env secrets."""
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    env: dict[str, str] = {
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TMPDIR": str(TMP_DIR),
    }
    for key in _SAFE_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val

    if activate_skill_venv and SKILL_VENV_DIR.exists():
        venv_bin = get_skill_venv_python().parent
        env["VIRTUAL_ENV"] = str(SKILL_VENV_DIR.resolve())
        existing_path = env.get("PATH", "")
        env["PATH"] = f"{venv_bin}{os.pathsep}{existing_path}" if existing_path else str(venv_bin)
    return env


async def _run_subproc(
    cmd: list[str],
    *,
    timeout: int,
    env: dict[str, str],
    cwd: Path = WORKSPACE_DIR,
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd),
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.communicate()
        raise
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.communicate()
        raise
    return (
        proc.returncode or 0,
        stdout_b.decode("utf-8", errors="replace").strip(),
        stderr_b.decode("utf-8", errors="replace").strip(),
    )


async def ensure_skill_venv() -> Path:
    """Ensure the isolated skills virtual environment (`workspace/.venv`) exists."""
    skill_py = get_skill_venv_python()
    if skill_py.exists():
        return skill_py

    async with _get_venv_lock():
        skill_py = get_skill_venv_python()
        if skill_py.exists():
            return skill_py

        WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
        env = _build_sanitized_env(activate_skill_venv=False)

        rc, _, stderr = await _run_subproc(
            [sys.executable, "-m", "venv", str(SKILL_VENV_DIR)],
            timeout=120,
            env=env,
        )

        # Fallback for uv-created outer venvs where stdlib ensurepip may be absent
        if rc != 0 or not skill_py.exists():
            uv_bin = shutil.which("uv")
            if uv_bin:
                shutil.rmtree(SKILL_VENV_DIR, ignore_errors=True)
                rc2, _, stderr2 = await _run_subproc(
                    [uv_bin, "venv", "--seed", "--python", sys.executable, str(SKILL_VENV_DIR)],
                    timeout=120,
                    env=env,
                )
                if rc2 != 0 or not skill_py.exists():
                    raise RuntimeError(
                        f"Failed to create isolated skills venv at {SKILL_VENV_DIR}: "
                        f"{stderr2 or stderr}"
                    )
            else:
                raise RuntimeError(
                    f"Failed to create isolated skills venv at {SKILL_VENV_DIR}: {stderr}"
                )

        _invalidate_env_cache()
        return skill_py


def validate_package_specs(packages: str) -> tuple[list[str] | None, str | None]:
    """Split and validate a space/comma-separated list of PEP 508 PyPI package specs."""
    tokens = [t.strip() for t in re.split(r"[\s,]+", packages.strip()) if t.strip()]
    if not tokens:
        return None, "ERROR: Provide one or more package names (e.g. 'beautifulsoup4 lxml')."

    valid: list[str] = []
    for tok in tokens:
        if tok.startswith("-") or "/" in tok or "\\" in tok or "://" in tok:
            return None, (
                f"ERROR: Rejected package spec '{tok}'. Only PyPI package names/version "
                f"specifiers (e.g. 'httpx>=0.27') are allowed — no flags, URLs, or paths."
            )
        if not _PKG_SPEC_RE.match(tok):
            return None, f"ERROR: Invalid package specifier '{tok}'."
        valid.append(tok)
    return valid, None


def _record_installed_requirements(specs: list[str]) -> None:
    existing: dict[str, str] = {}
    if SKILL_REQUIREMENTS_FILE.exists():
        for line in SKILL_REQUIREMENTS_FILE.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            pkg_key = re.split(r"[=<>!~\[ ]", stripped, maxsplit=1)[0].lower()
            existing[pkg_key] = stripped

    for spec in specs:
        pkg_key = re.split(r"[=<>!~\[ ]", spec, maxsplit=1)[0].lower()
        existing[pkg_key] = spec

    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    header = "# Packages installed into workspace/.venv by the agent skill engine\n"
    body = "\n".join(existing[k] for k in sorted(existing))
    SKILL_REQUIREMENTS_FILE.write_text(f"{header}{body}\n", encoding="utf-8")


async def install_skill_packages_impl(packages: str) -> str:
    """Install PyPI packages into the isolated `workspace/.venv` via pip."""
    specs, err = validate_package_specs(packages)
    if err or not specs:
        return err or "ERROR: No valid packages provided."

    if _CONFIRM_REQUIRED:
        if _PACKAGE_APPROVAL_CALLBACK is None:
            return "ERROR: Approval required to install packages, but no approval callback is configured."
        approved = await _PACKAGE_APPROVAL_CALLBACK(specs)
        if not approved:
            return f"ERROR: Installation of {', '.join(specs)} was declined by the user."

    try:
        skill_py = await ensure_skill_venv()
    except RuntimeError as exc:
        return f"ERROR: {exc}"

    env = _build_sanitized_env(activate_skill_venv=True)
    cmd = [
        str(skill_py),
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        *specs,
    ]
    try:
        rc, stdout, stderr = await _run_subproc(
            cmd, timeout=PIP_INSTALL_TIMEOUT, env=env
        )
    except asyncio.TimeoutError:
        return f"ERROR: pip install timed out after {PIP_INSTALL_TIMEOUT}s."

    # Fallback if venv lacks pip module but `uv` is installed
    if rc != 0 and "No module named pip" in stderr:
        uv_bin = shutil.which("uv")
        if uv_bin:
            try:
                rc, stdout, stderr = await _run_subproc(
                    [uv_bin, "pip", "install", "--python", str(skill_py), *specs],
                    timeout=PIP_INSTALL_TIMEOUT,
                    env=env,
                )
            except asyncio.TimeoutError:
                return f"ERROR: uv pip install timed out after {PIP_INSTALL_TIMEOUT}s."

    if rc != 0:
        return (
            f"ERROR: Package installation failed (EXIT_CODE={rc}).\n"
            f"STDERR:\n{_truncate(stderr or stdout, limit=3000)}"
        )

    _record_installed_requirements(specs)
    _invalidate_env_cache()
    rel_venv = (
        SKILL_VENV_DIR.relative_to(ROOT_DIR)
        if SKILL_VENV_DIR.is_relative_to(ROOT_DIR)
        else SKILL_VENV_DIR
    )
    return f"Installed {', '.join(specs)} into isolated skills venv ({rel_venv})."


async def reset_skill_venv() -> str:
    """Wipe and recreate `workspace/.venv` cleanly."""
    async with _get_venv_lock():
        if SKILL_VENV_DIR.exists():
            shutil.rmtree(SKILL_VENV_DIR)
        _invalidate_env_cache()
    try:
        skill_py = await ensure_skill_venv()
    except RuntimeError as exc:
        return f"ERROR: {exc}"
    return f"Recreated clean skills venv at {skill_py.parent.parent}."


def load_registry() -> dict[str, dict[str, Any]]:
    if not REGISTRY_FILE.exists():
        return {}
    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def save_registry(
    data: dict[str, dict[str, Any]], *, bump_version: bool = True
) -> None:
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    REGISTRY_FILE.write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if bump_version:
        _bump_registry_version()


def _record_run_stats(
    rel_name: str,
    ok: bool,
    sha: str,
    error_snippet: str = "",
    duration_ms: int = 0,
) -> None:
    if ok:
        _VERIFIED_HASHES[rel_name] = sha

    registry = load_registry()
    if rel_name not in registry:
        return

    entry = registry[rel_name]
    prev_runs = int(entry.get("run_count", 0))
    new_runs = prev_runs + 1
    entry["run_count"] = new_runs
    entry["last_run_at"] = _utc_now()
    if duration_ms > 0:
        entry["last_duration_ms"] = duration_ms
        prev_avg = float(entry.get("avg_duration_ms", 0) or 0)
        entry["avg_duration_ms"] = round(
            ((prev_avg * prev_runs) + duration_ms) / new_runs, 1
        )
    if ok:
        entry["success_count"] = int(entry.get("success_count", 0)) + 1
        entry["consecutive_failures"] = 0
        entry["last_error"] = ""
    else:
        entry["fail_count"] = int(entry.get("fail_count", 0)) + 1
        entry["consecutive_failures"] = int(entry.get("consecutive_failures", 0)) + 1
        entry["last_error"] = error_snippet[:400]
    save_registry(registry, bump_version=False)


_MISSING_MOD_RE = re.compile(r"ModuleNotFoundError:\s+No module named ['\"]([^'\"]+)['\"]")


def _extract_missing_module(stderr: str) -> str | None:
    match = _MISSING_MOD_RE.search(stderr or "")
    if not match:
        return None
    return match.group(1).split(".")[0]


async def _run_python_file(
    skill_py: Path,
    script_path: Path,
    parsed_args: list[str],
    stdin_data: str,
    effective_timeout: int,
) -> tuple[int, str, str, int]:
    cmd = [str(skill_py), str(script_path), *parsed_args]
    t0 = time.perf_counter()
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(WORKSPACE_DIR),
        env=_build_sanitized_env(activate_skill_venv=True),
        stdin=asyncio.subprocess.PIPE if stdin_data else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdin_bytes = stdin_data.encode("utf-8") if stdin_data else None
    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(input=stdin_bytes),
            timeout=effective_timeout,
        )
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.communicate()
        raise
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.communicate()
        raise

    duration_ms = int((time.perf_counter() - t0) * 1000)
    stdout = _truncate(stdout_bytes.decode("utf-8", errors="replace").strip())
    stderr = _truncate(stderr_bytes.decode("utf-8", errors="replace").strip())
    return proc.returncode or 0, stdout, stderr, duration_ms


async def execute_scratch(
    code: str,
    stdin_data: str = "",
    timeout: int | None = None,
) -> ExecutionResult:
    """Execute throwaway exploratory Python code in workspace/.venv without polluting /skills/."""
    if not code.strip():
        return ExecutionResult(ok=False, returncode=None, stdout="", stderr="", error="ERROR: Empty code.")

    try:
        ast.parse(code, filename="<scratch>")
    except SyntaxError as exc:
        line = exc.lineno or "?"
        col = exc.offset or "?"
        return ExecutionResult(
            ok=False,
            returncode=None,
            stdout="",
            stderr="",
            error=f"ERROR: SyntaxError in scratch code at line {line}, col {col}: {exc.msg}",
        )

    if _CONFIRM_REQUIRED:
        if _SCRATCH_APPROVAL_CALLBACK is None:
            return ExecutionResult(
                ok=False,
                returncode=None,
                stdout="",
                stderr="",
                error="ERROR: Approval required to run scratch code, but no callback is configured.",
            )
        approved = await _SCRATCH_APPROVAL_CALLBACK(code, stdin_data)
        if not approved:
            return ExecutionResult(
                ok=False,
                returncode=None,
                stdout="",
                stderr="",
                error="ERROR: Scratch execution was declined by the user.",
            )

    try:
        skill_py = await ensure_skill_venv()
    except RuntimeError as exc:
        return ExecutionResult(ok=False, returncode=None, stdout="", stderr="", error=f"ERROR: {exc}")

    effective_timeout = (
        DEFAULT_SKILL_TIMEOUT
        if timeout is None
        else max(1, min(timeout, MAX_SKILL_TIMEOUT))
    )

    TMP_DIR.mkdir(parents=True, exist_ok=True)
    scratch_file = TMP_DIR / f"scratch_{uuid.uuid4().hex[:10]}.py"
    try:
        scratch_file.write_text(code, encoding="utf-8")
        rc, stdout, stderr, duration_ms = await _run_python_file(
            skill_py, scratch_file, [], stdin_data, effective_timeout
        )
    except asyncio.TimeoutError:
        return ExecutionResult(
            ok=False,
            returncode=None,
            stdout="",
            stderr="",
            error=f"ERROR: Scratch script timed out after {effective_timeout}s.",
        )
    finally:
        with contextlib.suppress(OSError):
            scratch_file.unlink()

    note = ""
    if rc != 0:
        missing = _extract_missing_module(stderr)
        if missing:
            note = (
                f"HINT: Missing package '{missing}' in workspace/.venv. "
                f"Install it via install_skill_packages('{missing}') and retry."
            )

    return ExecutionResult(
        ok=rc == 0,
        returncode=rc,
        stdout=stdout,
        stderr=stderr,
        duration_ms=duration_ms,
        note=note,
    )


async def _capture_argparse_help(script_path: Path) -> str:
    try:
        skill_py = await ensure_skill_venv()
        rc, stdout, _ = await _run_subproc(
            [str(skill_py), str(script_path), "--help"],
            timeout=3,
            env=_build_sanitized_env(activate_skill_venv=True),
        )
        if rc == 0 and stdout:
            return _truncate(stdout, limit=800)
    except Exception:
        pass
    return ""


async def execute_skill(
    script_name: str,
    script_args: str = "",
    stdin_data: str = "",
    timeout: int | None = None,
) -> ExecutionResult:
    """Validate, optionally approve, and execute a Python skill inside `workspace/.venv`."""
    resolved_name, path_or_err = resolve_skill_path(script_name)
    if resolved_name is None:
        return ExecutionResult(ok=False, returncode=None, stdout="", stderr="", error=str(path_or_err))
    script_path = path_or_err
    assert isinstance(script_path, Path)

    if not script_path.exists():
        return ExecutionResult(
            ok=False,
            returncode=None,
            stdout="",
            stderr="",
            error=f"ERROR: {resolved_name} does not exist in /skills/. Write it first.",
        )

    _, syntax_err = validate_syntax(script_path)
    if syntax_err:
        return ExecutionResult(ok=False, returncode=None, stdout="", stderr="", error=syntax_err)

    try:
        parsed_args = shlex.split(script_args) if script_args.strip() else []
    except ValueError as exc:
        return ExecutionResult(
            ok=False,
            returncode=None,
            stdout="",
            stderr="",
            error=f"ERROR: Could not parse script_args ({exc}).",
        )

    sha = _file_sha256(script_path)

    if _CONFIRM_REQUIRED and _APPROVED_HASHES.get(resolved_name) != sha:
        if _APPROVAL_CALLBACK is None:
            return ExecutionResult(
                ok=False,
                returncode=None,
                stdout="",
                stderr="",
                error=f"ERROR: Approval required to run '{resolved_name}', but no approval callback is configured.",
            )
        approved = await _APPROVAL_CALLBACK(
            resolved_name, script_path, parsed_args, stdin_data, sha
        )
        if not approved:
            return ExecutionResult(
                ok=False,
                returncode=None,
                stdout="",
                stderr="",
                error=f"ERROR: Execution of '{resolved_name}' was declined by the user.",
            )
        _APPROVED_HASHES[resolved_name] = sha

    try:
        skill_py = await ensure_skill_venv()
    except RuntimeError as exc:
        return ExecutionResult(ok=False, returncode=None, stdout="", stderr="", error=f"ERROR: {exc}")

    effective_timeout = (
        DEFAULT_SKILL_TIMEOUT
        if timeout is None
        else max(1, min(timeout, MAX_SKILL_TIMEOUT))
    )

    try:
        rc, stdout, stderr, duration_ms = await _run_python_file(
            skill_py, script_path, parsed_args, stdin_data, effective_timeout
        )
    except asyncio.TimeoutError:
        err_msg = f"ERROR: Script '{resolved_name}' timed out after {effective_timeout}s."
        _record_run_stats(resolved_name, ok=False, sha=sha, error_snippet=err_msg)
        return ExecutionResult(ok=False, returncode=None, stdout="", stderr="", error=err_msg, sha256=sha)

    registry = load_registry()
    reg_entry = registry.get(resolved_name)
    note = ""

    # Auto-restore declared dependencies once if ModuleNotFoundError hits a fresh workspace/.venv
    if rc != 0:
        missing = _extract_missing_module(stderr)
        if missing:
            declared_deps = (reg_entry or {}).get("dependencies") or []
            if declared_deps:
                install_msg = await install_skill_packages_impl(" ".join(declared_deps))
                if not install_msg.startswith("ERROR:"):
                    try:
                        rc, stdout, stderr, duration_ms = await _run_python_file(
                            skill_py, script_path, parsed_args, stdin_data, effective_timeout
                        )
                        note = f"[Auto-restored declared dependencies into workspace/.venv: {', '.join(declared_deps)}]"
                    except asyncio.TimeoutError:
                        err_msg = f"ERROR: Script '{resolved_name}' timed out after {effective_timeout}s."
                        _record_run_stats(resolved_name, ok=False, sha=sha, error_snippet=err_msg)
                        return ExecutionResult(ok=False, returncode=None, stdout="", stderr="", error=err_msg, sha256=sha)
            if rc != 0:
                missing_after = _extract_missing_module(stderr) or missing
                note = (
                    f"HINT: Missing package '{missing_after}' in workspace/.venv. "
                    f"Install it via install_skill_packages('{missing_after}') and re-run."
                )

    ok = rc == 0
    _record_run_stats(
        resolved_name,
        ok=ok,
        sha=sha,
        error_snippet=stderr or f"EXIT_CODE={rc}",
        duration_ms=duration_ms,
    )

    if ok and reg_entry is None:
        note = (
            f"[NOTE: '{resolved_name}' succeeded and is verified, but is NOT yet registered. "
            f"Call register_skill(...) to save it for future sessions, or delete_skill('{resolved_name}') "
            f"if it was only a one-off probe.]"
        )

    return ExecutionResult(
        ok=ok,
        returncode=rc,
        stdout=stdout,
        stderr=stderr,
        sha256=sha,
        duration_ms=duration_ms,
        note=note,
    )


def _parse_params_json(
    params_json: str,
    argparse_info: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Validate optional parameter schema JSON for native StructuredTool promotion."""
    if not params_json.strip():
        return [], None
    try:
        raw = json.loads(params_json)
    except json.JSONDecodeError as exc:
        return None, f"ERROR: Invalid params_json ({exc}). Expected a JSON list of parameter objects."
    if not isinstance(raw, list):
        return None, "ERROR: params_json must be a JSON list of objects: [{\"name\": ..., \"type\": \"string|int|float|bool\", \"description\": ..., \"required\": true}]."

    valid_types = {"string", "str", "int", "integer", "float", "number", "bool", "boolean"}
    detected = argparse_info or {}
    cleaned: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            return None, f"ERROR: params_json[{idx}] must be an object."
        name = str(item.get("name", "")).strip()
        if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_-]*$", name):
            return None, f"ERROR: Invalid parameter name '{name}' in params_json[{idx}]."
        ptype = str(item.get("type", "string")).strip().lower()
        if ptype not in valid_types:
            return None, f"ERROR: Unsupported type '{ptype}' for parameter '{name}'."

        norm_key = name.replace("-", "_")
        inferred = detected.get(norm_key)

        if "positional" in item:
            positional = bool(item["positional"])
            flag = "" if positional else str(item.get("flag", f"--{name.replace('_', '-')}")).strip()
        elif "flag" in item:
            flag = str(item["flag"]).strip()
            positional = flag == ""
        elif inferred is not None:
            positional = bool(inferred["positional"])
            flag = str(inferred["flag"])
        else:
            positional = False
            flag = f"--{name.replace('_', '-')}"

        cleaned.append(
            {
                "name": name,
                "type": ptype,
                "description": str(item.get("description", "")).strip(),
                "required": bool(item.get("required", False)),
                "default": item.get("default"),
                "positional": positional,
                "flag": flag,
            }
        )
    return cleaned, None


async def register_verified_skill(
    script_name: str,
    description: str,
    usage: str = "",
    tags: str = "",
    dependencies: str = "",
    test_args: str = "",
    test_stdin: str = "",
    params_json: str = "",
) -> str:
    """Syntax-check, verify execution of current file hash, and register a skill."""
    resolved_name, path_or_err = resolve_skill_path(script_name)
    if resolved_name is None:
        return str(path_or_err)
    script_path = path_or_err
    assert isinstance(script_path, Path)

    if not script_path.exists():
        return f"ERROR: {resolved_name} does not exist in /skills/. Create and test it first."

    tree, syntax_err = validate_syntax(script_path)
    if syntax_err or tree is None:
        return syntax_err or "ERROR: Syntax validation failed."

    argparse_info = _inspect_argparse_args(tree) if _uses_argparse(tree) else {}
    params, params_err = _parse_params_json(params_json, argparse_info=argparse_info)
    if params_err or params is None:
        return params_err or "ERROR: Invalid params_json."

    dep_list: list[str] = []
    if dependencies.strip():
        dep_specs, dep_err = validate_package_specs(dependencies)
        if dep_err or dep_specs is None:
            return dep_err or "ERROR: Invalid dependencies list."
        dep_list = sorted(set(dep_specs))

    sha = _file_sha256(script_path)
    registry = load_registry()
    existing = registry.get(resolved_name, {})

    already_verified = (
        _VERIFIED_HASHES.get(resolved_name) == sha
        or (existing.get("sha256") == sha and bool(existing.get("verified_at")))
    )

    if not already_verified:
        if test_args.strip() or test_stdin:
            test_res = await execute_skill(
                resolved_name, script_args=test_args, stdin_data=test_stdin
            )
            if not test_res.ok:
                return (
                    f"ERROR: Verification smoke test failed for '{resolved_name}'. "
                    f"Fix the script before registering.\n\n{test_res.format_output()}"
                )
        else:
            return (
                f"ERROR: '{resolved_name}' has not been verified since its last edit. "
                f"Run run_python_skill(script_name='{resolved_name}', ...) and confirm EXIT_CODE=0 first "
                f"(or pass test_args/test_stdin to register_skill)."
            )

    tag_list = sorted(
        {t.strip().lower() for t in tags.split(",") if t.strip()}
    )
    docstring = (ast.get_docstring(tree) or "").strip()
    args_help = await _capture_argparse_help(script_path) if _uses_argparse(tree) else ""

    now = _utc_now()
    entry: dict[str, Any] = {
        "description": description.strip(),
        "usage": usage.strip(),
        "tags": tag_list,
        "dependencies": dep_list if dependencies.strip() else existing.get("dependencies", []),
        "docstring": docstring[:400],
        "args_help": args_help,
        "sha256": sha,
        "created_at": existing.get("created_at", now),
        "updated_at": now,
        "verified_at": now,
        "run_count": int(existing.get("run_count", 1)),
        "success_count": int(existing.get("success_count", 1)),
        "fail_count": int(existing.get("fail_count", 0)),
        "consecutive_failures": 0,
        "last_run_at": existing.get("last_run_at", now),
        "last_error": "",
    }
    if params:
        entry["parameters"] = params
    elif "parameters" in existing and not params_json.strip():
        entry["parameters"] = existing["parameters"]

    registry[resolved_name] = entry
    save_registry(registry)

    promoted_note = (
        f" Native tool 'skill_{Path(resolved_name).stem}' will be promoted on next turn."
        if entry.get("parameters")
        else ""
    )
    return f"Registered verified skill '{resolved_name}' (sha256={sha[:10]}).{promoted_note}"


def pin_skill_by_name(script_name: str, pinned: bool = True) -> str:
    """Pin or unpin a registered skill so it stays prioritized in native tool promotion."""
    resolved_name, path_or_err = resolve_skill_path(script_name)
    if resolved_name is None:
        return str(path_or_err)

    registry = load_registry()
    if resolved_name not in registry:
        return f"ERROR: Skill '{resolved_name}' is not registered. Register it first."

    registry[resolved_name]["pinned"] = pinned
    save_registry(registry)
    verb = "Pinned" if pinned else "Unpinned"
    return f"{verb} '{resolved_name}'."


def unregister_skill_by_name(script_name: str) -> str:
    """Remove a skill from registry.json while keeping its .py file on disk."""
    resolved_name, path_or_err = resolve_skill_path(script_name)
    if resolved_name is None:
        return str(path_or_err)

    registry = load_registry()
    if resolved_name not in registry:
        return f"ERROR: Skill '{resolved_name}' is not in registry.json."

    registry.pop(resolved_name, None)
    save_registry(registry)
    _VERIFIED_HASHES.pop(resolved_name, None)
    return f"Unregistered '{resolved_name}' (file kept in /skills/{resolved_name})."


def delete_skill_by_name(script_name: str) -> str:
    """Remove a skill script from disk and unregister it from registry.json."""
    resolved_name, path_or_err = resolve_skill_path(script_name)
    if resolved_name is None:
        return str(path_or_err)
    script_path = path_or_err
    assert isinstance(script_path, Path)

    removed_file = False
    if script_path.exists():
        script_path.unlink()
        removed_file = True

    registry = load_registry()
    removed_reg = registry.pop(resolved_name, None) is not None
    if removed_reg:
        save_registry(registry)

    _VERIFIED_HASHES.pop(resolved_name, None)
    _APPROVED_HASHES.pop(resolved_name, None)

    if not removed_file and not removed_reg:
        return f"ERROR: Skill '{resolved_name}' not found on disk or in registry."

    parts = []
    if removed_file:
        parts.append("deleted file")
    if removed_reg:
        parts.append("removed registry entry")
    return f"Skill '{resolved_name}': {', '.join(parts)}."


def prune_registry() -> list[str]:
    """Remove registry entries whose files no longer exist on disk."""
    registry = load_registry()
    orphans = [name for name in sorted(registry) if not (SKILLS_DIR / name).exists()]
    if orphans:
        for name in orphans:
            registry.pop(name, None)
        save_registry(registry)
    return orphans


def _tokenize_query(query: str) -> list[str]:
    return [t for t in re.split(r"[^a-zA-Z0-9]+", query.lower()) if len(t) >= 2]


def _score_skill_match(tokens: list[str], name: str, meta: dict[str, Any]) -> int:
    if not tokens:
        return 1
    primary = " ".join([name, " ".join(meta.get("tags", []) or [])]).lower()
    secondary = " ".join(
        [
            str(meta.get("description", "")),
            str(meta.get("usage", "")),
            " ".join(meta.get("dependencies", []) or []),
            str(meta.get("docstring", "")),
        ]
    ).lower()
    score = 0
    for tok in tokens:
        if tok in primary:
            score += 3
        elif tok in secondary:
            score += 1
    return score


def render_skill_index(max_entries: int = 25) -> str:
    """Compact 1-line-per-skill index injected into system prompts for instant post-/clear recall."""
    registry = load_registry()
    disk_scripts = sorted(
        p.relative_to(SKILLS_DIR).as_posix()
        for p in SKILLS_DIR.rglob("*.py")
        if p.is_file()
    )
    unregistered_count = sum(1 for s in disk_scripts if s not in registry)

    if not registry and unregistered_count == 0:
        return "Available skills index: (none yet — create reusable skills in /skills/ when solving new tasks)."

    ranked = sorted(
        registry.items(),
        key=lambda kv: (
            0 if kv[1].get("pinned") else 1,
            -int(kv[1].get("run_count", 0)),
            kv[0],
        ),
    )

    lines: list[str] = []
    if ranked:
        lines.append(f"Registered skills index ({len(ranked)} total — reuse before forging new scripts):")
        for name, meta in ranked[:max_entries]:
            tags = ",".join(meta.get("tags") or [])
            tag_part = f" [{tags}]" if tags else ""
            native = f" (native: skill_{Path(name).stem})" if meta.get("parameters") else ""
            pin = " ★" if meta.get("pinned") else ""
            desc = str(meta.get("description", "")).strip()
            usage = str(meta.get("usage", "")).strip()
            usage_part = f" | args: {usage}" if usage else ""
            lines.append(f"- {name}{pin}{native}{tag_part}: {desc}{usage_part}")
        if len(ranked) > max_entries:
            lines.append(f"  (+{len(ranked) - max_entries} more — use list_skills(query=...) to search)")

    if unregistered_count:
        lines.append(
            f"Note: {unregistered_count} unregistered script(s) exist in /skills/ — call list_skills() to inspect."
        )
    return "\n".join(lines)


def format_skill_list(query: str = "") -> str:
    """Return a structured, multi-token ranked listing of registered and unregistered skills."""
    q = query.strip()
    tokens = _tokenize_query(q)
    registry = load_registry()
    disk_scripts = sorted(
        p.relative_to(SKILLS_DIR).as_posix()
        for p in SKILLS_DIR.rglob("*.py")
        if p.is_file()
    )

    scored_reg: list[tuple[int, str, dict[str, Any]]] = []
    for name, meta in registry.items():
        if not q:
            scored_reg.append((1, name, meta))
        else:
            score = _score_skill_match(tokens or [q.lower()], name, meta)
            if score > 0:
                scored_reg.append((score, name, meta))

    scored_reg.sort(
        key=lambda item: (
            -item[0],
            0 if item[2].get("pinned") else 1,
            -int(item[2].get("run_count", 0)),
            item[1],
        )
    )

    lines: list[str] = []
    if scored_reg:
        lines.append("Registered skills:")
        for _, name, meta in scored_reg:
            script_path = SKILLS_DIR / name
            flags: list[str] = []
            if meta.get("pinned"):
                flags.append("★ pinned")
            if not script_path.exists():
                flags.append("MISSING ON DISK")
            else:
                reg_sha = meta.get("sha256")
                if reg_sha and _file_sha256(script_path) != reg_sha:
                    flags.append("MODIFIED — re-verify")
            consec_fail = int(meta.get("consecutive_failures", 0))
            if consec_fail >= 2:
                flags.append(f"FLAKY: {consec_fail} recent failures")
            if meta.get("parameters"):
                flags.append(f"native tool: skill_{Path(name).stem}")

            badge = f" [{' | '.join(flags)}]" if flags else ""
            tags = meta.get("tags") or []
            tag_str = f" tags=[{', '.join(tags)}]" if tags else ""
            desc = meta.get("description", "").strip()
            usage = meta.get("usage", "").strip()
            runs = int(meta.get("run_count", 0))
            ok_runs = int(meta.get("success_count", 0))
            avg_ms = meta.get("avg_duration_ms")
            speed = f", avg {avg_ms:.0f}ms" if avg_ms else ""
            health = f" ({ok_runs}/{runs} ok{speed})" if runs else ""
            lines.append(
                f'- {name}{badge}{health}{tag_str}: {desc} | '
                f'Usage: run_python_skill(script_name="{name}", script_args="{usage}")'
            )

    def matches_unregistered(script: str) -> bool:
        if not q:
            return True
        low = script.lower()
        return any(tok in low for tok in (tokens or [q.lower()]))

    unregistered = [
        s for s in disk_scripts if s not in registry and matches_unregistered(s)
    ]
    if unregistered:
        if lines:
            lines.append("")
        lines.append(
            "Unregistered scripts in /skills/ (inspect with read_file, test, then register or delete):"
        )
        for name in unregistered:
            lines.append(f"- {name}")

    if not lines:
        if q:
            return f"No skills matching '{query}'."
        return "No skills found yet in /skills/."

    return "\n".join(lines)


def get_python_env_summary() -> str:
    """Inspect the isolated skills venv (`workspace/.venv`), NOT the main harness venv."""
    global _CACHED_ENV_SUMMARY
    if _CACHED_ENV_SUMMARY is not None:
        return _CACHED_ENV_SUMMARY

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    skill_py = get_skill_venv_python()
    rel_venv = (
        SKILL_VENV_DIR.relative_to(ROOT_DIR)
        if SKILL_VENV_DIR.is_relative_to(ROOT_DIR)
        else SKILL_VENV_DIR
    )

    lines = [
        f"Skills venv: {rel_venv} (isolated from main harness venv)",
        f"Python: {py_ver}",
        f"Skill timeout: default={DEFAULT_SKILL_TIMEOUT}s, max={MAX_SKILL_TIMEOUT}s",
        "Subprocess env: sanitized (parent API keys stripped; TMPDIR=workspace/tmp)",
    ]

    if not skill_py.exists():
        lines.append(
            "Status: not initialized yet (created automatically on first run_python_skill or install_skill_packages call)."
        )
        lines.append(
            "Installed packages in skills venv: (none yet — standard library ready; use install_skill_packages to add PyPI packages)."
        )
        return "\n".join(lines)

    site_paths = _find_venv_site_packages()
    installed: dict[str, str] = {}
    if site_paths:
        for dist in importlib.metadata.distributions(path=[str(p) for p in site_paths]):
            name = (dist.metadata.get("Name") or "").strip()
            if name and name.lower() not in ("pip", "setuptools", "wheel"):
                installed[name.lower()] = f"{name}=={dist.version}"

    lines.append(f"Interpreter: {skill_py}")
    if installed:
        sorted_pkgs = [installed[k] for k in sorted(installed)]
        shown = ", ".join(sorted_pkgs[:50])
        suffix = f" (+{len(sorted_pkgs) - 50} more)" if len(sorted_pkgs) > 50 else ""
        lines.append(f"Installed packages in skills venv ({len(sorted_pkgs)}): {shown}{suffix}")
    else:
        lines.append(
            "Installed packages in skills venv: standard library only (use install_skill_packages to install PyPI packages)."
        )

    _CACHED_ENV_SUMMARY = "\n".join(lines)
    return _CACHED_ENV_SUMMARY
