"""Validation stricte des tableaux de bord personnalisés et de leurs widgets modulaires."""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

MAX_DASHBOARDS_PER_USER = 20
MAX_WIDGETS_PER_DASHBOARD = 30

WidgetType = Literal[
    "cluster_summary",
    "kpi_stat",
    "section_header",
    "nodes_grid",
    "guests_list",
    "node_chart",
    "guest_chart",
    "storage_usage",
    "recent_tasks",
    "alerts_panel",
    "quick_actions",
    "notes_widget",
]

ColSpan = Literal[3, 4, 6, 8, 12]
WidgetAccent = Literal["default", "accent", "ok", "warn", "danger"]
WidgetFrame = Literal["auto", "card", "none"]

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{0,64}$")


def _clean_text(v: str, max_len: int) -> str:
    s = "".join(ch for ch in v if ch >= " " or ch in "\n\t").strip()
    if len(s) > max_len:
        raise ValueError(f"texte trop long (max {max_len})")
    return s


class ClusterSummaryConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    show_nodes: StrictBool = True
    show_guests: StrictBool = True
    show_ram: StrictBool = True
    show_cpu: StrictBool = True
    show_stopped: StrictBool = True


class KpiStatConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    metric: Literal[
        "nodes_online",
        "guests_running",
        "guests_total",
        "cpu_pct",
        "ram_pct",
        "ram_used",
        "vms_count",
        "lxc_count",
    ] = "guests_running"
    subtitle: str = Field(default="", max_length=80)

    @field_validator("subtitle")
    @classmethod
    def _v_subtitle(cls, v: str) -> str:
        return _clean_text(v, 80)


class SectionHeaderConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    description: str = Field(default="", max_length=200)

    @field_validator("description")
    @classmethod
    def _v_description(cls, v: str) -> str:
        return _clean_text(v, 200)


class NodesGridConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    nodes: list[str] = Field(default_factory=list, max_length=32)
    columns: Literal[1, 2, 3, 4] = 3

    @field_validator("nodes")
    @classmethod
    def _v_nodes(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for item in v:
            s = item.strip()
            if s and _SAFE_NAME_RE.fullmatch(s):
                out.append(s)
        return out


class GuestsListConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    state: Literal["all", "running", "paused", "stopped"] = "all"
    kind: Literal["all", "qemu", "lxc"] = "all"
    node: str = Field(default="", max_length=64)
    pool: str = Field(default="", max_length=64)
    tag: str = Field(default="", max_length=64)
    search: str = Field(default="", max_length=64)
    show_filters: StrictBool = True
    max_items: int = Field(default=0, ge=0, le=200)
    sort_by: Literal["vmid", "name", "cpu", "mem"] = "vmid"
    view_mode: Literal["cards", "compact"] = "cards"

    @field_validator("node", "pool", "tag")
    @classmethod
    def _v_ident(cls, v: str) -> str:
        s = v.strip()
        if s and not _SAFE_NAME_RE.fullmatch(s):
            raise ValueError("identifiant invalide")
        return s

    @field_validator("search")
    @classmethod
    def _v_search(cls, v: str) -> str:
        return _clean_text(v, 64)


class NodeChartConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    node: str = Field(default="", max_length=64)
    metric: Literal["cpu", "mem", "net", "load"] = "cpu"
    timeframe: Literal["hour", "day", "week", "month", "year"] = "hour"

    @field_validator("node")
    @classmethod
    def _v_node(cls, v: str) -> str:
        s = v.strip()
        if s and not _SAFE_NAME_RE.fullmatch(s):
            raise ValueError("nom de nœud invalide")
        return s


class GuestChartConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    node: str = Field(default="", max_length=64)
    gtype: Literal["qemu", "lxc"] = "qemu"
    vmid: int = Field(default=0, ge=0, le=999_999_999)
    metric: Literal["cpu", "mem", "net", "disk"] = "cpu"
    timeframe: Literal["hour", "day", "week", "month", "year"] = "hour"

    @field_validator("node")
    @classmethod
    def _v_node(cls, v: str) -> str:
        s = v.strip()
        if s and not _SAFE_NAME_RE.fullmatch(s):
            raise ValueError("nom de nœud invalide")
        return s


class StorageUsageConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    node: str = Field(default="", max_length=64)
    only_active: StrictBool = True

    @field_validator("node")
    @classmethod
    def _v_node(cls, v: str) -> str:
        s = v.strip()
        if s and not _SAFE_NAME_RE.fullmatch(s):
            raise ValueError("nom de nœud invalide")
        return s


class RecentTasksConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    limit: int = Field(default=8, ge=1, le=30)
    only_errors: StrictBool = False


class AlertsPanelConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    limit: int = Field(default=8, ge=1, le=30)
    only_active: StrictBool = True


class QuickActionItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    label: str = Field(min_length=1, max_length=50)
    kind: Literal["page", "node", "guest", "new_vm", "new_lxc"]
    target: str = Field(default="", max_length=64)
    gtype: Literal["qemu", "lxc"] | None = None
    vmid: int | None = Field(default=None, ge=1, le=999_999_999)

    @field_validator("label")
    @classmethod
    def _v_label(cls, v: str) -> str:
        s = _clean_text(v, 50)
        if not s:
            raise ValueError("libellé requis")
        return s

    @field_validator("target")
    @classmethod
    def _v_target(cls, v: str) -> str:
        s = v.strip()
        if s and not _SAFE_NAME_RE.fullmatch(s):
            raise ValueError("cible invalide")
        return s


class QuickActionsConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    items: list[QuickActionItem] = Field(default_factory=list, max_length=12)
    layout: Literal["wrap", "grid"] = "wrap"


class NotesWidgetConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    content: str = Field(default="", max_length=4000)
    tone: Literal["neutral", "info", "warn", "danger"] = "neutral"

    @field_validator("content")
    @classmethod
    def _v_content(cls, v: str) -> str:
        return "".join(ch for ch in v if ch >= " " or ch in "\n\t")


_CONFIG_MODELS: dict[str, type[BaseModel]] = {
    "cluster_summary": ClusterSummaryConfig,
    "kpi_stat": KpiStatConfig,
    "section_header": SectionHeaderConfig,
    "nodes_grid": NodesGridConfig,
    "guests_list": GuestsListConfig,
    "node_chart": NodeChartConfig,
    "guest_chart": GuestChartConfig,
    "storage_usage": StorageUsageConfig,
    "recent_tasks": RecentTasksConfig,
    "alerts_panel": AlertsPanelConfig,
    "quick_actions": QuickActionsConfig,
    "notes_widget": NotesWidgetConfig,
}


class WidgetIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(min_length=1, max_length=40)
    type: WidgetType
    title: str = Field(min_length=1, max_length=80)
    col_span: ColSpan = 6
    accent: WidgetAccent = "default"
    frame: WidgetFrame = "auto"
    compact: StrictBool = False
    hide_header: StrictBool = False
    config: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _v_id(cls, v: str) -> str:
        if not _ID_RE.fullmatch(v):
            raise ValueError("identifiant de widget invalide")
        return v

    @field_validator("title")
    @classmethod
    def _v_title(cls, v: str) -> str:
        s = _clean_text(v, 80)
        if not s:
            raise ValueError("titre de widget requis")
        return s


class DashboardBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=80)
    is_default: StrictBool = False
    widgets: list[WidgetIn] = Field(default_factory=list, max_length=MAX_WIDGETS_PER_DASHBOARD)

    @field_validator("name")
    @classmethod
    def _v_name(cls, v: str) -> str:
        s = _clean_text(v, 80)
        if not s:
            raise ValueError("nom du dashboard requis")
        return s


def validate_widgets(widgets: list[WidgetIn]) -> list[dict[str, Any]]:
    """Valide chaque widget selon son type et renvoie une liste JSON-sérialisable sans clé inconnue."""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for w in widgets:
        if w.id in seen:
            raise ValueError(f"identifiant de widget en double : {w.id}")
        seen.add(w.id)
        cfg_cls = _CONFIG_MODELS[w.type]
        cfg = cfg_cls.model_validate(w.config or {})
        out.append({
            "id": w.id,
            "type": w.type,
            "title": w.title,
            "col_span": w.col_span,
            "accent": w.accent,
            "frame": w.frame,
            "compact": w.compact,
            "hide_header": w.hide_header,
            "config": cfg.model_dump(),
        })
    return out
