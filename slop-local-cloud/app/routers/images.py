from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.models import ImageOut, ImageRegisterLocal, ImageRegisterURL
from app.services import image_manager

router = APIRouter(prefix="/api/images", tags=["images"])


@router.get("", response_model=list[ImageOut])
def list_images():
    return image_manager.list_images()


@router.get("/{image_id}", response_model=ImageOut)
def get_image(image_id: str):
    img = image_manager.get_image(image_id)
    if not img:
        raise HTTPException(status_code=404, detail="Image not found")
    return img


@router.post("/local", response_model=ImageOut, status_code=201)
def register_local_image(payload: ImageRegisterLocal):
    try:
        return image_manager.register_local_image(
            name=payload.name,
            local_path=payload.local_path,
            description=payload.description,
            os_type=payload.os_type,
            default_user=payload.default_user,
            fmt=payload.format,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/url", response_model=ImageOut, status_code=201)
def register_url_image(payload: ImageRegisterURL):
    return image_manager.register_url_image(
        name=payload.name,
        source_url=payload.source_url,
        description=payload.description,
        os_type=payload.os_type,
        default_user=payload.default_user,
        fmt=payload.format,
    )


@router.post("/{image_id}/download", response_model=ImageOut)
async def download_image(image_id: str):
    try:
        return image_manager.start_image_download(image_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{image_id}")
async def delete_image(image_id: str):
    try:
        image_manager.delete_image(image_id)
        return {"deleted": True, "id": image_id}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
