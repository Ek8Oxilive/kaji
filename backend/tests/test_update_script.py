"""`tools/update.sh` (mise à jour de Kaji), essayé avec un FAUX `docker`, un FAUX `systemctl`, un vrai `git` et les vrais `tools/backup.sh` / `tools/restore.sh`.

Ce qui est vérifié : l'ordre (sauvegarde avant tout changement), les refus, le choix des fichiers Compose, le retour arrière (code, images, base), le verrou, la demande
de l'interface (jamais lue). Ce que ces tests ne prouvent PAS : le vrai Docker Compose et le vrai systemd.
"""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(not all(shutil.which(x) for x in ("git", "flock", "setsid")), reason="git, flock et setsid requis")

FAKE_DOCKER = r"""#!/bin/sh
echo "docker $* [${COMPOSE_FILE:-}] [$(git rev-parse --short HEAD)]" >> "$SHIM_LOG"
head=$(git rev-parse HEAD)
case "$1" in
  inspect) case "$3" in *Config*) echo "${SHIM_IMAGE:-kaji-backend}" ;; *) echo sha256:ancienne ;; esac; exit 0 ;;
  tag) exit 0 ;;
  compose) shift ;;
  *) exit 0 ;;
esac
while [ "${1:-}" = -f ]; do shift 2; done
case "$*" in
  "ps -a --services"|"ps --status running --services") printf 'backend\nweb\n'; [ -z "${SHIM_TLS:-}" ] || echo tls ;;
  "ps -a -q "*) echo "cid-$4" ;;
  *"app.migrations status") [ -z "${SHIM_BACKEND_DOWN:-}" ] || exit 1; echo "{'current': 1, 'latest': 1, 'pending': []}" ;;
  *"admin_cli backup --stdout") [ -z "${SHIM_BACKUP_FAIL:-}" ] || exit 1; printf 'SQLite format 3\000donnees' ;;
  *"admin_cli verify"*) cat >/dev/null 2>&1 < /dev/null; exit 0 ;;
  build) [ -z "${SHIM_BUILD_FAIL:-}" ] || exit 1 ;;
  "exec -T web wget"*) [ "$head" != "${SHIM_BAD:-}" ] || exit 1 ;;
esac
exit 0
"""
FAKE_SYSTEMCTL = '#!/bin/sh\necho "systemctl $*" >> "$SHIM_LOG"\n'
GIT = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
MIGRATIONS = "MIGRATIONS = [\n    Migration(1, \"a\"),\n]\n"


@pytest.fixture
def lab(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("docker", FAKE_DOCKER), ("systemctl", FAKE_SYSTEMCTL)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    origin = tmp_path / "origine"
    for f in ("docker-compose.yml", "docker-compose.tls.yml", ".gitignore", "tools/update.sh", "tools/backup.sh", "tools/restore.sh", "tools/_compose.sh",
              "maj/demande/.gitkeep", "maj/etat/.gitkeep"):
        (origin / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / f, origin / f)
    (origin / "backend/app").mkdir(parents=True)
    (origin / "backend/app/migrations.py").write_text(MIGRATIONS)

    def git(*args, cwd=origin):
        return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "v1")
    target = tmp_path / "kaji"
    git("clone", "-q", str(origin), str(target), cwd=tmp_path)
    (target / ".env").write_text("KAJI_SECRET_KEY=x\n")
    log = tmp_path / "shim.log"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "SHIM_LOG": str(log), "HOME": str(tmp_path / "home"), "KAJI_MAJ_PAUSE": "0", "KAJI_MAJ_ESSAIS": "3",
           "KAJI_MAJ_MIN_LIBRE_KO": "1", "KAJI_MAJ_COMMANDE": str(tmp_path / "kaji-maj"), "KAJI_MAJ_UNITES": str(tmp_path / "unites"),
           "KAJI_MAJ_SANS_ROOT": "1", "KAJI_MAJ_UID": str(os.getuid())}
    for name in ("COMPOSE_FILE", "KAJI_DIR", "KAJI_BACKUP_DIR"):
        env.pop(name, None)

    class Lab:
        backups = tmp_path / "home" / "sauvegardes"

        def run(self, *args, **extra):
            return subprocess.run(["sh", str(target / "tools/update.sh"), *args], capture_output=True, text=True, env={**env, **extra}, timeout=60)

        def publish(self, migrations=MIGRATIONS):
            (origin / "NOUVEAU").write_text(git("rev-parse", "HEAD"))
            (origin / "backend/app/migrations.py").write_text(migrations)
            git("add", "-A")
            git("commit", "-q", "-m", "v2")
            return git("rev-parse", "HEAD")

        def head(self):
            return git("rev-parse", "HEAD", cwd=target)

        def calls(self):
            return log.read_text().splitlines() if log.exists() else []

        def state(self):
            return json.loads((target / "maj/etat/etat.json").read_text())

        def version(self):
            p = target / "maj/etat/version"
            return p.read_text().strip() if p.exists() else None

        def journal(self):
            return (target / "maj/journal.log").read_text()

    lab = Lab()
    lab.target, lab.origin, lab.tmp, lab.git = target, origin, tmp_path, git
    return lab


