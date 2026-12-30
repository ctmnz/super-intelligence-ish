import asyncio
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.styles import Style

from config import (
    AgentConfig,
    VALID_BACKENDS,
    VALID_REASONING_EFFORTS,
    VALID_THINKING_MODES,
)
from tools import ROOT_DIR, WORKSPACE_DIR

COMMAND_SPECS: list[tuple[str, str]] = [
    ("/help", "Show all commands and keybindings"),
    ("/clear", "Start a fresh conversation thread (aliases: /clean, /new)"),
    ("/model", "Show or switch model: /model [name]"),
    ("/reasoning", "Show or switch reasoning effort: /reasoning [level]"),
    ("/penalty", "Show or set repetition penalty: /penalty [rep [freq [pres]]]"),
    ("/thinking", "Toggle thinking display: /thinking [off|summary|stream]"),
    ("/backend", "Switch backend: /backend [filesystem|shell]"),
    ("/team", "Toggle multi-agent team mode vs single-agent mode"),
    ("/agents", "Inspect configured agent roles, reasoning efforts, and tools"),
    ("/confirm", "Toggle human approval before running new/modified skills"),
    ("/tools", "List all tools bound to DeepAgent (including promoted skills)"),
    ("/skills", "Manage skills: /skills [list|inspect|register|unregister|adopt|pin|unpin|delete|prune]"),
    ("/venv", "Manage isolated skills venv: /venv [status | install <pkgs> | reset]"),
    ("/reload", "Rebuild agent to pick up newly promoted skill tools"),
    ("/graph", "Inspect DeepAgent's compiled LangGraph nodes and edges"),
    ("/state", "Inspect checkpointer state, message counts, and todos"),
    ("/history", "Show recent thread messages: /history [n]"),
    ("/workflow", "Show a concise visual agent/role timeline of the last turn"),
    ("/inspect", "Print full untruncated trace of the last turn"),
    ("/export", "Export current session transcript to Markdown"),
    ("/debug", "Toggle verbose LangGraph & middleware tracing"),
    ("/exit", "Exit the CLI (alias: /quit)"),
]


def _colors_enabled() -> bool:
    if os.getenv("NO_COLOR") is not None:
        return False
    return sys.stdout.isatty()


