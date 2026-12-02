from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import httpx

from app import config
from app.database import get_db, utc_now

# Track active async download tasks by image_id
_download_tasks: dict[str, asyncio.Task] = {}


def _row_to_image(row) -> dict:
    d = dict(row)
    d["is_builtin"] = bool(d["is_builtin"])
    return d


def list_images() -> list[dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM images ORDER BY is_builtin DESC, created_at DESC").fetchall()
    return [_row_to_image(r) for r in rows]


def get_image(image_id: str) -> dict | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM images WHERE id = ?", (image_id,)).fetchone()
    return _row_to_image(row) if row else None


def register_local_image(
    name: str,
    local_path: str,
    description: str = "",
    os_type: str = "linux",
    default_user: str = "ubuntu",
    fmt: str = "qcow2",
) -> dict:
    path = Path(local_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Image file not found: {path}")

    image_id = f"ami-{uuid.uuid4().hex[:8]}"
    now = utc_now()
    size_bytes = path.stat().st_size

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO images (
                id, name, description, os_type, default_user, source_url, local_path,
                format, size_bytes, status, download_progress, is_builtin, created_at
            ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, 'available', 100, 0, ?)
            """,
            (image_id, name, description, os_type, default_user, str(path), fmt, size_bytes, now),
        )
    return get_image(image_id)  # type: ignore[return-value]


def register_url_image(
    name: str,
    source_url: str,
    description: str = "",
    os_type: str = "linux",
    default_user: str = "ubuntu",
    fmt: str = "qcow2",
) -> dict:
    image_id = f"ami-{uuid.uuid4().hex[:8]}"
    now = utc_now()

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO images (
                id, name, description, os_type, default_user, source_url, local_path,
                format, size_bytes, status, download_progress, is_builtin, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, 0, 'not_downloaded', 0, 0, ?)
            """,
            (image_id, name, description, os_type, default_user, source_url.strip(), fmt, now),
        )
    return get_image(image_id)  # type: ignore[return-value]


def start_image_download(image_id: str) -> dict:
    img = get_image(image_id)
    if not img:
        raise KeyError(f"Image {image_id} not found")
    if not img.get("source_url"):
        raise ValueError("Image has no source URL to download")
    if image_id in _download_tasks and not _download_tasks[image_id].done():
        return img

    with get_db() as conn:
        conn.execute(
            """
            UPDATE images
            SET status = 'downloading', download_progress = 0, error_message = NULL
            WHERE id = ?
            """,
            (image_id,),
        )

    task = asyncio.create_task(_download_worker(image_id, img["source_url"], img["format"]))
    _download_tasks[image_id] = task
    return get_image(image_id)  # type: ignore[return-value]


async def _download_worker(image_id: str, url: str, fmt: str) -> None:
    config.ensure_directories()
    ext = "iso" if fmt == "iso" else "qcow2"
    final_path = config.IMAGES_DIR / f"{image_id}.{ext}"
    tmp_path = config.IMAGES_DIR / f"{image_id}.{ext}.part"

    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=httpx.Timeout(30.0, read=300.0)) as client:
            async with client.stream("GET", url) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length") or 0)
                downloaded = 0
                last_pct = -1

                with open(tmp_path, "wb") as fh:
                    async for chunk in resp.aiter_bytes(chunk_size=1024 * 256):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        downloaded += len(chunk)
                        if total > 0:
                            pct = min(99, int(downloaded * 100 / total))
                            if pct != last_pct:
                                last_pct = pct
                                _update_progress(image_id, pct, downloaded)

        tmp_path.replace(final_path)
        final_size = final_path.stat().st_size
        with get_db() as conn:
            conn.execute(
                """
                UPDATE images
                SET status = 'available', download_progress = 100,
                    local_path = ?, size_bytes = ?, error_message = NULL
                WHERE id = ?
                """,
                (str(final_path), final_size, image_id),
            )
    except Exception as exc:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        with get_db() as conn:
            conn.execute(
                """
                UPDATE images
                SET status = 'error', error_message = ?
                WHERE id = ?
                """,
                (str(exc), image_id),
            )
    finally:
        _download_tasks.pop(image_id, None)


def _update_progress(image_id: str, pct: int, size_bytes: int) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE images SET download_progress = ?, size_bytes = ? WHERE id = ?",
            (pct, size_bytes, image_id),
        )


def delete_image(image_id: str) -> None:
    img = get_image(image_id)
    if not img:
        raise KeyError(f"Image {image_id} not found")

    with get_db() as conn:
        active = conn.execute(
            "SELECT COUNT(*) AS cnt FROM instances WHERE image_id = ? AND state != 'terminated'",
            (image_id,),
        ).fetchone()["cnt"]
        if active > 0:
            raise ValueError(
                f"Cannot delete image while {active} active instance(s) depend on it"
            )

    # Cancel active download if any
    task = _download_tasks.pop(image_id, None)
    if task and not task.done():
        task.cancel()

    # Delete downloaded file if it lives inside our managed IMAGES_DIR
    if img.get("local_path"):
        lp = Path(img["local_path"])
        try:
            if lp.exists() and lp.resolve().is_relative_to(config.IMAGES_DIR.resolve()):
                lp.unlink()
        except OSError:
            pass

    if img["is_builtin"]:
        # Reset built-in image back to not_downloaded rather than removing from catalog
        with get_db() as conn:
            conn.execute(
                """
                UPDATE images
                SET status = 'not_downloaded', download_progress = 0,
                    local_path = NULL, size_bytes = 0, error_message = NULL
                WHERE id = ?
                """,
                (image_id,),
            )
    else:
        with get_db() as conn:
            conn.execute("DELETE FROM images WHERE id = ?", (image_id,))


def reconcile_images() -> None:
    """On startup, reset any interrupted downloads and verify downloaded files exist."""
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM images").fetchall()
        for row in rows:
            status = row["status"]
            local_path = row["local_path"]
            if status == "downloading":
                conn.execute(
                    "UPDATE images SET status = 'not_downloaded', download_progress = 0 WHERE id = ?",
                    (row["id"],),
                )
            elif status == "available" and local_path and not Path(local_path).is_file():
                conn.execute(
                    """
                    UPDATE images
                    SET status = 'not_downloaded', download_progress = 0,
                        local_path = NULL, size_bytes = 0
                    WHERE id = ?
                    """,
                    (row["id"],),
                )