def index(calls, text):
    return next(i for i, c in enumerate(calls) if text in c)


def test_a_successful_update_backs_up_first_then_builds_and_records_the_version(lab):
    old, new = lab.head(), lab.publish()
    r = lab.run("--run")
    assert r.returncode == 0, lab.journal()
    assert lab.head() == new and lab.version() == new
    assert lab.state()["etat"] == "reussie" and lab.state()["de"] == old and lab.state()["vers"] == new
    calls = lab.calls()
    assert index(calls, "admin_cli backup") < index(calls, "compose build") < index(calls, "compose up -d --wait")
    assert f"[{old[:7]}]" in calls[index(calls, "admin_cli backup")]                  # la sauvegarde est faite AVANT de changer le code
    [backup] = lab.backups.glob("kaji-*.db")
    assert backup.stat().st_mode & 0o077 == 0
    assert all("[docker-compose.yml]" in c for c in calls if "compose build" in c or "compose up" in c)


@pytest.mark.parametrize("why", ["env", "container"])
def test_the_https_file_is_never_forgotten(lab, why):
    lab.publish()
    if why == "env":
        (lab.target / ".env").write_text("KAJI_SECRET_KEY=x\nKAJI_TLS_SITE=192.168.1.214\n")
    r = lab.run("--run", **({"SHIM_TLS": "1"} if why == "container" or why == "env" else {}))
    assert r.returncode == 0, lab.journal()
    for command in ("compose build", "compose up -d --wait", "compose restart tls"):
        assert "[docker-compose.yml:docker-compose.tls.yml]" in lab.calls()[index(lab.calls(), command)]


def test_a_compose_file_setting_of_the_owner_is_left_alone(lab):
    lab.publish()
    assert lab.run("--run", COMPOSE_FILE="docker-compose.yml").returncode == 0
    assert "[docker-compose.yml]" in lab.calls()[index(lab.calls(), "compose build")]


def test_already_up_to_date_does_nothing_unless_forced(lab):
    lab.publish()
    assert lab.run("--run").returncode == 0
    before = len(lab.calls())
    assert lab.run("--run").returncode == 0
    assert lab.state()["etat"] == "a_jour"
    assert not [c for c in lab.calls()[before:] if "build" in c or "backup" in c or " up " in c]
    time.sleep(1.1)                                                                   # backup.sh refuse deux fichiers dans la même seconde
    r = lab.run("--run", "--force")
    assert r.returncode == 0, lab.journal() + r.stderr
    assert lab.state()["etat"] == "reussie" and any("compose build" in c for c in lab.calls()[before:])


def test_without_a_recorded_version_the_containers_are_rebuilt_even_if_git_is_current(lab):
    assert lab.run("--run").returncode == 0
    assert lab.state()["etat"] == "reussie" and any("compose build" in c for c in lab.calls())


@pytest.mark.parametrize("extra,text", [({"SHIM_BACKUP_FAIL": "1"}, "sauvegarde échouée"), ({"SHIM_BACKEND_DOWN": "1"}, "le backend ne répond pas"),
                                        ({"KAJI_MAJ_MIN_LIBRE_KO": "999999999999"}, "libres"), ({"SHIM_IMAGE": "ghcr.io/ek8oxilive/kaji-backend:latest"}, "images publiées")])
def test_a_refusal_changes_nothing(lab, extra, text):
    old = lab.head()
    lab.publish()
    r = lab.run("--run", **extra)
    assert r.returncode == 1 and text in lab.journal()
    assert lab.head() == old and lab.version() is None and lab.state()["etat"] == "echec"
    assert not [c for c in lab.calls() if "compose build" in c or "compose up" in c]


def test_local_changes_or_a_frozen_version_are_refused(lab):
    lab.publish()
    (lab.target / "docker-compose.yml").write_text("# modifié\n")
    assert lab.run("--run").returncode == 1 and "modifiés" in lab.journal()
    lab.git("checkout", "-q", "docker-compose.yml", cwd=lab.target)
    lab.git("checkout", "-q", "--detach", cwd=lab.target)
    assert lab.run("--run").returncode == 1 and "pas sur la branche main" in lab.journal()
    assert not [c for c in lab.calls() if "compose build" in c]


def test_a_failed_build_puts_the_code_back_and_never_restarts(lab):
    old = lab.head()
    lab.publish()
    r = lab.run("--run", SHIM_BUILD_FAIL="1")
    assert r.returncode == 1 and lab.head() == old and lab.state()["etat"] == "echec"
    assert not [c for c in lab.calls() if "compose up" in c]
    assert any(c.startswith("docker tag sha256:ancienne kaji-backend ") for c in lab.calls())