class Ansi:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    ITALIC = "\033[3m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    MAGENTA = "\033[35m"
    CYAN = "\033[36m"
    GRAY = "\033[90m"


def style_text(text: str, *codes: str) -> str:
    if not _colors_enabled() or not codes:
        return text
    return f"{''.join(codes)}{text}{Ansi.RESET}"


def format_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


def format_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                elif "text" in item:
                    parts.append(str(item["text"]))
        return "\n".join(p for p in parts if p)
    return str(content)


def preview(text: str, max_len: int = 200) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_len:
        return cleaned
    return f"{cleaned[:max_len]}... ({len(text)} chars)"


class RepetitionLoopError(RuntimeError):
    """Raised by RepetitionGuard when streamed generation gets stuck repeating."""


class RepetitionGuard:
    """Detect runaway consecutive-line or inline-phrase repetition in streamed output."""

    def __init__(self, max_repeats: int = 5, min_line_len: int = 16) -> None:
        self.max_repeats = max_repeats
        self.min_line_len = min_line_len
        self._bufs: dict[str, str] = {}
        self._last_line: dict[str, str] = {}
        self._streak: dict[str, int] = {}

    def reset(self, channel: str | None = None) -> None:
        if channel is None:
            self._bufs.clear()
            self._last_line.clear()
            self._streak.clear()
        else:
            self._bufs.pop(channel, None)
            self._last_line.pop(channel, None)
            self._streak.pop(channel, None)

    def feed(self, channel: str, delta: str) -> None:
        if self.max_repeats <= 0 or not delta:
            return
        buf = self._bufs.get(channel, "") + delta

        while "\n" in buf:
            raw_line, buf = buf.split("\n", 1)
            norm = " ".join(raw_line.split())
            if len(norm) < self.min_line_len:
                continue
            if norm == self._last_line.get(channel):
                streak = self._streak.get(channel, 1) + 1
                self._streak[channel] = streak
                if streak >= self.max_repeats:
                    raise RepetitionLoopError(
                        f"line repeated {streak}x in {channel}: {preview(norm, max_len=100)!r}"
                    )
            else:
                self._last_line[channel] = norm
                self._streak[channel] = 1

        # Catch single-line runaway repetition when the model omits newlines
        if len(buf) >= self.min_line_len * self.max_repeats:
            tail = buf[-1600:]
            max_unit = min(160, len(tail) // self.max_repeats)
            for unit_len in range(self.min_line_len, max_unit + 1):
                unit = tail[-unit_len:]
                if unit.strip() and tail.endswith(unit * self.max_repeats):
                    raise RepetitionLoopError(
                        f"phrase repeated {self.max_repeats}x in {channel}: {preview(unit, max_len=100)!r}"
                    )
            buf = tail

        self._bufs[channel] = buf


@dataclass
class SessionStats:
    thread_id: str
    turns: int = 0
    in_tokens: int = 0
    out_tokens: int = 0
    last_turn_events: list[dict[str, Any]] = field(default_factory=list)


_ACTIVE_SPINNER: "AsyncSpinner | None" = None
_ACTIVE_ESC_WATCHER: "DoubleEscWatcher | None" = None


async def pause_active_spinner() -> None:
    if _ACTIVE_SPINNER is not None:
        await _ACTIVE_SPINNER.stop()


def resume_active_spinner(label: str | None = None) -> None:
    if _ACTIVE_SPINNER is not None:
        if label:
            _ACTIVE_SPINNER.set_label(label)
        _ACTIVE_SPINNER.start()


def pause_esc_watcher() -> None:
    if _ACTIVE_ESC_WATCHER is not None:
        _ACTIVE_ESC_WATCHER.pause()


def resume_esc_watcher() -> None:
    if _ACTIVE_ESC_WATCHER is not None:
        _ACTIVE_ESC_WATCHER.resume()


class DoubleEscWatcher:
    """Detect double-tap Esc on stdin while the agent is working without breaking output or Ctrl+C."""

    def __init__(
        self,
        on_cancel: Callable[[], None],
        on_first_esc: Callable[[], None] | None = None,
        window_seconds: float = 0.8,
    ) -> None:
        self._on_cancel = on_cancel
        self._on_first_esc = on_first_esc
        self._window = window_seconds
        self._fd: int | None = None
        self._old_attrs: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_esc: float = 0.0
        self._active = False
        self.triggered = False

    def start(self) -> None:
        global _ACTIVE_ESC_WATCHER
        if self._active or not sys.stdin.isatty():
            return
        try:
            import termios
        except ImportError:
            return

        try:
            fd = sys.stdin.fileno()
            old_attrs = termios.tcgetattr(fd)
            new_attrs = termios.tcgetattr(fd)
            # Disable canonical line-buffering and echo only; keep ISIG (Ctrl+C) and OPOST (newlines)
            new_attrs[3] &= ~(termios.ICANON | termios.ECHO)
            new_attrs[6][termios.VMIN] = 0
            new_attrs[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, new_attrs)
        except Exception:
            return

        self._fd = fd
        self._old_attrs = old_attrs
        self._loop = asyncio.get_running_loop()
        self._loop.add_reader(fd, self._on_readable)
        self._active = True
        _ACTIVE_ESC_WATCHER = self

    def pause(self) -> None:
        if not self._active:
            return
        self._teardown_fd()
        self._active = False

    def resume(self) -> None:
        if not self._active and not self.triggered:
            self.start()

    def stop(self) -> None:
        global _ACTIVE_ESC_WATCHER
        self._teardown_fd()
        self._active = False
        if _ACTIVE_ESC_WATCHER is self:
            _ACTIVE_ESC_WATCHER = None

    def _teardown_fd(self) -> None:
        if self._loop is not None and self._fd is not None:
            try:
                self._loop.remove_reader(self._fd)
            except Exception:
                pass
        if self._fd is not None and self._old_attrs is not None:
            try:
                import termios

                termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old_attrs)
            except Exception:
                pass
        self._fd = None
        self._old_attrs = None
        self._loop = None

    def _on_readable(self) -> None:
        if self._fd is None or self.triggered:
            return
        try:
            data = os.read(self._fd, 32)
        except OSError:
            return
        if not data:
            return
        self.feed_bytes(data)

    def feed_bytes(self, data: bytes, now: float | None = None) -> None:
        """Process raw stdin bytes; ignores multi-byte ANSI sequences like arrow keys."""
        if self.triggered:
            return
        ts = time.monotonic() if now is None else now
        if data == b"\x1b\x1b":
            self.triggered = True
            self._on_cancel()
            return
        if data == b"\x1b":
            if self._last_esc and (ts - self._last_esc) <= self._window:
                self.triggered = True
                self._on_cancel()
            else:
                self._last_esc = ts
                if self._on_first_esc is not None:
                    self._on_first_esc()
            return
        # Any other key or ANSI escape sequence (e.g. \x1b[A arrow key) resets pending Esc
        self._last_esc = 0.0

    def __enter__(self) -> "DoubleEscWatcher":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


def flash_esc_hint() -> None:
    """Show immediate feedback on the first Esc tap during a turn."""
    if _ACTIVE_SPINNER is not None and _ACTIVE_SPINNER.is_running:
        _ACTIVE_SPINNER.set_label("Press Esc again to stop")
    elif sys.stdout.isatty():
        sys.stdout.write(style_text(" [Esc again to stop]", Ansi.YELLOW, Ansi.DIM))
        sys.stdout.flush()


class AsyncSpinner:
    """Non-blocking terminal spinner that clears itself cleanly before output."""

    FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

    def __init__(self, label: str = "Thinking", color: str = Ansi.CYAN) -> None:
        self._label = label
        self._color = color
        self._start = time.perf_counter()
        self._task: asyncio.Task[None] | None = None
        self._visible = False
        self._tty = sys.stdout.isatty()

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def set_label(self, label: str, color: str | None = None) -> None:
        self._label = label
        if color is not None:
            self._color = color

    def start(self) -> None:
        global _ACTIVE_SPINNER
        _ACTIVE_SPINNER = self
        if not self._tty or self._task is not None:
            return
        self._start = time.perf_counter()
        self._task = asyncio.create_task(self._spin())

    async def _spin(self) -> None:
        idx = 0
        try:
            while True:
                elapsed = time.perf_counter() - self._start
                frame = self.FRAMES[idx % len(self.FRAMES)]
                line = style_text(
                    f" {frame} {self._label} ({elapsed:.1f}s)",
                    self._color,
                )
                sys.stdout.write(f"\r\033[2K{line}")
                sys.stdout.flush()
                self._visible = True
                idx += 1
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            self.clear()

    def clear(self) -> None:
        if self._tty and self._visible:
            sys.stdout.write("\r\033[2K")
            sys.stdout.flush()
            self._visible = False

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self.clear()


class SlashCommandCompleter(Completer):
    """Context-aware completer for /commands and their known arguments."""

    ARG_OPTIONS: dict[str, tuple[str, ...]] = {
        "/reasoning": VALID_REASONING_EFFORTS,
        "/backend": VALID_BACKENDS,
        "/thinking": VALID_THINKING_MODES,
        "/skills": ("list", "inspect", "register", "unregister", "adopt", "pin", "unpin", "delete", "prune"),
        "/venv": ("status", "install", "reset"),
    }

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith("/"):
            return

        if " " not in text:
            for cmd, desc in COMMAND_SPECS:
                if cmd.startswith(text.lower()):
                    yield Completion(
                        cmd,
                        start_position=-len(text),
                        display=cmd,
                        display_meta=desc,
                    )
            return

        cmd, _, rest = text.partition(" ")
        options = self.ARG_OPTIONS.get(cmd.lower())
        if not options:
            return
        prefix = rest.lstrip()
        for opt in options:
            if opt.startswith(prefix.lower()):
                yield Completion(
                    opt,
                    start_position=-len(prefix),
                    display=opt,
                )


def build_prompt_session(
    cfg_getter: Callable[[], AgentConfig],
    stats_getter: Callable[[], SessionStats],
) -> PromptSession:
    kb = KeyBindings()

    @kb.add("enter")
    def _(event):
        event.current_buffer.validate_and_handle()

    @kb.add("escape", "enter")  # Alt+Enter / Option+Enter
    @kb.add("c-j")  # Ctrl+J fallback
    def _(event):
        event.current_buffer.insert_text("\n")

    style = Style.from_dict(
        {
            "prompt": "bold ansicyan",
            "rprompt": "ansibrightblack",
            "bottom-toolbar": "noreverse bg:#1a1d24 #9aa5ce",
            "bottom-toolbar.text": "noreverse bg:#1a1d24 #9aa5ce",
            "tb.dot": "noreverse bg:#1a1d24 #7dcfff bold",
            "tb.model": "noreverse bg:#1a1d24 #e2e8f0 bold",
            "tb.ok": "noreverse bg:#1a1d24 #9ece6a",
            "tb.warn": "noreverse bg:#1a1d24 #e0af68 bold",
            "tb.accent": "noreverse bg:#1a1d24 #bb9af7",
            "tb.muted": "noreverse bg:#1a1d24 #64748b",
            "tb.sep": "noreverse bg:#1a1d24 #3b4261",
            "tb.key": "noreverse bg:#1a1d24 #cbd5e1",
            "completion-menu.completion": "bg:#252526 #d4d4d4",
            "completion-menu.completion.current": "bg:#094771 #ffffff bold",
            "completion-menu.meta.completion": "bg:#252526 #888888",
            "completion-menu.meta.completion.current": "bg:#094771 #cccccc",
        }
    )

    def _seg_len(segments: list[tuple[str, str]]) -> int:
        return sum(len(text) for _, text in segments)

    def bottom_toolbar() -> FormattedText:
        cfg = cfg_getter()
        stats = stats_getter()
        cols = shutil.get_terminal_size((100, 24)).columns
        total_tok = stats.in_tokens + stats.out_tokens

        left: list[tuple[str, str]] = [
            ("class:tb.dot", " ● "),
            ("class:tb.model", cfg.model),
            ("class:tb.sep", "  ·  "),
            ("class:tb.muted", cfg.reasoning_effort),
            ("class:tb.sep", "  ·  "),
        ]

        if cfg.backend_kind == "shell":
            left.append(("class:tb.warn", "SHELL"))
        else:
            left.append(("class:tb.ok", "fs"))

        if cfg.team_mode:
            left.extend([("class:tb.sep", "  ·  "), ("class:tb.accent", "team")])
        else:
            left.extend([("class:tb.sep", "  ·  "), ("class:tb.muted", "single")])

        if cfg.confirm_skills:
            left.extend([("class:tb.sep", "  ·  "), ("class:tb.warn", "confirm")])
        if cfg.debug:
            left.extend([("class:tb.sep", "  ·  "), ("class:tb.warn", "debug")])
        if cfg.thinking_display == "stream":
            left.extend([("class:tb.sep", "  ·  "), ("class:tb.accent", "think")])

        turn_word = "turn" if stats.turns == 1 else "turns"
        stats_text = (
            f"{stats.turns} {turn_word} · {format_tokens(total_tok)} tok"
            if cols >= 95
            else f"{stats.turns}t · {format_tokens(total_tok)} tok"
        )
        left.extend([("class:tb.sep", "  ·  "), ("class:tb.muted", stats_text)])

        # Pick right-hand hint that fits cleanly on a single line without wrapping
        right_candidates: list[list[tuple[str, str]]] = [
            [
                ("class:tb.key", "Alt+Enter"),
                ("class:tb.muted", " newline"),
                ("class:tb.sep", " · "),
                ("class:tb.key", "/help"),
                ("class:tb.sep", " · "),
                ("class:tb.key", "^D"),
                ("class:tb.muted", " exit "),
            ],
            [
                ("class:tb.key", "/help"),
                ("class:tb.sep", " · "),
                ("class:tb.key", "^D"),
                ("class:tb.muted", " exit "),
            ],
            [("class:tb.key", "/help ")],
            [],
        ]

        left_len = _seg_len(left)
        right: list[tuple[str, str]] = []
        for cand in right_candidates:
            if left_len + _seg_len(cand) + 2 <= cols:
                right = cand
                break

        if right:
            pad = max(2, cols - left_len - _seg_len(right))
            return FormattedText([*left, ("class:bottom-toolbar", " " * pad), *right])

        # Ultra-narrow terminal fallback: keep single line
        if left_len >= cols:
            compact = [
                ("class:tb.dot", " ● "),
                ("class:tb.model", cfg.model[: max(8, cols - 20)]),
                ("class:tb.sep", " · "),
                ("class:tb.muted", f"{stats.turns}t · {format_tokens(total_tok)}"),
            ]
            return FormattedText(compact)

        return FormattedText([*left, ("class:bottom-toolbar", " ")])

    def rprompt() -> FormattedText:
        cfg = cfg_getter()
        tags: list[str] = []
        if cfg.backend_kind == "shell":
            tags.append("shell")
        if cfg.confirm_skills:
            tags.append("confirm")
        if cfg.debug:
            tags.append("debug")
        if cfg.thinking_display == "stream":
            tags.append("think")
        return FormattedText([("class:rprompt", f"[{' '.join(tags)}]" if tags else "")])

    return PromptSession(
        history=FileHistory(str(ROOT_DIR / ".harness_history")),
        completer=SlashCommandCompleter(),
        complete_while_typing=True,
        key_bindings=kb,
        multiline=True,
        style=style,
        bottom_toolbar=bottom_toolbar,
        rprompt=rprompt,
    )


def print_banner(
    cfg: AgentConfig,
    checkpointer_desc: str,
    thread_id: str,
    promoted_count: int = 0,
    subagent_names: list[str] | None = None,
) -> None:
    title = style_text("DeepAgent Inspector CLI", Ansi.BOLD, Ansi.CYAN)
    bar = style_text("─" * 54, Ansi.GRAY)
    print(f"\n{title}")
    print(bar)
    print(f"  {style_text('Model', Ansi.DIM):<20} {cfg.model} @ {cfg.base_url}")
    print(
        f"  {style_text('Reasoning', Ansi.DIM):<20} "
        f"effort={cfg.reasoning_effort}, budget={cfg.thinking_budget:,}, display={cfg.thinking_display}"
    )
    print(
        f"  {style_text('Sampling', Ansi.DIM):<20} "
        f"temp={cfg.temperature}, rep={cfg.repetition_penalty} (ctx={cfg.repetition_context_size}), "
        f"freq={cfg.frequency_penalty}, guard={cfg.max_repeat_lines or 'off'}"
    )
    if cfg.team_mode and subagent_names:
        mode_val = (
            f"{style_text('team', Ansi.MAGENTA, Ansi.BOLD)} "
            f"(coordinator + {', '.join(subagent_names)})"
        )
    else:
        mode_val = "single agent"
    print(f"  {style_text('Mode', Ansi.DIM):<20} {mode_val}")
    backend_val = (
        style_text(f"{cfg.backend_kind} (host execute enabled!)", Ansi.YELLOW, Ansi.BOLD)
        if cfg.backend_kind == "shell"
        else f"{cfg.backend_kind} (root={WORKSPACE_DIR.relative_to(ROOT_DIR)})"
    )
    print(f"  {style_text('Backend', Ansi.DIM):<20} {backend_val}")
    skills_val = (
        f"venv=workspace/.venv, promoted={promoted_count}, "
        f"confirm={'ON' if cfg.confirm_skills else 'off'}, env=sanitized"
    )
    print(f"  {style_text('Skills', Ansi.DIM):<20} {skills_val}")
    print(f"  {style_text('Checkpointer', Ansi.DIM):<20} {checkpointer_desc}")
    print(f"  {style_text('Session', Ansi.DIM):<20} {thread_id[:8]}  {style_text('(type /help for commands)', Ansi.DIM)}")
    print(f"{bar}\n")


def print_help() -> None:
    print(f"\n{style_text('Commands', Ansi.BOLD, Ansi.CYAN)}")
    for cmd, desc in COMMAND_SPECS:
        print(f"  {style_text(f'{cmd:<12}', Ansi.GREEN)} {desc}")
    print(
        style_text(
            "\n  Tips: double-tap Esc while running to stop a turn; prefix with // to send a literal '/'.\n",
            Ansi.DIM,
        )
    )


def _extract_reasoning(msg: Any) -> str:
    additional = getattr(msg, "additional_kwargs", None) or {}
    reasoning = additional.get("reasoning_content") or additional.get("reasoning")
    if reasoning:
        return str(reasoning)
    content = getattr(msg, "content", None)
    if isinstance(content, list):
        parts = [
            str(b.get("thinking") or b.get("text") or "")
            for b in content
            if isinstance(b, dict) and b.get("type") in ("thinking", "reasoning")
        ]
        return "".join(parts)
    return ""


_ROLE_COLORS: dict[str, str] = {
    "coordinator": Ansi.CYAN,
    "skill-builder": Ansi.CYAN,
    "researcher": Ansi.BLUE,
    "reviewer": Ansi.MAGENTA,
}

_ROLE_ICONS: dict[str, str] = {
    "coordinator": "◆",
    "skill-builder": "⚒",
    "researcher": "🔎",
    "reviewer": "🛡",
}


def _role_style(label: str) -> tuple[str, str]:
    return _ROLE_ICONS.get(label, "⚙"), _ROLE_COLORS.get(label, Ansi.GREEN)


def _format_tool_args(tc_name: str, tc_args: dict[str, Any], verbose: bool) -> str:
    if not verbose:
        if tc_name in ("read_file", "write_file", "edit_file", "delete") and (
            "file_path" in tc_args or "path" in tc_args
        ):
            path_val = tc_args.get("file_path") or tc_args.get("path")
            return json.dumps(str(path_val), ensure_ascii=False)
        if tc_name == "run_python_skill" and "script_name" in tc_args:
            script = tc_args.get("script_name", "")
            sargs = tc_args.get("script_args", "")
            has_stdin = " +stdin" if tc_args.get("stdin_data") else ""
            return f"{script} {sargs}".strip() + has_stdin
        if tc_name == "install_skill_packages" and "packages" in tc_args:
            return str(tc_args.get("packages", ""))
        if tc_name == "run_python_scratch" and "code" in tc_args:
            code_lines = str(tc_args.get("code", "")).splitlines()
            first = preview(code_lines[0] if code_lines else "", max_len=60)
            return f"{len(code_lines)} lines: {first}"
        if tc_name == "request_skill" and "goal" in tc_args:
            name = tc_args.get("suggested_name")
            prefix = f"{name}: " if name else ""
            return preview(prefix + str(tc_args.get("goal", "")), max_len=100)
    args_str = json.dumps(tc_args, ensure_ascii=False)
    return args_str if verbose else preview(args_str, max_len=150)


def _resolve_subagent_label(
    namespace: tuple[Any, ...],
    ns_labels: dict[tuple[Any, ...], str],
    pending_subagents: list[tuple[str, str]],
    tc_id_to_role: dict[str, str],
    meta_agent_name: str | None = None,
) -> str:
    if meta_agent_name and meta_agent_name not in ("LangGraph", "agent", "model", "tools"):
        ns_labels[namespace] = meta_agent_name
        return meta_agent_name
    if namespace in ns_labels:
        return ns_labels[namespace]

    joined = ":".join(str(seg) for seg in namespace)
    for tc_id, role in tc_id_to_role.items():
        if tc_id and tc_id in joined:
            ns_labels[namespace] = role
            return role
    for known in ("skill-builder", "researcher", "reviewer", "general-purpose"):
        if known in joined:
            ns_labels[namespace] = known
            return known
    if pending_subagents:
        _, role = pending_subagents.pop(0)
        ns_labels[namespace] = role
        return role
    fallback = str(namespace[-1]).split(":")[0] if namespace else "subagent"
    ns_labels[namespace] = fallback
    return fallback


def _agent_prefix(label: str, is_subagent: bool, show_coordinator: bool) -> str:
    icon, color = _role_style(label)
    if is_subagent:
        return (
            f"  {style_text('│', color)} "
            f"{style_text(f'{icon} [{label}]', color, Ansi.BOLD)} "
        )
    if show_coordinator:
        return f"  {style_text(f'{icon} [coordinator]', Ansi.CYAN, Ansi.BOLD)} "
    return "  "


async def run_turn_streaming(
    agent: Any,
    prompt: str,
    config: dict[str, Any],
    cfg: AgentConfig,
    stats: SessionStats,
) -> None:
    """Stream tokens, tool calls, and nested subagent workflow clearly with role badges."""
    start = time.perf_counter()
    init_label = "[◆ coordinator] Thinking" if cfg.team_mode else "Thinking"
    spinner = AsyncSpinner(init_label, color=Ansi.CYAN)
    spinner.start()

    step_count = 0
    total_in_tokens = 0
    total_out_tokens = 0
    answer_line_open = False
    thinking_line_open = False
    step_streamed_answer = False
    step_thinking_chars = 0
    step_thinking_announced = False
    step_thinking_start = start
    subagent_thinking_chars: dict[str, int] = {}
    subagent_started_at: dict[str, float] = {}
    subagent_tool_counts: dict[str, int] = {}
    ns_labels: dict[tuple[Any, ...], str] = {}
    pending_subagents: list[tuple[str, str]] = []
    tc_id_to_role: dict[str, str] = {}
    agent_sequence: list[str] = []
    turn_events: list[dict[str, Any]] = []
    rep_guard = RepetitionGuard(max_repeats=cfg.max_repeat_lines)

    def note_agent(label: str) -> None:
        if not agent_sequence or agent_sequence[-1] != label:
            agent_sequence.append(label)

    def close_open_lines() -> None:
        nonlocal answer_line_open, thinking_line_open
        if thinking_line_open:
            sys.stdout.write(f"{Ansi.RESET if _colors_enabled() else ''}\n")
            sys.stdout.flush()
            thinking_line_open = False
        if answer_line_open:
            sys.stdout.write("\n")
            sys.stdout.flush()
            answer_line_open = False

    def announce_thinking_summary(chars: int, label: str, is_sub: bool) -> None:
        nonlocal step_thinking_announced
        if cfg.thinking_display != "summary" or chars <= 0:
            return
        if not is_sub and step_thinking_announced:
            return
        dur = time.perf_counter() - step_thinking_start
        prefix = _agent_prefix(label, is_sub, cfg.team_mode)
        print(
            f"{prefix}{style_text(f'💭 thought {chars:,} chars ({dur:.1f}s)', Ansi.DIM, Ansi.MAGENTA)}"
        )
        if not is_sub:
            step_thinking_announced = True

    try:
        async for item in agent.astream(
            {"messages": [{"role": "user", "content": prompt}]},
            config=config,
            stream_mode=["messages", "updates"],
            subgraphs=True,
        ):
            if isinstance(item, tuple) and len(item) == 3:
                namespace, mode, payload = item
            elif isinstance(item, tuple) and len(item) == 2:
                namespace, mode, payload = (), item[0], item[1]
            else:
                namespace, mode, payload = (), "updates", item

            is_subagent = bool(namespace)
            msg_meta = (
                payload[1]
                if mode == "messages" and isinstance(payload, tuple) and len(payload) > 1 and isinstance(payload[1], dict)
                else {}
            )
            meta_agent_name = (
                msg_meta.get("lc_agent_name")
                or msg_meta.get("agent_name")
                or None
            )

            agent_label = (
                _resolve_subagent_label(
                    namespace,
                    ns_labels,
                    pending_subagents,
                    tc_id_to_role,
                    meta_agent_name=str(meta_agent_name) if meta_agent_name else None,
                )
                if is_subagent
                else "coordinator"
            )
            role_icon, role_color = _role_style(agent_label)
            indent = _agent_prefix(agent_label, is_subagent, cfg.team_mode)

            if mode == "messages":
                msg_chunk = payload[0] if isinstance(payload, tuple) else payload
                msg_type = getattr(msg_chunk, "type", "")
                if msg_type not in ("AIMessageChunk", "ai"):
                    continue

                reasoning_delta = _extract_reasoning(msg_chunk)
                text_delta_peek = format_content(getattr(msg_chunk, "content", ""))
                if reasoning_delta:
                    rep_guard.feed(f"{agent_label}:thinking", reasoning_delta)
                if text_delta_peek:
                    rep_guard.feed(f"{agent_label}:content", text_delta_peek)

                if is_subagent:
                    note_agent(agent_label)
                    if reasoning_delta:
                        subagent_thinking_chars[agent_label] = (
                            subagent_thinking_chars.get(agent_label, 0)
                            + len(reasoning_delta)
                        )
                        spinner.set_label(
                            f"[{role_icon} {agent_label}] Thinking ({subagent_thinking_chars[agent_label]:,} chars)",
                            color=role_color,
                        )
                    tc_chunks = getattr(msg_chunk, "tool_call_chunks", None) or []
                    for tc in tc_chunks:
                        tc_name = tc.get("name")
                        if tc_name:
                            spinner.set_label(
                                f"[{role_icon} {agent_label}] Preparing {tc_name}",
                                color=role_color,
                            )
                    continue

                if reasoning_delta:
                    if step_thinking_chars == 0:
                        step_thinking_start = time.perf_counter()
                    step_thinking_chars += len(reasoning_delta)
                    if cfg.thinking_display == "stream":
                        await spinner.stop()
                        if not thinking_line_open:
                            sys.stdout.write(style_text("\n💭 ", Ansi.DIM, Ansi.MAGENTA))
                            thinking_line_open = True
                        sys.stdout.write(
                            style_text(reasoning_delta, Ansi.DIM, Ansi.ITALIC)
                        )
                        sys.stdout.flush()
                    elif cfg.thinking_display == "summary":
                        coord_tag = f"[{role_icon} coordinator] " if cfg.team_mode else ""
                        spinner.set_label(
                            f"{coord_tag}Thinking ({step_thinking_chars:,} chars)",
                            color=Ansi.CYAN,
                        )

                tc_chunks = getattr(msg_chunk, "tool_call_chunks", None) or []
                for tc in tc_chunks:
                    tc_name = tc.get("name")
                    if tc_name:
                        coord_tag = f"[{role_icon} coordinator] " if cfg.team_mode else ""
                        spinner.set_label(f"{coord_tag}Preparing {tc_name}", color=Ansi.CYAN)

                text_delta = format_content(getattr(msg_chunk, "content", ""))
                if text_delta:
                    await spinner.stop()
                    if thinking_line_open:
                        close_open_lines()
                    announce_thinking_summary(step_thinking_chars, agent_label, False)
                    if not answer_line_open:
                        sys.stdout.write("\n")
                        answer_line_open = True
                    sys.stdout.write(text_delta)
                    sys.stdout.flush()
                    step_streamed_answer = True
                continue

            # mode == "updates"
            if not isinstance(payload, dict):
                continue

            for node_name, state_delta in payload.items():
                if not isinstance(state_delta, dict):
                    if cfg.debug:
                        await spinner.stop()
                        close_open_lines()
                        print(style_text(f"{indent}[{node_name}] {state_delta}", Ansi.GRAY))
                    continue

                messages = state_delta.get("messages") or []
                if not isinstance(messages, list):
                    messages = [messages]
                todos = state_delta.get("todos")

                # Skip silent middleware no-ops unless debug is enabled
                if not messages and not todos:
                    if cfg.debug:
                        await spinner.stop()
                        close_open_lines()
                        keys = ", ".join(state_delta.keys()) or "empty"
                        print(style_text(f"{indent}· {node_name} ({keys})", Ansi.GRAY))
                    continue

                step_count += 1
                elapsed = time.perf_counter() - start
                note_agent(agent_label)
                turn_events.append(
                    {
                        "step": step_count,
                        "agent": agent_label,
                        "node": node_name,
                        "elapsed_s": round(elapsed, 2),
                        "todos": todos,
                        "messages": [
                            {
                                "type": getattr(m, "type", type(m).__name__),
                                "name": getattr(m, "name", None),
                                "tool_call_id": getattr(m, "tool_call_id", None),
                                "content": format_content(getattr(m, "content", "")),
                                "reasoning": _extract_reasoning(m),
                                "tool_calls": getattr(m, "tool_calls", None) or [],
                                "usage": getattr(m, "usage_metadata", None),
                            }
                            for m in messages
                        ],
                    }
                )

                if todos and not is_subagent:
                    await spinner.stop()
                    close_open_lines()
                    print(style_text(f"\n  ☑ Todos ({len(todos)}):", Ansi.BLUE, Ansi.BOLD))
                    for todo in todos:
                        if isinstance(todo, dict):
                            st = todo.get("status", "?")
                            txt = todo.get("content", "")
                            print(style_text(f"    [{st}] {txt}", Ansi.BLUE))
                        else:
                            print(style_text(f"    {todo}", Ansi.BLUE))

                for msg in messages:
                    msg_type = getattr(msg, "type", type(msg).__name__)

                    usage = getattr(msg, "usage_metadata", None)
                    if isinstance(usage, dict):
                        total_in_tokens += usage.get("input_tokens", 0) or 0
                        total_out_tokens += usage.get("output_tokens", 0) or 0

                    reasoning_full = _extract_reasoning(msg)
                    tool_calls = getattr(msg, "tool_calls", None) or []
                    content_text = format_content(getattr(msg, "content", "")).strip()

                    if msg_type == "ai":
                        if not is_subagent and reasoning_full and not step_thinking_announced and cfg.thinking_display == "summary":
                            await spinner.stop()
                            close_open_lines()
                            announce_thinking_summary(len(reasoning_full), agent_label, False)

                        if tool_calls:
                            await spinner.stop()
                            close_open_lines()
                            for tc in tool_calls:
                                tc_name = tc.get("name", "?")
                                tc_args = tc.get("args", {}) or {}
                                tc_id = str(tc.get("id") or "")
                                if not is_subagent and tc_name == "task":
                                    sub_type = str(
                                        tc_args.get("subagent_type")
                                        or tc_args.get("name")
                                        or "subagent"
                                    )
                                    pending_subagents.append((tc_id, sub_type))
                                    if tc_id:
                                        tc_id_to_role[tc_id] = sub_type
                                    subagent_started_at[sub_type] = time.perf_counter()
                                    subagent_tool_counts[sub_type] = 0
                                    task_desc = preview(
                                        str(tc_args.get("description") or tc_args.get("prompt") or tc_args),
                                        max_len=140,
                                    )
                                    sub_icon, sub_col = _role_style(sub_type)
                                    print(
                                        f"\n  {style_text('┌─', sub_col, Ansi.BOLD)} "
                                        f"{style_text(f'{sub_icon} {sub_type}', sub_col, Ansi.BOLD)}  "
                                        f"{style_text(task_desc, Ansi.DIM)}"
                                    )
                                else:
                                    if is_subagent:
                                        subagent_tool_counts[agent_label] = (
                                            subagent_tool_counts.get(agent_label, 0) + 1
                                        )
                                    args_str = _format_tool_args(tc_name, tc_args, cfg.debug)
                                    print(
                                        f"{indent}{style_text('⚡', Ansi.YELLOW)} "
                                        f"{style_text(tc_name, Ansi.BOLD, Ansi.YELLOW)}"
                                        f"{style_text(f'({args_str})', Ansi.DIM)}"
                                    )
                            if is_subagent:
                                spinner.set_label(
                                    f"[{role_icon} {agent_label}] Running {', '.join(tc.get('name', '?') for tc in tool_calls)}",
                                    color=role_color,
                                )
                            else:
                                first_tc = tool_calls[0]
                                if first_tc.get("name") == "task":
                                    sub_name = str(
                                        (first_tc.get("args") or {}).get("subagent_type")
                                        or "subagent"
                                    )
                                    sub_icon, sub_col = _role_style(sub_name)
                                    spinner.set_label(
                                        f"[{sub_icon} {sub_name}] Working...",
                                        color=sub_col,
                                    )
                                else:
                                    coord_tag = f"[{role_icon} coordinator] " if cfg.team_mode else ""
                                    spinner.set_label(
                                        f"{coord_tag}Running {', '.join(tc.get('name', '?') for tc in tool_calls)}",
                                        color=Ansi.CYAN,
                                    )
                            spinner.start()
                        elif content_text:
                            if is_subagent:
                                await spinner.stop()
                                close_open_lines()
                                summary = content_text if cfg.debug else preview(content_text, max_len=160)
                                print(f"{indent}{style_text('✦', role_color)} {style_text(summary, Ansi.DIM)}")
                                subagent_thinking_chars[agent_label] = 0
                                spinner.set_label(
                                    "[◆ coordinator] Thinking" if cfg.team_mode else "Thinking",
                                    color=Ansi.CYAN,
                                )
                                spinner.start()
                            elif not step_streamed_answer:
                                await spinner.stop()
                                close_open_lines()
                                print(f"\n{content_text}")

                        if not is_subagent:
                            step_streamed_answer = False
                            step_thinking_chars = 0
                            step_thinking_announced = False
                        rep_guard.reset(f"{agent_label}:thinking")
                        rep_guard.reset(f"{agent_label}:content")

                    elif msg_type == "tool":
                        await spinner.stop()
                        close_open_lines()
                        tool_name = getattr(msg, "name", "tool")
                        tc_id = str(getattr(msg, "tool_call_id", "") or "")
                        is_err = content_text.startswith(("ERROR:", "EXIT_CODE="))
                        body = (
                            content_text
                            if cfg.debug
                            else preview(content_text, max_len=160)
                        )
                        if not is_subagent and tool_name == "task":
                            sub_name = tc_id_to_role.get(tc_id, "subagent")
                            sub_icon, sub_col = _role_style(sub_name)
                            sub_dur = (
                                time.perf_counter() - subagent_started_at[sub_name]
                                if sub_name in subagent_started_at
                                else 0.0
                            )
                            tcount = subagent_tool_counts.get(sub_name, 0)
                            tlabel = f" · {tcount} tool{'s' if tcount != 1 else ''}" if tcount else ""
                            status_icon = style_text("✗", Ansi.RED) if is_err else style_text("✓", Ansi.GREEN)
                            status_word = "failed" if is_err else "done"
                            print(
                                f"  {style_text('└─', sub_col, Ansi.BOLD)} {status_icon} "
                                f"{style_text(f'{sub_icon} {sub_name} {status_word}', sub_col, Ansi.BOLD)} "
                                f"{style_text(f'({sub_dur:.1f}s{tlabel})', Ansi.GRAY)} "
                                f"{style_text(f'→ {body}', Ansi.RED if is_err else Ansi.DIM)}"
                            )
                        else:
                            badge = (
                                style_text("✗", Ansi.RED)
                                if is_err
                                else style_text("✓", Ansi.GREEN)
                            )
                            color = Ansi.RED if is_err else Ansi.DIM
                            print(
                                f"{indent}{badge} {style_text(tool_name, Ansi.BOLD)} "
                                f"{style_text(f'→ {body}', color)}"
                            )
                        if is_subagent:
                            spinner.set_label(
                                f"[{role_icon} {agent_label}] Thinking",
                                color=role_color,
                            )
                        else:
                            spinner.set_label(
                                "[◆ coordinator] Thinking" if cfg.team_mode else "Thinking",
                                color=Ansi.CYAN,
                            )
                        spinner.start()

                if cfg.debug:
                    await spinner.stop()
                    close_open_lines()
                    print(
                        style_text(
                            f"{indent}· step {step_count}: {node_name} (+{elapsed:.1f}s)",
                            Ansi.GRAY,
                        )
                    )
    finally:
        await spinner.stop()
        close_open_lines()

    elapsed_total = time.perf_counter() - start
    stats.turns += 1
    stats.in_tokens += total_in_tokens
    stats.out_tokens += total_out_tokens
    stats.last_turn_events = turn_events

    tps = (
        f" | {total_out_tokens / elapsed_total:.1f} tok/s"
        if total_out_tokens and elapsed_total > 0
        else ""
    )
    tok_part = (
        f" | in={total_in_tokens:,} out={total_out_tokens:,}{tps}"
        if (total_in_tokens or total_out_tokens)
        else ""
    )
    agents_part = (
        f" | flow: {' → '.join(agent_sequence)}"
        if cfg.team_mode and len(agent_sequence) > 1
        else ""
    )
    footer = f"── {step_count} steps | {elapsed_total:.1f}s{agents_part}{tok_part} ──"
    print(f"\n{style_text(footer, Ansi.GRAY)}\n")


async def run_turn_invoke(
    agent: Any,
    prompt: str,
    config: dict[str, Any],
    stats: SessionStats,
) -> None:
    start = time.perf_counter()
    spinner = AsyncSpinner("Running agent")
    spinner.start()
    try:
        result = await agent.ainvoke(
            {"messages": [{"role": "user", "content": prompt}]},
            config=config,
        )
    finally:
        await spinner.stop()

    elapsed = time.perf_counter() - start
    last_msg = result["messages"][-1]
    print(f"\n{format_content(getattr(last_msg, 'content', last_msg))}")
    stats.turns += 1
    print(f"\n{style_text(f'── done in {elapsed:.1f}s ──', Ansi.GRAY)}\n")


def print_workflow(stats: SessionStats) -> None:
    """Render a compact visual timeline showing which agent/role did what in the last turn."""
    if not stats.last_turn_events:
        print(style_text("\n(No workflow recorded yet in this session.)\n", Ansi.DIM))
        return

    print(f"\n{style_text('Last Turn Workflow Timeline', Ansi.BOLD, Ansi.CYAN)}")
    for ev in stats.last_turn_events:
        agent_name = ev.get("agent", "coordinator")
        icon, color = _role_style(agent_name)
        t_str = style_text(f"+{ev['elapsed_s']:>5.1f}s", Ansi.GRAY)
        tag = style_text(f"{icon} {agent_name:<13}", color, Ansi.BOLD)

        actions: list[str] = []
        if ev.get("todos"):
            actions.append(style_text(f"updated todos ({len(ev['todos'])})", Ansi.BLUE))

        for m in ev.get("messages", []):
            mtype = m.get("type")
            tcs = m.get("tool_calls") or []
            if mtype == "ai" and tcs:
                for tc in tcs:
                    tname = tc.get("name", "?")
                    targs = tc.get("args") or {}
                    if tname == "task":
                        target = targs.get("subagent_type") or targs.get("name") or "subagent"
                        desc = preview(str(targs.get("description") or targs.get("prompt") or ""), max_len=70)
                        actions.append(f"delegate → {target}: {desc}")
                    else:
                        actions.append(f"⚡ {tname}({_format_tool_args(tname, targs, False)})")
            elif mtype == "tool":
                tname = m.get("name") or "tool"
                txt = (m.get("content") or "").strip()
                ok = not txt.startswith(("ERROR:", "EXIT_CODE="))
                mark = style_text("✓", Ansi.GREEN) if ok else style_text("✗", Ansi.RED)
                actions.append(f"{mark} {tname} → {preview(txt, max_len=70)}")
            elif mtype == "ai" and (m.get("content") or "").strip():
                actions.append(f"✦ {preview(m['content'], max_len=80)}")

        if not actions:
            actions.append(style_text(ev.get("node", "step"), Ansi.DIM))

        for act in actions:
            print(f"  {t_str}  {tag}  {act}")
    print()


def print_inspect(stats: SessionStats) -> None:
    if not stats.last_turn_events:
        print(style_text("\n(No turn recorded yet in this session.)\n", Ansi.DIM))
        return

    print(f"\n{style_text('Last Turn Full Trace', Ansi.BOLD, Ansi.CYAN)}")
    for ev in stats.last_turn_events:
        agent_tag = f"{ev['agent']} / " if ev.get("agent") and ev["agent"] != "coordinator" else ""
        header = f"[{ev['step']}] {agent_tag}{ev['node']} (+{ev['elapsed_s']}s)"
        print(style_text(f"\n── {header} ──", Ansi.YELLOW))
        if ev.get("todos"):
            print(f"  todos: {json.dumps(ev['todos'], indent=2, ensure_ascii=False)}")
        for m in ev["messages"]:
            label = f"{m['type']}" + (f" ({m['name']})" if m.get("name") else "")
            print(style_text(f"  <{label}>", Ansi.BOLD))
            if m.get("usage"):
                print(style_text(f"    usage: {m['usage']}", Ansi.DIM))
            if m.get("reasoning"):
                print(style_text(f"    reasoning:\n{m['reasoning']}", Ansi.MAGENTA))
            if m.get("tool_calls"):
                print(
                    style_text(
                        f"    tool_calls: {json.dumps(m['tool_calls'], indent=2, ensure_ascii=False)}",
                        Ansi.CYAN,
                    )
                )
            if m.get("content"):
                print(f"    content:\n{m['content']}")
    print()


def print_agents(roles: list[dict[str, Any]], team_mode: bool) -> None:
    mode_label = "Multi-Agent Team" if team_mode else "Single-Agent Mode"
    print(f"\n{style_text(f'{mode_label} ({len(roles)} active)', Ansi.BOLD, Ansi.CYAN)}")
    for role in roles:
        name = role["name"]
        color = _ROLE_COLORS.get(name, Ansi.CYAN if name.startswith("coordinator") else Ansi.GREEN)
        meta = f"(model={role['model']}, effort={role['effort']})"
        print(
            f"  {style_text(f'● {name}', color, Ansi.BOLD)} "
            f"{style_text(meta, Ansi.DIM)}"
        )
        if role.get("description"):
            print(f"    {role['description']}")
        tools_list = ", ".join(role.get("tools", [])) or "(built-in filesystem/task only)"
        print(style_text(f"    tools: {tools_list}", Ansi.GRAY))
    print()


def print_graph(agent: Any) -> None:
    try:
        graph = agent.get_graph()
    except Exception as exc:
        print(style_text(f"\nCould not inspect graph: {exc}\n", Ansi.RED))
        return

    nodes = list(getattr(graph, "nodes", {}).keys())
    edges = getattr(graph, "edges", [])
    print(f"\n{style_text(f'Compiled Graph ({len(nodes)} nodes, {len(edges)} edges)', Ansi.BOLD, Ansi.CYAN)}")
    print(style_text("  Nodes:", Ansi.BOLD))
    for n in nodes:
        print(f"    • {n}")
    if edges:
        print(style_text("  Edges:", Ansi.BOLD))
        for e in edges:
            src = getattr(e, "source", "?")
            dst = getattr(e, "target", "?")
            cond = " (conditional)" if getattr(e, "conditional", False) else ""
            print(f"    {src} -> {dst}{style_text(cond, Ansi.DIM)}")
    print()


def print_agents(roles: list[dict[str, Any]], team_mode: bool) -> None:
    mode_label = "Multi-Agent Team" if team_mode else "Single-Agent Mode"
    print(f"\n{style_text(f'{mode_label} ({len(roles)} active)', Ansi.BOLD, Ansi.CYAN)}")
    for role in roles:
        name = role["name"]
        color = _ROLE_COLORS.get(name, Ansi.CYAN if name.startswith("coordinator") else Ansi.GREEN)
        meta = f"(model={role['model']}, effort={role['effort']})"
        print(
            f"  {style_text(f'● {name}', color, Ansi.BOLD)} "
            f"{style_text(meta, Ansi.DIM)}"
        )
        if role.get("description"):
            print(f"    {role['description']}")
        tools_list = ", ".join(role.get("tools", [])) or "(built-in filesystem/task only)"
        print(style_text(f"    tools: {tools_list}", Ansi.GRAY))
    print()
