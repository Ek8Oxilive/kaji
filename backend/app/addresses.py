"""Adresses de secours enregistrées d'une connexion : lecture de la base et construction de ce que le client Proxmox attend (`app/failover.py`)."""
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, object_session

from . import failover
from .db import get_engine
from .models import Connection, ConnectionAddress

MAX_ADDRESSES = 5


def stored(db: Session, c: Connection) -> list[ConnectionAddress]:
    """Les adresses validées POUR l'adresse principale actuelle : une ligne restée d'une autre adresse (ou d'une connexion supprimée) n'est jamais utilisée."""
    return list(db.scalars(select(ConnectionAddress).where(
        ConnectionAddress.conn_id == c.id, ConnectionAddress.for_host == c.host, ConnectionAddress.for_port == c.port).order_by(ConnectionAddress.id)))


def spec(c: Connection) -> failover.Failover | None:
    db = object_session(c)
    if db is None:
        with Session(get_engine()) as s:
            rows = stored(s, c)
            return _spec(c, rows)
    return _spec(c, stored(db, c))


def _spec(c: Connection, rows: list[ConnectionAddress]) -> failover.Failover | None:
    if not rows:
        return None
    return failover.Failover(c.id, c.name, tuple(failover.Endpoint(a.host, a.port, a.tls_cert_pem) for a in rows))


def client_kwargs(c: Connection) -> dict:
    """`{"failover": …}` à ajouter aux paramètres du client, ou rien."""
    f = spec(c)
    return {"failover": f} if f else {}


def current_host(c: Connection) -> str:
    """L'hôte vers lequel parlent les appels de cette connexion en ce moment (proxy SPICE)."""
    f = spec(c)
    return failover.current_endpoint(f, failover.Endpoint(c.host, c.port)).host if f else c.host


def drop(db: Session, conn_id: int) -> int:
    failover.forget(conn_id)
    return db.execute(delete(ConnectionAddress).where(ConnectionAddress.conn_id == conn_id)).rowcount
