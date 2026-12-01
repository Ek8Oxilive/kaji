"""Tableaux de bord personnalisés et modulaires par utilisateur : création, disposition et widgets."""
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import StrictBool
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .. import audit
from ..dashboardspec import MAX_DASHBOARDS_PER_USER, DashboardBody, validate_widgets
from ..db import get_db
from ..models import AdminUser, CustomDashboard
from .auth import current_user

router = APIRouter(prefix="/api/dashboards", tags=["dashboards"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _out(d: CustomDashboard) -> dict:
    try:
        widgets = json.loads(d.widgets_json) if d.widgets_json else []
    except json.JSONDecodeError:
        widgets = []
    return {
        "id": d.id,
        "name": d.name,
        "is_default": bool(d.is_default),
        "widgets": widgets if isinstance(widgets, list) else [],
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "updated_at": d.updated_at.isoformat() if d.updated_at else None,
    }


def _get_owned(db: Session, user: AdminUser, dash_id: int) -> CustomDashboard:
    d = db.get(CustomDashboard, dash_id)
    if not d or d.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tableau de bord introuvable")
    return d


def _log(db: Session, user: AdminUser, action: str, target: str, st: str, detail: str | None = None) -> None:
    audit.record(db, username=user.username, connection_id=None, action=action, target=target[:200], status=st, detail=detail)


@router.get("")
def list_dashboards(db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Liste les tableaux de bord personnalisés de l'utilisateur courant."""
    rows = db.scalars(select(CustomDashboard).where(CustomDashboard.user_id == user.id).order_by(CustomDashboard.id)).all()
    return [_out(d) for d in rows]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_dashboard(body: DashboardBody, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    """Crée un tableau de bord personnalisé pour l'utilisateur courant."""
    count = db.scalar(select(func.count(CustomDashboard.id)).where(CustomDashboard.user_id == user.id)) or 0
    if count >= MAX_DASHBOARDS_PER_USER:
        _log(db, user, "dashboard.create", body.name, "error", "limite atteinte")
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Maximum {MAX_DASHBOARDS_PER_USER} tableaux de bord par utilisateur")
    try:
        widgets = validate_widgets(body.widgets)
    except ValueError as e:
        _log(db, user, "dashboard.create", body.name, "error", str(e))
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e))
    if body.is_default:
        db.execute(update(CustomDashboard).where(CustomDashboard.user_id == user.id).values(is_default=False))
    now = _now()
    row = CustomDashboard(
        user_id=user.id,
        name=body.name,
        is_default=bool(body.is_default),
        widgets_json=json.dumps(widgets, ensure_ascii=False),
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    _log(db, user, "dashboard.create", row.name, "started", f"{len(widgets)} widget(s)")
    return _out(row)


@router.put("/{dash_id}")
def update_dashboard(
    body: DashboardBody,
    dash_id: int = Path(ge=1),
    db: Session = Depends(get_db),
    user: AdminUser = Depends(current_user),
):
    """Met à jour un tableau de bord personnalisé appartenant à l'utilisateur courant."""
    row = _get_owned(db, user, dash_id)
    try:
        widgets = validate_widgets(body.widgets)
    except ValueError as e:
        _log(db, user, "dashboard.update", body.name, "error", str(e))
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e))
    if body.is_default:
        db.execute(
            update(CustomDashboard)
            .where(CustomDashboard.user_id == user.id, CustomDashboard.id != dash_id)
            .values(is_default=False)
        )
    row.name = body.name
    row.is_default = bool(body.is_default)
    row.widgets_json = json.dumps(widgets, ensure_ascii=False)
    row.updated_at = _now()
    db.commit()
    db.refresh(row)
    _log(db, user, "dashboard.update", row.name, "started", f"{len(widgets)} widget(s)")
    return _out(row)


@router.delete("/{dash_id}")
def delete_dashboard(
    dash_id: int = Path(ge=1),
    confirm: StrictBool = Query(default=False),
    db: Session = Depends(get_db),
    user: AdminUser = Depends(current_user),
):
    """Supprime un tableau de bord personnalisé (`confirm=true` requis)."""
    row = _get_owned(db, user, dash_id)
    if not confirm:
        _log(db, user, "dashboard.delete", row.name, "error", "confirmation manquante")
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Confirmation requise (confirm=true)")
    name = row.name
    db.delete(row)
    db.commit()
    _log(db, user, "dashboard.delete", name, "started")
    return {"deleted": dash_id}
