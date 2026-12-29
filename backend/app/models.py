from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Connection(Base):
    """Connexion à un cluster Proxmox. Le token est stocké chiffré."""

    __tablename__ = "connections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer, default=8006)
    user: Mapped[str] = mapped_column(String(100))
    token_id: Mapped[str] = mapped_column(String(100))
    token_secret_enc: Mapped[str] = mapped_column(String)
    verify_ssl: Mapped[bool] = mapped_column(Boolean, default=False)
    # Certificat PUBLIC du serveur Proxmox épinglé (PEM), ou NULL : voir `app/tlspin.py`. Quand il est posé, il est le seul accepté.
    tls_cert_pem: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    @property
    def tls_pinned(self) -> bool:
        return bool(self.tls_cert_pem)

    @property
    def tls_fingerprint(self) -> str | None:
        from .tlspin import fingerprint_of_pem
        return fingerprint_of_pem(self.tls_cert_pem) if self.tls_cert_pem else None


class ConnectionAddress(Base):
    """Adresse de secours d'une connexion (#668) : un autre nœud du même cluster, avec son certificat PUBLIC épinglé. `for_host`/`for_port` : l'adresse principale
    pour laquelle elle a été validée (elle ne sert que tant que c'est la même). Aucun secret."""

    __tablename__ = "connection_addresses"
    __table_args__ = (UniqueConstraint("conn_id", "host", "port"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conn_id: Mapped[int] = mapped_column(Integer, index=True)
    for_host: Mapped[str] = mapped_column(String(255))
    for_port: Mapped[int] = mapped_column(Integer)
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    node: Mapped[str] = mapped_column(String(100))
    tls_cert_pem: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    @property
    def tls_fingerprint(self) -> str | None:
        from .tlspin import fingerprint_of_pem
        return fingerprint_of_pem(self.tls_cert_pem)


class AdminUser(Base):
    """Compte du dashboard. Mot de passe stocké haché (argon2id)."""

    __tablename__ = "admin_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # `admin`, `operator` ou `viewer` (`app/roles.py`) ; les comptes d'avant ce champ sont tous `admin` (migration n° 3)
    role: Mapped[str] = mapped_column(String(16), default="admin", server_default="admin")


class AuditLog(Base):
    """Journal des actions d'écriture. Ne contient jamais de secret."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    username: Mapped[str] = mapped_column(String(64))
    connection_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(50))
    target: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20))  # started | error
    upid: Mapped[str | None] = mapped_column(String(300), nullable=True)
    detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Identité Proxmox réellement utilisée (`app/pveidentity.py`) : compte ou jeton, jamais un secret ; vide si l'action n'a rien envoyé à Proxmox.
    pve_identity: Mapped[str | None] = mapped_column(String(200), nullable=True)
    pve_identity_kind: Mapped[str | None] = mapped_column(String(20), nullable=True)


class UserSession(Base):
    """Session ouverte. Un jeton n'est valable que si sa ligne existe ici : la déconnexion la supprime."""

    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AlertRule(Base):
    """Règle d'alerte (lot #413) : un seuil sur les ressources d'une connexion. Nouvelle table : `create_all` la crée. L'adresse du webhook est chiffrée (elle peut porter un jeton)."""

    __tablename__ = "alert_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conn_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(16))             # cpu, mem, storage, node_offline, task_failed
    threshold: Mapped[int] = mapped_column(Integer, default=0)
    minutes: Mapped[int] = mapped_column(Integer, default=5)  # durée pendant laquelle le seuil doit être dépassé avant l'alerte
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    webhook_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    cursor: Mapped[int] = mapped_column(Integer, default=0)   # task_failed : fin de la dernière tâche déjà vue (epoch)
    open_ticket: Mapped[bool] = mapped_column(Boolean, default=False)      # ouvre un ticket GLPI au déclenchement (#640, `app/glpi.py`) ; migration 6
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AlertEvent(Base):
    """État d'une alerte pour un sujet (nœud, stockage…) : pending (seuil dépassé, pas encore assez longtemps), firing, resolved."""

    __tablename__ = "alert_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    rule_id: Mapped[int] = mapped_column(Integer, index=True)
    conn_id: Mapped[int] = mapped_column(Integer, index=True)
    subject: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(10), index=True)
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    fired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    value: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[str | None] = mapped_column(String(200), nullable=True)


class GlpiSettings(Base):
    """Connexion à GLPI (#640) : une seule ligne (`id` = 1), commune à toutes les connexions Proxmox. Jetons chiffrés avec `KAJI_SECRET_KEY`, jamais renvoyés. Nouvelle table."""

    __tablename__ = "glpi_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    url: Mapped[str] = mapped_column(String(300), default="")                # racine de GLPI, sans `/apirest.php`
    app_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)    # facultatif côté GLPI
    user_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)     # vide : entité par défaut du compte (0 est l'entité racine)
    category_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ca_pem: Mapped[str | None] = mapped_column(Text, nullable=True)           # autorité interne (certificat public)
    kaji_url: Mapped[str] = mapped_column(String(300), default="")            # adresse de Kaji mise en lien dans le ticket
    max_per_hour: Mapped[int] = mapped_column(Integer, default=10)
    updated_by: Mapped[str] = mapped_column(String(64), default="")


