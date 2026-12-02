from __future__ import annotations

import sqlite3
import uuid

from fastapi import APIRouter, HTTPException

from app.database import get_db, utc_now
from app.models import SecurityGroupCreate, SecurityGroupOut, SecurityGroupUpdate

router = APIRouter(prefix="/api/security-groups", tags=["security-groups"])


def _fetch_security_group(conn: sqlite3.Connection, sg_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM security_groups WHERE id = ?", (sg_id,)).fetchone()
    if not row:
        return None
    rules = conn.execute(
        """
        SELECT id, protocol, guest_port, host_port, description
        FROM security_group_rules
        WHERE security_group_id = ?
        ORDER BY id ASC
        """,
        (sg_id,),
    ).fetchall()
    d = dict(row)
    d["rules"] = [dict(r) for r in rules]
    return d


@router.get("", response_model=list[SecurityGroupOut])
def list_security_groups():
    with get_db() as conn:
        rows = conn.execute("SELECT id FROM security_groups ORDER BY created_at ASC").fetchall()
        return [_fetch_security_group(conn, r["id"]) for r in rows]


@router.get("/{sg_id}", response_model=SecurityGroupOut)
def get_security_group(sg_id: str):
    with get_db() as conn:
        sg = _fetch_security_group(conn, sg_id)
    if not sg:
        raise HTTPException(status_code=404, detail="Security group not found")
    return sg


@router.post("", response_model=SecurityGroupOut, status_code=201)
def create_security_group(payload: SecurityGroupCreate):
    sg_id = f"sg-{uuid.uuid4().hex[:8]}"
    now = utc_now()
    try:
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO security_groups (id, name, description, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (sg_id, payload.name.strip(), payload.description, now),
            )
            for rule in payload.rules:
                conn.execute(
                    """
                    INSERT INTO security_group_rules
                        (security_group_id, protocol, guest_port, host_port, description)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (sg_id, rule.protocol, rule.guest_port, rule.host_port, rule.description),
                )
            return _fetch_security_group(conn, sg_id)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409, detail=f"Security group '{payload.name}' already exists"
        ) from exc


@router.patch("/{sg_id}", response_model=SecurityGroupOut)
def update_security_group(sg_id: str, payload: SecurityGroupUpdate):
    try:
        with get_db() as conn:
            existing = _fetch_security_group(conn, sg_id)
            if not existing:
                raise HTTPException(status_code=404, detail="Security group not found")

            new_name = payload.name.strip() if payload.name is not None else existing["name"]
            new_desc = (
                payload.description if payload.description is not None else existing["description"]
            )
            conn.execute(
                "UPDATE security_groups SET name = ?, description = ? WHERE id = ?",
                (new_name, new_desc, sg_id),
            )
            if payload.rules is not None:
                conn.execute(
                    "DELETE FROM security_group_rules WHERE security_group_id = ?", (sg_id,)
                )
                for rule in payload.rules:
                    conn.execute(
                        """
                        INSERT INTO security_group_rules
                            (security_group_id, protocol, guest_port, host_port, description)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (sg_id, rule.protocol, rule.guest_port, rule.host_port, rule.description),
                    )
            return _fetch_security_group(conn, sg_id)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409, detail=f"Security group name '{payload.name}' already exists"
        ) from exc


@router.delete("/{sg_id}")
def delete_security_group(sg_id: str):
    if sg_id == "sg-default":
        raise HTTPException(status_code=400, detail="Cannot delete the built-in default security group")
    with get_db() as conn:
        cur = conn.execute("DELETE FROM security_groups WHERE id = ?", (sg_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Security group not found")
    return {"deleted": True, "id": sg_id}
