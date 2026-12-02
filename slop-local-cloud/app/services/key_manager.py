from __future__ import annotations

import base64
import hashlib
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from app.database import get_db, utc_now


def _compute_fingerprint(public_key: str) -> str:
    """Compute an OpenSSH-style SHA256 fingerprint from a public key string."""
    parts = public_key.strip().split()
    if len(parts) < 2:
        raise ValueError("Invalid SSH public key format (expected '<type> <base64> [comment]')")
    try:
        raw = base64.b64decode(parts[1])
    except Exception as exc:
        raise ValueError("Invalid base64 data in SSH public key") from exc
    digest = hashlib.sha256(raw).digest()
    b64 = base64.b64encode(digest).decode("ascii").rstrip("=")
    return f"SHA256:{b64}"


def generate_key_pair(name: str) -> dict:
    """Generate a new Ed25519 SSH key pair, store the public key in SQLite, and return the private key once."""
    ssh_keygen = shutil.which("ssh-keygen")
    if not ssh_keygen:
        raise RuntimeError("ssh-keygen binary not found on host")

    key_id = f"key-{uuid.uuid4().hex[:8]}"
    now = utc_now()

    with tempfile.TemporaryDirectory() as tmpdir:
        priv_path = Path(tmpdir) / "id_ed25519"
        pub_path = Path(tmpdir) / "id_ed25519.pub"
        proc = subprocess.run(
            [
                ssh_keygen,
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                f"{name}@local-cloud",
                "-f",
                str(priv_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ssh-keygen failed: {proc.stderr.strip()}")

        private_key = priv_path.read_text(encoding="utf-8")
        public_key = pub_path.read_text(encoding="utf-8").strip()

    fingerprint = _compute_fingerprint(public_key)

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO key_pairs (id, name, public_key, fingerprint, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (key_id, name, public_key, fingerprint, now),
        )

    return {
        "id": key_id,
        "name": name,
        "public_key": public_key,
        "fingerprint": fingerprint,
        "created_at": now,
        "private_key": private_key,
    }


def import_key_pair(name: str, public_key: str) -> dict:
    clean_pub = public_key.strip()
    fingerprint = _compute_fingerprint(clean_pub)
    key_id = f"key-{uuid.uuid4().hex[:8]}"
    now = utc_now()

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO key_pairs (id, name, public_key, fingerprint, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (key_id, name, clean_pub, fingerprint, now),
        )

    return {
        "id": key_id,
        "name": name,
        "public_key": clean_pub,
        "fingerprint": fingerprint,
        "created_at": now,
    }


def list_key_pairs() -> list[dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM key_pairs ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]


def delete_key_pair(key_id: str) -> bool:
    with get_db() as conn:
        cur = conn.execute("DELETE FROM key_pairs WHERE id = ?", (key_id,))
        return cur.rowcount > 0