class GlpiTicket(Base):
    """File d'envoi vers GLPI (#640) : une ligne par alerte (`event_id` unique). `ref` est écrite dans le ticket et recherchée avant tout nouvel essai. Nouvelle table."""

    __tablename__ = "glpi_tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(Integer, unique=True)
    rule_id: Mapped[int] = mapped_column(Integer, index=True)
    conn_id: Mapped[int] = mapped_column(Integer)
    ref: Mapped[str] = mapped_column(String(24), unique=True)
    title: Mapped[str] = mapped_column(String(250))
    content: Mapped[str] = mapped_column(Text)                                # HTML déjà échappé, figé au déclenchement
    state: Mapped[str] = mapped_column(String(10), index=True)                # queued, waiting (plafond), created, failed, skipped
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)     # dernier envoi (compte dans le plafond) : au-delà, le ticket existe PEUT-ÊTRE
    base_url: Mapped[str] = mapped_column(String(300), default="")            # GLPI où le ticket a été ouvert
    ticket_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    followup: Mapped[str] = mapped_column(String(10), default="")             # suivi de résolution : vide, queued, done, failed
    followup_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    followup_posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ScheduledAction(Base):
    """Action planifiée sur une machine (lot #411) : une action de la liste blanche, des jours de semaine, une heure dans un fuseau. Nouvelle table : `create_all` la crée."""

    __tablename__ = "scheduled_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conn_id: Mapped[int] = mapped_column(Integer, index=True)
    node: Mapped[str] = mapped_column(String(63))
    gtype: Mapped[str] = mapped_column(String(8))
    vmid: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(16))
    days: Mapped[str] = mapped_column(String(16))             # « 0,1,4 » (0 = lundi)
    time: Mapped[str] = mapped_column(String(5))              # « HH:MM »
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Paris")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_key: Mapped[str | None] = mapped_column(String(16), nullable=True)       # minute locale déjà traitée : jamais rejouée
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(16), nullable=True)    # ok, skipped, refused, error
    last_detail: Mapped[str | None] = mapped_column(String(200), nullable=True)


