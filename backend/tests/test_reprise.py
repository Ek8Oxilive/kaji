"""Le contexte chargé à chaque reprise (`CLAUDE.md`, `AGENTS.md`, `docs/REPRISE.md`) doit rester court : le détail va dans `docs/historique.md`."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIMITS = {"CLAUDE.md": 1_000, "AGENTS.md": 8_000, "docs/REPRISE.md": 8_000}          # en caractères (≈ 4 par token)
MAX_LINE = {"docs/REPRISE.md": 600, "AGENTS.md": 600, "CLAUDE.md": 600}


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8").replace("\r\n", "\n")


@pytest.mark.parametrize("name", LIMITS)
def test_startup_file_stays_short(name):
    size = len(_read(name))
    assert size <= LIMITS[name], f"{name} : {size} caractères (limite {LIMITS[name]}). Remplace au lieu d'ajouter ; le détail va dans docs/historique.md"


@pytest.mark.parametrize("name", MAX_LINE)
def test_startup_file_has_no_giant_line(name):
    long = [i for i, line in enumerate(_read(name).split("\n"), 1) if len(line) > MAX_LINE[name]]
    assert not long, f"{name} : lignes {long} de plus de {MAX_LINE[name]} caractères (une ligne courte par lot ; le détail va dans docs/historique.md)"


def test_only_the_two_short_files_are_imported_at_startup():
    # `@chemin` hors bloc de code = fichier chargé en entier à chaque session.
    imports = {name: re.findall(r"(?<![\w`])@((?:[\w.-]+/)*[\w.-]+\.md)\b", _read(name)) for name in LIMITS}
    assert sorted(imports["CLAUDE.md"]) == ["AGENTS.md", "docs/REPRISE.md"]
    assert imports["AGENTS.md"] == [] and imports["docs/REPRISE.md"] == []


def test_short_page_is_not_merged_by_union_and_archive_exists():
    attrs = _read(".gitattributes")
    assert not re.search(r"^docs/REPRISE\.md\s.*merge=union", attrs, re.M), "merge=union ferait regonfler docs/REPRISE.md"
    assert re.search(r"^docs/historique\.md\s+merge=union$", attrs, re.M)
    assert (ROOT / "docs" / "historique.md").is_file()
