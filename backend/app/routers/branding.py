"""Personnalisation de marque (logo d'entreprise optionnel sur le tableau de bord)."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from .. import audit
from ..db import get_db
from ..models import AdminUser, AppBranding
from .auth import current_user

router = APIRouter(prefix="/api/branding", tags=["branding"])

_DATA_IMAGE_RE = re.compile(r"^data:image/(png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=]+$")
_HTTP_URL_RE = re.compile(r"^https?://[^\s\x00-\x1f\x7f]+$")
MAX_DATA_URL_LEN = 400_000
MAX_HTTP_URL_LEN = 500


def _now() -> datetime:
    return datetime.now(timezone.utc)


class BrandingBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    logo_url: str | None = None
    logo_height: int = Field(default=48, ge=20, le=200)

    @field_validator("logo_url")
    @classmethod
    def _v_logo(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            return None
        if s.startswith("data:"):
            if len(s) > MAX_DATA_URL_LEN:
                raise ValueError("image trop volumineuse (max ~300 Ko)")
            if not _DATA_IMAGE_RE.fullmatch(s):
                raise ValueError("format d'image non supporté (PNG, JPEG, WebP ou GIF uniquement)")
            return s
        if len(s) > MAX_HTTP_URL_LEN or not _HTTP_URL_RE.fullmatch(s):
            raise ValueError("URL de logo invalide (http(s):// ou image importée)")
        return s


@router.get("")
def get_branding(db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Retourne le logo d'entreprise configuré, ou `null` s'il n'y en a pas."""
    _ = user
    row = db.get(AppBranding, 1)
    return {
        "logo_url": row.logo_url if row and row.logo_url else None,
        "logo_height": row.logo_height if row and row.logo_height else 48,
    }


@router.put("")
def set_branding(body: BrandingBody, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Définit ou retire le logo d'entreprise (réservé aux administrateurs)."""
    row = db.get(AppBranding, 1)
    now = _now()
    if row is None:
        row = AppBranding(id=1, logo_url=body.logo_url, logo_height=body.logo_height, updated_by=user.username, updated_at=now)
        db.add(row)
    else:
        row.logo_url = body.logo_url
        row.logo_height = body.logo_height
        row.updated_by = user.username
        row.updated_at = now
    db.commit()
    audit.record(
        db,
        username=user.username,
        connection_id=None,
        action="branding.update",
        target="logo",
        status="started",
        detail=f"{body.logo_height}px" if body.logo_url else "retiré",
    )
    return {"logo_url": row.logo_url, "logo_height": row.logo_height}


@router.delete("")
def clear_branding(db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Retire le logo d'entreprise (réservé aux administrateurs)."""
    row = db.get(AppBranding, 1)
    if row is not None:
        row.logo_url = None
        row.logo_height = 48
        row.updated_by = user.username
        row.updated_at = _now()
        db.commit()
    audit.record(db, username=user.username, connection_id=None, action="branding.delete", target="logo", status="started")
    return {"logo_url": None, "logo_height": 48}