class HealthReport(Base):
    """Rapport de santé hebdomadaire d'une connexion (#628) : réglages, envoi et dernier résultat. Mot de passe SMTP et adresse Teams chiffrés avec `KAJI_SECRET_KEY`, jamais renvoyés.
    Nouvelle table : `create_all` la crée."""

    __tablename__ = "health_reports"

    conn_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    weekday: Mapped[int] = mapped_column(Integer, default=0)                 # 0 = lundi
    time: Mapped[str] = mapped_column(String(5), default="08:00")
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Paris")
    lang: Mapped[str] = mapped_column(String(2), default="fr")
    cert_days: Mapped[int] = mapped_column(Integer, default=30)              # certificat signalé s'il expire avant
    wear_percent: Mapped[int] = mapped_column(Integer, default=80)           # disque signalé à partir de cette usure
    backup_days: Mapped[int] = mapped_column(Integer, default=7)             # machine signalée si sa dernière sauvegarde est plus vieille
    email_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    smtp_host: Mapped[str] = mapped_column(String(253), default="")
    smtp_port: Mapped[int] = mapped_column(Integer, default=587)
    smtp_security: Mapped[str] = mapped_column(String(8), default="starttls")  # starttls, tls, none
    smtp_user: Mapped[str] = mapped_column(String(200), default="")
    smtp_password_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    mail_from: Mapped[str] = mapped_column(String(200), default="")
    mail_to: Mapped[str] = mapped_column(Text, default="")                   # adresses séparées par des virgules
    teams_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    teams_url_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_key: Mapped[str | None] = mapped_column(String(16), nullable=True)  # minute locale déjà traitée : jamais rejouée
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(10), nullable=True)   # ok, error
    last_detail: Mapped[str | None] = mapped_column(String(200), nullable=True)
    updated_by: Mapped[str] = mapped_column(String(64), default="")


class UserToken(Base):
    """Jeton Proxmox PERSONNEL d'un utilisateur de Kaji pour une connexion (lot #440, option A du cadrage). Le secret est chiffré avec la clé SÉPARÉE
    `KAJI_TOKEN_KEY` (`app/tokenkey.py`), jamais avec `KAJI_SECRET_KEY` ; il n'est jamais renvoyé par l'API ni journalisé."""

    __tablename__ = "user_tokens"
    __table_args__ = (UniqueConstraint("user_id", "conn_id", name="uq_user_tokens_user_conn"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)            # AdminUser.id
    conn_id: Mapped[int] = mapped_column(Integer, index=True)            # Connection.id
    pve_user: Mapped[str] = mapped_column(String(100))                   # « alice@pve »
    token_id: Mapped[str] = mapped_column(String(100))
    secret_enc: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))        # plus tôt de : date donnée, expiration lue chez Proxmox, durée maximale
    privsep: Mapped[bool] = mapped_column(Boolean, default=True)
    verified: Mapped[bool] = mapped_column(Boolean, default=False)       # vrai si Proxmox a confirmé les privilèges séparés ET l'expiration (relus avec le jeton lui-même)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    refused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)      # Proxmox a répondu 401 : jeton expiré ou révoqué chez lui


