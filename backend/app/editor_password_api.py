"""本人のEditor専用パスワード設定。入力値を検証エラーに含めない。"""
import json
import os
import time
from datetime import datetime, timezone
from threading import BoundedSemaphore

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import editor_password_store as store, models
from app.db.database import get_db
from app.editor_access import verify_editor_firebase_token

router = APIRouter(prefix="/api/me/editor-password")
_hash_slots = BoundedSemaphore(2)


def failure(status, code):
    return HTTPException(status, detail={"code": code}, headers={"Cache-Control": "no-store"})


async def read_update(request: Request):
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise failure(415, "EDITOR_PASSWORD_INVALID")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 4096:
            raise failure(413, "EDITOR_PASSWORD_INVALID")
        data.extend(chunk)
    try:
        body = json.loads(data)
    except (ValueError, RecursionError):
        raise failure(422, "EDITOR_PASSWORD_INVALID") from None
    if (type(body) is not dict or set(body) != {"password", "version", "operation"}
            or type(body["password"]) is not str or type(body["version"]) is not int
            or body["version"] < 0 or body["operation"] not in ("initialize", "reset", "refill")):
        raise failure(422, "EDITOR_PASSWORD_INVALID")
    return body


def member_id(db, claims):
    member = db.query(models.User.id).filter_by(firebase_uid=claims["uid"]).scalar()
    if member is None:
        raise failure(403, "EDITOR_PASSWORD_USER_REQUIRED")
    return member


@router.get("")
def password_status(response: Response, claims=Depends(verify_editor_firebase_token),
                    db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return store.status(db, member_id(db, claims))
    except SQLAlchemyError:
        raise failure(503, "EDITOR_PASSWORD_UNAVAILABLE") from None


@router.put("")
def set_password(response: Response, claims=Depends(verify_editor_firebase_token),
                 body=Depends(read_update), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    if body["operation"] == "reset":
        authenticated_at = claims.get("auth_time")
        if type(authenticated_at) is not int or not 0 <= time.time() - authenticated_at <= 300:
            raise failure(403, "EDITOR_PASSWORD_REAUTH_REQUIRED")
    if not _hash_slots.acquire(blocking=False):
        raise failure(429, "EDITOR_PASSWORD_BUSY")
    try:
        user_id = member_id(db, claims)
        key = store.load_key(os.environ.get("EDITOR_PASSWORD_KEY_FILE", ""))
        result = store.configure(db, user_id, body["password"], body["version"], body["operation"], key)
        if body["operation"] == "reset":
            pending_bases = select(models.WorkBasis.id).join(
                models.EditorPasswordSlot,
                (models.EditorPasswordSlot.workspace_id == models.WorkBasis.workspace_id)
                & (models.EditorPasswordSlot.generation == models.WorkBasis.source_generation),
            ).where(models.EditorPasswordSlot.user_id == user_id,
                    models.EditorPasswordSlot.state == "PENDING_RESET")
            db.query(models.WorkEditingSession).filter(
                models.WorkEditingSession.member_id == user_id,
                models.WorkEditingSession.basis_id.in_(pending_bases),
                models.WorkEditingSession.revoked_at.is_(None),
            ).update({"revoked_at": datetime.now(timezone.utc).replace(tzinfo=None)},
                     synchronize_session=False)
        db.commit()
        return result
    except store.EditorPasswordError as error:
        db.rollback()
        status = {"EDITOR_PASSWORD_INVALID": 422, "EDITOR_PASSWORD_UNAVAILABLE": 503,
                  "EDITOR_PASSWORD_DENIED": 403}.get(error.code, 409)
        raise failure(status, error.code) from None
    except (OSError, ValueError, SQLAlchemyError):
        db.rollback()
        raise failure(503, "EDITOR_PASSWORD_UNAVAILABLE") from None
    finally:
        _hash_slots.release()