def test_a_new_version_that_does_not_answer_is_rolled_back(lab):
    old, new = lab.head(), lab.publish()
    r = lab.run("--run", SHIM_BAD=new)
    assert r.returncode == 1, lab.journal()
    assert lab.head() == old and lab.version() is None and lab.state()["etat"] == "annulee"
    calls = lab.calls()
    assert index(calls, "docker tag sha256:ancienne kaji-backend ") < index(calls, "compose up -d --no-build --force-recreate")
    assert not [c for c in calls if "compose stop" in c]                              # schéma inchangé : la base n'est pas touchée
    time.sleep(1.1)
    assert lab.run("--run").returncode == 0 and lab.head() == new                     # la suivante repart normalement


def test_the_database_is_restored_only_when_the_new_version_changed_the_schema(lab):
    old = lab.head()
    new = lab.publish(MIGRATIONS.replace("]\n", "    Migration(2, \"b\"),\n]\n"))
    r = lab.run("--run", SHIM_BAD=new)
    assert r.returncode == 1 and lab.state()["etat"] == "annulee", lab.journal()
    calls = lab.calls()
    restore = index(calls, "admin_cli restore")
    assert f"[{old[:7]}]" in calls[restore]                                           # restaurée par l'ANCIEN code
    assert index(calls, "docker tag sha256:ancienne") < restore


def test_a_rollback_that_also_fails_is_reported_as_broken(lab):
    old, new = lab.head(), lab.publish()
    lab.git("commit", "-q", "--allow-empty", "-m", "local", cwd=lab.target)
    lab.git("reset", "-q", "--hard", old, cwd=lab.target)
    broken = lab.tmp / "bin/docker"
    broken.write_text(broken.read_text().replace('[ "$head" != "${SHIM_BAD:-}" ] || exit 1', "exit 1"))
    assert lab.run("--run").returncode == 1
    assert lab.state()["etat"] == "casse" and "kaji-avant-maj-backend" in lab.journal()


def test_two_updates_cannot_run_together(lab):
    lab.publish()
    holder = subprocess.Popen(["flock", str(lab.target / "maj/verrou"), "sh", "-c", "echo pris; read x"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "pris"
        for mode in ("--run", "--force"):
            r = lab.run(mode)
            assert r.returncode == 1 and "déjà en cours" in r.stderr
        assert not lab.calls()
    finally:
        holder.communicate("\n")


def test_the_default_command_runs_detached_and_shows_the_log(lab):
    new = lab.publish()
    r = lab.run()
    assert r.returncode == 0, r.stderr
    assert "arrière-plan" in r.stdout and "Mise à jour réussie" in r.stdout and lab.version() == new
    assert "Mise à jour réussie" in lab.run("--log").stdout


def test_the_request_of_the_interface_is_removed_and_never_read(lab):
    lab.publish()
    canary = lab.tmp / "canari"
    request = lab.target / "maj/demande/demande"
    request.write_text(f"$(touch {canary}); --repo http://ailleurs\n")
    assert lab.run("--demande").returncode == 0
    assert not request.exists() and not canary.exists() and "ailleurs" not in "\n".join(lab.calls())
    victim = lab.tmp / "victime"
    victim.write_text("intact")
    request.symlink_to(victim)
    assert lab.run("--demande").returncode == 0
    assert victim.read_text() == "intact" and not request.is_symlink()


def test_install_creates_the_command_and_the_units_and_uninstall_removes_them(lab):
    r = lab.run("--install")
    assert r.returncode == 0, r.stderr
    command, units = lab.tmp / "kaji-maj", lab.tmp / "unites"
    assert os.access(command, os.X_OK) and f'KAJI_DIR_DEFAUT="{lab.target}"' in command.read_text()
    path, service = (units / "kaji-maj.path").read_text(), (units / "kaji-maj.service").read_text()
    assert f"PathExists={lab.target}/maj/demande/demande" in path and f"ExecStart={command} --demande" in service
    assert (lab.target / "maj/etat/service").exists() and (lab.target / "maj/demande").stat().st_mode & 0o777 == 0o700
    assert "systemctl enable --now kaji-maj.path" in lab.calls()
    new = lab.publish()
    env_run = subprocess.run([str(command), "--run"], capture_output=True, text=True, timeout=60, env={
        **os.environ, "PATH": f"{lab.tmp / 'bin'}:{os.environ['PATH']}", "SHIM_LOG": str(lab.tmp / "shim.log"), "HOME": str(lab.tmp / "home"),
        "KAJI_MAJ_PAUSE": "0", "KAJI_MAJ_MIN_LIBRE_KO": "1", "KAJI_MAJ_COMMANDE": str(command)})
    assert env_run.returncode == 0 and lab.version() == new, lab.journal()           # la copie installée retrouve le dossier toute seule
    assert lab.run("--uninstall").returncode == 0
    assert not command.exists() and not (units / "kaji-maj.path").exists() and not (lab.target / "maj/etat/service").exists()
    assert lab.git("status", "--porcelain", "--untracked-files=no", cwd=lab.target) == ""


def test_an_unknown_option_is_refused(lab):
    r = lab.run("--repo=ailleurs")
    assert r.returncode == 1 and "option inconnue" in r.stderr and not lab.calls()