class ServiceToken(Base):
    """Jeton de SERVICE d'une connexion (lot #441) : utilisé par le planificateur et les alertes, jamais par un utilisateur. LIMITÉ aux droits dont ces fonctions ont besoin
    (vérifié à l'enregistrement), chiffré avec la clé séparée `KAJI_TOKEN_KEY`, jamais renvoyé par l'API."""

    __tablename__ = "service_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conn_id: Mapped[int] = mapped_column(Integer, unique=True)           # un seul jeton de service par connexion
    pve_user: Mapped[str] = mapped_column(String(100))
    token_id: Mapped[str] = mapped_column(String(100))
    secret_enc: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    refused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MonitoringToken(Base):
    """Jeton de SUPERVISION (#639) : ouvre `GET /api/monitoring/status` (lue par Zabbix) et rien d'autre. Seule son empreinte SHA-256 est gardée. Nouvelle table : `create_all` la crée."""

    __tablename__ = "monitoring_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LoginFailure(Base):
    """Un échec de connexion (ou de jeton de première configuration, de mot de passe…) par clé, pour le limiteur PERSISTANT (lot #446) : un redémarrage ne remet plus le compteur à zéro.
    Ne contient JAMAIS de mot de passe ni d'identifiant saisi : seulement la clé (adresse IP, éventuellement préfixée) et l'heure."""

    __tablename__ = "login_failures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class UserTotp(Base):
    """Double authentification (TOTP) pour se connecter à Kaji (lot #444). Une ligne par compte. Le secret est chiffré avec `KAJI_SECRET_KEY` (comme les jetons des connexions).
    `confirmed` : faux tant que l'utilisateur n'a pas tapé un premier code valide (le TOTP n'est alors PAS exigé à la connexion). `last_step` : dernier pas accepté, pour refuser un rejeu."""

    __tablename__ = "user_totp"

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    secret_enc: Mapped[str] = mapped_column(String)
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    last_step: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TotpRecoveryCode(Base):
    """Code de secours (à usage unique) d'un compte qui a le TOTP. Seule l'EMPREINTE est stockée, jamais le code."""

    __tablename__ = "totp_recovery_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserScope(Base):
    """Périmètre d'un compte de Kaji (lot #447) : une ligne par machine autorisée (`vmid`) et par connexion. Un compte SANS ligne n'est pas restreint ; un compte AVEC au moins une ligne ne voit
    et ne touche que ces machines (`app/scope.py`, décidé par le serveur à chaque requête). Un administrateur n'a jamais de périmètre."""

    __tablename__ = "user_scopes"
    __table_args__ = (UniqueConstraint("user_id", "conn_id", "vmid", name="uq_user_scope"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    conn_id: Mapped[int] = mapped_column(Integer)
    vmid: Mapped[int] = mapped_column(Integer)


class AuthSetting(Base):
    """Réglages de connexion par le SSO (`oidc`) ou l'annuaire (`ldap`) saisis dans l'interface (lot #443) ; ils PRIMENT sur le `.env`. Une ligne par fournisseur.
    `values_json` : réglages non secrets. `secret_enc` : secrets (mot de passe du compte de lecture, secret du client) en JSON CHIFFRÉ avec `KAJI_SECRET_KEY`, jamais renvoyés par l'API ni journalisés.
    Nouvelle table : pas de migration numérotée."""

    __tablename__ = "auth_settings"

    provider: Mapped[str] = mapped_column(String(16), primary_key=True)
    values_json: Mapped[str] = mapped_column(Text, default="{}")
    secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_by: Mapped[str] = mapped_column(String(64), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class UserIdentity(Base):
    """Lien entre un compte de Kaji et SON identité chez un fournisseur SSO (lot #443) : `(issuer, sub)` identifie la personne de façon stable, même si son nom change chez le fournisseur.
    Une fois posé, le lien ne se déplace pas : un nom d'utilisateur repris par quelqu'un d'autre ne donne pas accès au compte."""

    __tablename__ = "user_identities"
    __table_args__ = (UniqueConstraint("issuer", "sub", name="uq_identity_issuer_sub"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    issuer: Mapped[str] = mapped_column(String(255))
    sub: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class CustomDashboard(Base):
    """Tableau de bord personnalisé et modulaire d'un utilisateur de Kaji (disposition et widgets en JSON validé)."""

    __tablename__ = "custom_dashboards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(80))
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    widgets_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AppBranding(Base):
    """Logo optionnel d'entreprise affiché au-dessus du nom du cluster sur le tableau de bord."""

    __tablename__ = "app_branding"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    logo_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    logo_height: Mapped[int] = mapped_column(Integer, default=48)
    updated_by: Mapped[str] = mapped_column(String(64), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class WitnessNode(Base):
    """Nœud désigné « témoin » (vote seulement) pour une connexion : Kaji n'y place aucune machine (`app/witness.py`)."""

    __tablename__ = "witness_nodes"
    __table_args__ = (UniqueConstraint("connection_id", "node"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    connection_id: Mapped[int] = mapped_column(Integer, index=True)
    node: Mapped[str] = mapped_column(String(64))


class ClusterUpdate(Base):
    """Mise à jour du cluster nœud par nœud (`app/clusterupdate.py`) : où elle en est, pour reprendre après un arrêt ou un redémarrage de Kaji. Aucun secret."""

    __tablename__ = "cluster_updates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    connection_id: Mapped[int] = mapped_column(Integer, index=True)
    status: Mapped[str] = mapped_column(String(20))                       # running | waiting | ok | stopped | failed | interrupted
    wait: Mapped[str | None] = mapped_column(String(20), nullable=True)    # waiting : upgrade (terminal root@pam) | kaji (déplacer Kaji)
    error_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    stop_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    closed: Mapped[bool] = mapped_column(Boolean, default=False)
    current: Mapped[int] = mapped_column(Integer, default=0)
    nodes_json: Mapped[str] = mapped_column(Text)                          # [{node, witness, step, …}] dans l'ordre de passage
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MaintenanceRun(Base):
    """Une mise en maintenance d'un nœud (`app/maintenance.py`) : ouverte tant que `closed` est faux. Survit à un redémarrage de Kaji (nouvelle table : pas de migration)."""

    __tablename__ = "maintenance_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    connection_id: Mapped[int] = mapped_column(Integer, index=True)
    node: Mapped[str] = mapped_column(String(64))
    phase: Mapped[str] = mapped_column(String(8), default="drain")           # drain | restore
    status: Mapped[str] = mapped_column(String(12), default="running")       # running | ok | stopped | failed | interrupted
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    stop_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    cancel_task: Mapped[bool] = mapped_column(Boolean, default=True)        # à l'arrêt : annuler aussi la migration en cours
    closed: Mapped[bool] = mapped_column(Boolean, default=False)
    with_local_disks: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MaintenanceItem(Base):
    """Une machine d'une maintenance : son nœud d'origine, sa destination et où elle en est."""

    __tablename__ = "maintenance_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(Integer, index=True)
    pos: Mapped[int] = mapped_column(Integer)                                 # ordre de migration
    vmid: Mapped[int] = mapped_column(Integer)
    gtype: Mapped[str] = mapped_column(String(8))
    name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    was_running: Mapped[bool] = mapped_column(Boolean, default=False)
    live_ok: Mapped[bool] = mapped_column(Boolean, default=False)           # la coupure d'une machine en marche a été confirmée
    origin: Mapped[str] = mapped_column(String(64))
    target: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)   # nœud de la tâche en cours
    status: Mapped[str] = mapped_column(String(10), default="pending")      # pending | migrating | moved | returned | stayed | failed
    detail: Mapped[str | None] = mapped_column(String(300), nullable=True)
    upid: Mapped[str | None] = mapped_column(String(300), nullable=True)


class HaRuleSuspension(Base):
    """Règle HA `node-affinity` mise de côté par Kaji le temps d'une maintenance (`app/affinity.py`) : la ligne reste « en attente » tant que `restored_at` est
    vide. Écrite AVANT d'écrire chez Proxmox. Seules ces règles-là sont remises ensuite. Nouvelle table : pas de migration."""

    __tablename__ = "ha_rule_suspensions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    connection_id: Mapped[int] = mapped_column(Integer, index=True)
    run_id: Mapped[int] = mapped_column(Integer, index=True)              # maintenance qui l'a mise de côté
    node: Mapped[str] = mapped_column(String(64))
    rule: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(8))                          # disable | restrict
    resources: Mapped[str] = mapped_column(String(1024))                  # `vm:100,ct:101`
    previous_nodes: Mapped[str] = mapped_column(String(1024))             # `a:2,b:1`
    previous_strict: Mapped[bool] = mapped_column(Boolean, default=False)
    applied_nodes: Mapped[str | None] = mapped_column(String(1024), nullable=True)     # mode restrict
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    restored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RestoreTest(Base):
    """Un test de restauration (`app/restoretest.py`) : la copie temporaire (identifiant ET marque), où il en est, son résultat et l'état du nettoyage. Nouvelle table : pas de migration."""

    __tablename__ = "restore_tests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    connection_id: Mapped[int] = mapped_column(Integer, index=True)
    schedule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_vmid: Mapped[int] = mapped_column(Integer)
    source_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    volid: Mapped[str | None] = mapped_column(String(300), nullable=True)
    backup_time: Mapped[int | None] = mapped_column(Integer, nullable=True)   # date de la sauvegarde (epoch)
    node: Mapped[str] = mapped_column(String(64))
    storage: Mapped[str] = mapped_column(String(64))
    vmid: Mapped[int | None] = mapped_column(Integer, nullable=True)          # la COPIE
    copy_name: Mapped[str] = mapped_column(String(64), default="")
    marker: Mapped[str] = mapped_column(String(64), default="")               # aussi dans la description de la copie
    hold_seconds: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12), default="running")        # running | ok | failed | stopped | interrupted | refused
    outcome: Mapped[str | None] = mapped_column(String(12), nullable=True)    # résultat décidé AVANT le nettoyage (survit à un redémarrage)
    step: Mapped[str] = mapped_column(String(10), default="restore")          # check | restore | isolate | start | verify | stop | delete | done
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    error_what: Mapped[str | None] = mapped_column(String(300), nullable=True)
    error_step: Mapped[str | None] = mapped_column(String(10), nullable=True)
    proof: Mapped[str] = mapped_column(String(10), default="none")            # none | started | responds
    agent: Mapped[str] = mapped_column(String(10), default="absent")          # absent | silent | denied | answered
    restore_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    upid: Mapped[str | None] = mapped_column(String(300), nullable=True)      # tâche Proxmox en cours
    cleanup: Mapped[str] = mapped_column(String(10), default="none")          # none | pending | done | left | dismissed
    cleanup_detail: Mapped[str | None] = mapped_column(String(300), nullable=True)
    stop_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    identity: Mapped[str | None] = mapped_column(String(200), nullable=True)  # compte ou jeton Proxmox utilisé (jamais de secret)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RestoreTestSchedule(Base):
    """Test de restauration planifié : la dernière sauvegarde d'une VM, à jours et heure fixes."""

    __tablename__ = "restore_test_schedules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    connection_id: Mapped[int] = mapped_column(Integer, index=True)
    vmid: Mapped[int] = mapped_column(Integer)
    node: Mapped[str] = mapped_column(String(64))
    storage: Mapped[str] = mapped_column(String(64))
    hold_seconds: Mapped[int] = mapped_column(Integer)
    days: Mapped[str] = mapped_column(String(20))
    time: Mapped[str] = mapped_column(String(5))
    timezone: Mapped[str] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(64))
    last_key: Mapped[str | None] = mapped_column(String(20), nullable=True)


class SelfUpdate(Base):
    """Mise à jour de Kaji (une seule ligne) : réglages, dernier résultat de la vérification GitHub et dernière notification. Nouvelle table : `create_all` la crée."""

    __tablename__ = "self_update"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    check_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    notify: Mapped[bool] = mapped_column(Boolean, default=False)              # prévenir par les canaux du rapport de santé
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    base_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)   # version installée au moment de la vérification
    ahead: Mapped[int | None] = mapped_column(Integer, nullable=True)         # nombre de commits d'avance de `main`
    latest: Mapped[str | None] = mapped_column(String(40), nullable=True)
    changes: Mapped[str] = mapped_column(Text, default="[]")                  # titres des commits (JSON), du plus récent au plus ancien
    error: Mapped[str | None] = mapped_column(String(20), nullable=True)      # code : network, rate_limit, unknown_version, reply
    notified_latest: Mapped[str | None] = mapped_column(String(40), nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
