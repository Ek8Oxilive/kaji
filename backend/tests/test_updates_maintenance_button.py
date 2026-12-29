"""Page « Mises à jour » : chaque nœud a son bouton de mode maintenance et, au même endroit, le suivi et la sortie (#670). La page du nœud garde les siens."""
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
PAGE = (SRC / "pages" / "MisesAJour.tsx").read_text(encoding="utf-8")
SECTION = (SRC / "components" / "NodeMaintenance.tsx").read_text(encoding="utf-8")


def test_the_button_is_on_the_card_not_behind_the_blockers():
    card = PAGE[PAGE.index("function NodeCardUpdates"):PAGE.index("export function MisesAJour")]
    assert "{!witness.has(n.node) && maintenance !== n.node && <StartMaintenanceButton" in card
    assert "<NodeMaintenance connId={connId} node={n.node} online={n.online} compact />" in card
    assert "NodeMaintenance" not in (SRC / "components" / "NodeUpgrade.tsx").read_text(encoding="utf-8")      # un seul suivi par carte


def test_the_node_page_keeps_its_section():
    assert "<NodeMaintenance connId={active.id} node={node} online={online} />" in (SRC / "pages" / "Node.tsx").read_text(encoding="utf-8")


def test_only_an_administrator_sees_the_button_and_a_cluster_update_locks_it():
    button = SECTION[SECTION.index("export function StartMaintenanceButton"):SECTION.index("export function NodeMaintenance")]
    assert "if (!isAdmin) return null;" in button and "disabled={!!why" in button
    for action in ('isAdmin && !updating && run.status === "running"', "isAdmin && !updating && idle"):
        assert action in SECTION


def test_leaving_or_entering_refreshes_the_blocking_machines():
    assert '["upgrade-check", connId]' in (SRC / "lib" / "maintenance.ts").read_text(encoding="utf-8")
