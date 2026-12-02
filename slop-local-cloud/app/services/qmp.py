from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any


class QMPError(RuntimeError):
    """Raised when a QMP command fails."""


async def send_qmp_command(
    socket_path: str | Path,
    command: str,
    arguments: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Connect to a QEMU QMP Unix socket, perform handshake, and execute a command."""
    sock_str = str(socket_path)
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(sock_str),
            timeout=timeout,
        )
    except Exception as exc:
        raise QMPError(f"Unable to connect to QMP socket {sock_str}: {exc}") from exc

    try:
        # 1. Read QMP greeting
        greeting_line = await asyncio.wait_for(reader.readline(), timeout=timeout)
        if not greeting_line:
            raise QMPError("Empty QMP greeting")

        # 2. Negotiate capabilities
        writer.write(b'{"execute": "qmp_capabilities"}\n')
        await writer.drain()
        cap_resp = await _read_response(reader, timeout)
        if "error" in cap_resp:
            raise QMPError(f"qmp_capabilities failed: {cap_resp['error']}")

        # 3. Execute requested command
        payload: dict[str, Any] = {"execute": command}
        if arguments:
            payload["arguments"] = arguments
        writer.write((json.dumps(payload) + "\n").encode("utf-8"))
        await writer.drain()

        resp = await _read_response(reader, timeout)
        if "error" in resp:
            raise QMPError(f"QMP command '{command}' failed: {resp['error']}")
        return resp
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def _read_response(reader: asyncio.StreamReader, timeout: float) -> dict[str, Any]:
    """Read JSON lines until we receive a command response (skipping async QMP events)."""
    while True:
        line = await asyncio.wait_for(reader.readline(), timeout=timeout)
        if not line:
            raise QMPError("QMP connection closed unexpectedly")
        msg = json.loads(line.decode("utf-8"))
        if "event" in msg:
            continue
        return msg
