"""Public language metadata and administrator-only updates."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.api.deps import get_current_admin
from app.db.session import get_session
from app.services.languages import Message, current_language, fingerprint, json_bytes, save_language


router = APIRouter(tags=["Languages"])


class LanguageUpdate(BaseModel):
    code: str = Field(min_length=2, max_length=40)


@router.get("/language")
def published_language(request: Request, session: Session = Depends(get_session)):
    body = json_bytes(current_language(session).payload())
    etag = f'"{fingerprint(body)}"'
    headers = {"Cache-Control": "no-store", "ETag": etag}
    validators = request.headers.get("if-none-match", "").split(",")
    if any(tag.strip().removeprefix("W/") in ("*", etag) for tag in validators):
        return Response(status_code=304, headers=headers)
    return Response(body, headers=headers, media_type="application/json")


@router.get("/language/catalog/{digest}")
def published_catalog(digest: str, session: Session = Depends(get_session)):
    _, body, active_digest = current_language(session).pack.catalog
    if digest != active_digest:
        raise HTTPException(status_code=404, detail=Message("language.catalog_changed"))
    return Response(body, media_type="application/json", headers={
        "Cache-Control": "public, max-age=31536000, immutable",
    })


@router.put("/admin/language", dependencies=[Depends(get_current_admin)])
def update_language(update: LanguageUpdate, session: Session = Depends(get_session)):
    try:
        return save_language(session, update.code).payload()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=Message("language.unavailable")) from exc
