import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .config import get_settings
from .crypto import SecretUnreadable
from .db import init_db
from .csrf import OriginGuard
from .limits import ConcurrencyLimit
from .pveidentity import IdentityScope
from .routers import load_routers


@asynccontextmanager
async def lifespan(app: FastAPI):
    from .config import check_secret_key, get_settings
    warning = check_secret_key(get_settings().kaji_secret_key)          # refuse une clé d'exemple AVANT d'ouvrir la base ou d'accepter une requête
    if warning:
        logging.getLogger("uvicorn.error").warning(warning)
    from . import auditexport
    errors = auditexport.check_config()                              # export de l'audit mal configuré : on ne démarre pas (perdre l'audit en silence serait pire)
    if errors:
        raise RuntimeError("Configuration de l'export de l'audit invalide : " + " ; ".join(errors))
    from . import oidc
    sso_errors = oidc.check_config()                                  # SSO mal configuré : on ne démarre pas (un SSO à moitié réglé ouvrirait une porte mal comprise)
    if sso_errors:
        raise RuntimeError("Configuration du SSO invalide : " + " ; ".join(sso_errors))
    init_db()
    from . import audit
    from .db import get_engine
    from sqlalchemy.orm import Session
    with Session(get_engine()) as db:
        audit.purge_old(db, get_settings().kaji_audit_retention_days)
    task = None
    if get_settings().kaji_scheduler:                                  # planificateur d'actions (lot #411) : une tâche de fond, arrêtée avec l'application
        import asyncio

        from . import scheduler
        from .proxmox import ProxmoxClient
        from .deps import service_factory
        task = asyncio.create_task(scheduler.loop(service_factory(ProxmoxClient), lambda: Session(get_engine())))
    yield
    if task is not None:
        task.cancel()
    auditexport.flush()                                              # vide la file du syslog avant l'arrêt


app = FastAPI(title="Kaji", lifespan=lifespan, redirect_slashes=False)      # pas de redirection de barre finale : elle était construite avec l'en-tête Host, en HTTP, sans port (pentest #450, F3)
app.add_middleware(OriginGuard)         # écritures venues d'un autre site refusées (app/csrf.py)
app.add_middleware(ConcurrencyLimit)       # lit KAJI_MAX_CONCURRENT_REQUESTS à chaque requête ; 503 tout de suite au-delà, au lieu de tout bloquer (app/limits.py)
app.add_middleware(IdentityScope)          # une portée par requête : l'audit y lit l'identité Proxmox utilisée (app/pveidentity.py)
for _router in load_routers():           # ordre déclaré par chaque module (voir routers/__init__.py)
    app.include_router(_router)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """En-têtes défensifs sur toutes les réponses ; l'API n'est jamais mise en cache (état du cluster, sessions)."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError):
    """Erreurs de validation SANS la valeur saisie. Par défaut FastAPI renvoie « input » : sur un champ manquant,
    c'est le corps entier de la requête, donc un mot de passe ou le secret d'un token serait recopié en clair."""
    return JSONResponse(status_code=422, content={"detail": [
        {"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]})


@app.exception_handler(OverflowError)
async def number_out_of_range(_: Request, exc: OverflowError):
    """Un entier trop grand pour SQLite (ex. `/api/connections/99999999999999999999`) donnait un 500 brut (sonde de sécurité, J3) : c'est une valeur invalide, pas une panne."""
    return JSONResponse(status_code=422, content={"detail": "Valeur numérique hors limites"})


SECRET_UNREADABLE_DETAIL = "Un secret enregistré est illisible avec la clé actuelle (KAJI_SECRET_KEY a changé ?). Double authentification : utilise un code de secours, ou demande à un administrateur de la retirer (docs/runbook.md)."


@app.exception_handler(SecretUnreadable)
async def secret_unreadable(_: Request, exc: SecretUnreadable):
    """Clé changée ou perdue : un secret enregistré (ex. le TOTP d'un compte) ne se déchiffre plus. C'était un 500 brut (essai Docker du 2026-11-30) ; le message dit quoi faire, jamais une valeur."""
    return JSONResponse(status_code=409, content={"detail": SECRET_UNREADABLE_DETAIL})


@app.get("/api/health")
async def health():
    return {"status": "ok"}
