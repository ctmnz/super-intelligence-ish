"""Path-normalizing Deep Agents backends that prevent nested/duplicated host root paths."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from deepagents.backends import FilesystemBackend, LocalShellBackend


def normalize_workspace_key(key: str, root_prefixes: list[str]) -> str:
    """Normalize a tool file path so repeating the host root directory never creates nested copies.

    Examples (when root_dir is '/path/to/my/project/working_dir'):
      '/path/to/my/project/working_dir/task_dir/a.html' -> '/task_dir/a.html'
      'path/to/my/project/working_dir/task_dir/a.html'  -> '/task_dir/a.html'
      './path/to/my/project/working_dir/task_dir'       -> '/task_dir'
      '/path/to/my/project/working_dir'                 -> '/'
      '/task_dir/a.html'                                -> '/task_dir/a.html'
      'task_dir/a.html'                                 -> '/task_dir/a.html'
    """
    raw = (key or "").strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    raw = re.sub(r"/{2,}", "/", raw)

    if not raw or raw in (".", "/"):
        return "/"

    changed = True
    while changed:
        changed = False
        for prefix in root_prefixes:
            pref = prefix.rstrip("/")
            if not pref:
                continue
            pref_rel = pref.lstrip("/")
            if raw == pref or raw == pref_rel:
                return "/"
            if raw.startswith(pref + "/"):
                raw = raw[len(pref):]
                changed = True
                break
            if pref_rel and raw.startswith(pref_rel + "/"):
                raw = raw[len(pref_rel):]
                changed = True
                break
            while raw.startswith("./"):
                raw = raw[2:]
                changed = True

    if not raw or raw in (".", "/"):
        return "/"
    return raw if raw.startswith("/") else f"/{raw}"


def _collect_root_prefixes(cwd: Path, raw_root: str | Path | None) -> list[str]:
    candidates: set[str] = set()
    for p in (cwd, Path(raw_root) if raw_root is not None else None):
        if p is None:
            continue
        s = str(p).replace("\\", "/").rstrip("/")
        if s:
            candidates.add(s)
        try:
            r = str(p.resolve()).replace("\\", "/").rstrip("/")
            if r:
                candidates.add(r)
        except OSError:
            pass
    # Sort longest first so more specific prefixes match before shorter ones
    return sorted(candidates, key=len, reverse=True)


class NormalizedFilesystemBackend(FilesystemBackend):
    """FilesystemBackend that strips redundant host root_dir prefixes in virtual_mode."""

    def __init__(
        self,
        root_dir: str | Path | None = None,
        virtual_mode: bool = True,
        max_file_size_mb: int = 10,
    ) -> None:
        super().__init__(
            root_dir=root_dir,
            virtual_mode=virtual_mode,
            max_file_size_mb=max_file_size_mb,
        )
        self._root_prefixes = _collect_root_prefixes(self.cwd, root_dir)

    def _resolve_path(self, key: str) -> Path:
        if self.virtual_mode:
            key = normalize_workspace_key(key, self._root_prefixes)
        return super()._resolve_path(key)


class NormalizedLocalShellBackend(LocalShellBackend):
    """LocalShellBackend that strips redundant host root_dir prefixes in virtual_mode."""

    def __init__(
        self,
        root_dir: str | Path | None = None,
        *,
        virtual_mode: bool = True,
        timeout: int = 120,
        max_output_bytes: int = 100000,
        env: dict[str, str] | None = None,
        inherit_env: bool = False,
    ) -> None:
        super().__init__(
            root_dir=root_dir,
            virtual_mode=virtual_mode,
            timeout=timeout,
            max_output_bytes=max_output_bytes,
            env=env,
            inherit_env=inherit_env,
        )
        self._root_prefixes = _collect_root_prefixes(self.cwd, root_dir)

    def _resolve_path(self, key: str) -> Path:
        if self.virtual_mode:
            key = normalize_workspace_key(key, self._root_prefixes)
        return super()._resolve_path(key)
