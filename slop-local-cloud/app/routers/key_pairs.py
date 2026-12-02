from __future__ import annotations

import sqlite3

from fastapi import APIRouter, HTTPException

from app.models import KeyPairCreate, KeyPairCreatedOut, KeyPairImport, KeyPairOut
from app.services import key_manager

router = APIRouter(prefix="/api/key-pairs", tags=["key-pairs"])


@router.get("", response_model=list[KeyPairOut])
def list_key_pairs():
    return key_manager.list_key_pairs()


@router.post("", response_model=KeyPairCreatedOut, status_code=201)
def create_key_pair(payload: KeyPairCreate):
    try:
        return key_manager.generate_key_pair(payload.name.strip())
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409, detail=f"Key pair '{payload.name}' already exists"
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/import", response_model=KeyPairOut, status_code=201)
def import_key_pair(payload: KeyPairImport):
    try:
        return key_manager.import_key_pair(payload.name.strip(), payload.public_key)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409, detail=f"Key pair '{payload.name}' already exists"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{key_id}")
def delete_key_pair(key_id: str):
    deleted = key_manager.delete_key_pair(key_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Key pair not found")
    return {"deleted": True, "id": key_id}
