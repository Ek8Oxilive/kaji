"""Machine en marche : une écriture se construit sur la configuration AVEC les changements en attente.

Constaté en réel (2026-11-30, VM jetable 117, hotplug désactivé) quand Kaji lisait `config?current=1` avant d'écrire : le second disque ajouté
remplaçait le premier (volume orphelin en « non utilisé »), la seconde carte réseau remplaçait la première, et une seconde modification d'options
effaçait la première. Le faux Proxmox reproduit la règle de Proxmox : `current=1` = configuration en cours, sinon changements en attente appliqués.
"""
from urllib.parse import parse_qs

import httpx
import pytest

from app.deps import get_client_factory
from app.main import app
from app.proxmox import ProxmoxClient

PWD = "un-mot-de-passe-solide"
BODY = {"name": "lab", "host": "10.0.0.5", "user": "kaji@pve", "token_id": "kaji", "token_secret": "s3cr3t-value-xyz"}


class Fake:
    """Machine EN MARCHE : tout `PUT config` reste en attente, la configuration en cours ne bouge pas."""

    def __init__(self, current: dict):
        self.current = {"digest": "d" * 40, **current}
        self.changes: dict[str, str] = {}
        self.deleted: set[str] = set()

    def merged(self) -> dict:
        return {k: v for k, v in {**self.current, **self.changes}.items() if k not in self.deleted}

    def handle(self, request: httpx.Request) -> httpx.Response:
        p = request.url.path.removeprefix("/api2/json")
        ok = lambda data: httpx.Response(200, json={"data": data})
        if request.method == "GET":
            if p.endswith("/config"):
                return ok(self.current if request.url.params.get("current") == "1" else self.merged())
            if p == "/nodes/enzo/storage":
                return ok([{"storage": "local", "active": 1}])
            if p == "/nodes/enzo/storage/local/content":
                return ok([{"volid": f"local:snippets/{n}.yaml", "size": 1} for n in ("user", "net")])
            if p == "/nodes/enzo/status":
                return ok({"cpuinfo": {"cpus": 4}})
            return httpx.Response(404, json={"data": None})
        body = {k: v[0] for k, v in parse_qs(request.content.decode(), keep_blank_values=True).items()}
        assert request.method == "PUT" and p.endswith("/config"), (request.method, p)
        body.pop("digest", None)
        for key in filter(None, body.pop("delete", "").split(",")):
            self.changes.pop(key, None)
            self.deleted.add(key)
        for key, value in body.items():
            self.deleted.discard(key)
            self.changes[key] = value
        return ok(None)


@pytest.fixture
def vm(client):
    def make(current: dict):
        fake = Fake(current)
        app.dependency_overrides[get_client_factory] = lambda: (lambda **kw: ProxmoxClient(**kw, transport=httpx.MockTransport(fake.handle)))
        client.post("/api/auth/setup", json={"username": "admin", "password": PWD})
        cid = client.post("/api/connections", json=BODY).json()["id"]

        def call(method: str, suffix: str, gtype: str = "qemu", expect: int | None = None, **kw):
            r = client.request(method, f"/api/connections/{cid}/guests/enzo/{gtype}/117{suffix}", **kw)
            assert (r.status_code == expect) if expect else r.status_code < 300, r.text
            return r

        return fake, call

    yield make
    app.dependency_overrides.clear()


VM = {"name": "essai", "scsihw": "virtio-scsi-single", "scsi0": "local-lvm:vm-117-disk-0,size=1G"}


def test_a_second_disk_does_not_take_the_slot_of_a_pending_one(vm):
    fake, call = vm(dict(VM))
    first = call("POST", "/disks", json={"storage": "local-lvm", "size_gb": 1, "bus": "scsi"}).json()["key"]
    second = call("POST", "/disks", json={"storage": "local-lvm", "size_gb": 2, "bus": "scsi"}).json()["key"]
    assert (first, second) == ("scsi1", "scsi2")
    assert fake.changes == {"scsi1": "local-lvm:1", "scsi2": "local-lvm:2"}


def test_a_reattached_disk_does_not_take_the_slot_of_a_pending_one(vm):
    fake, call = vm({**VM, "unused0": "local-lvm:vm-117-disk-1"})
    call("POST", "/disks", json={"storage": "local-lvm", "size_gb": 1, "bus": "scsi"})
    assert call("POST", "/disks/unused0/reattach", json={"bus": "scsi"}).json()["key"] == "scsi2"
    assert fake.changes["scsi1"] == "local-lvm:1"


def test_a_second_network_card_does_not_replace_a_pending_one(vm):
    fake, call = vm(dict(VM))
    call("POST", "/nets", json={"bridge": "vmbr0", "model": "virtio"})
    call("POST", "/nets", json={"bridge": "vmbr0", "model": "e1000"})
    assert fake.changes == {"net0": "virtio,bridge=vmbr0", "net1": "e1000,bridge=vmbr0"}


def test_a_pending_network_card_can_be_removed(vm):
    fake, call = vm(dict(VM))
    call("POST", "/nets", json={"bridge": "vmbr0", "model": "virtio"})
    call("DELETE", "/nets/net0?confirm=true")
    assert "net0" not in fake.merged()


def test_disk_options_keep_the_pending_options(vm):
    fake, call = vm(dict(VM))
    call("PATCH", "/disks/scsi0/options", json={"discard": "on", "mbps_rd": 50})
    call("PATCH", "/disks/scsi0/options", json={"ssd": True})
    assert fake.changes["scsi0"] == "local-lvm:vm-117-disk-0,size=1G,discard=on,mbps_rd=50,ssd=1"


def test_network_options_keep_the_pending_options(vm):
    fake, call = vm({**VM, "net0": "virtio=BC:24:11:00:00:01,bridge=vmbr0"})
    call("PATCH", "/nets/net0/options", json={"rate": 10})
    call("PATCH", "/nets/net0/options", json={"mtu": 1400})
    assert fake.changes["net0"] == "virtio=BC:24:11:00:00:01,bridge=vmbr0,rate=10,mtu=1400"


def test_editing_a_network_card_keeps_its_pending_changes(vm):
    fake, call = vm({**VM, "net0": "virtio=BC:24:11:00:00:01,bridge=vmbr0"})
    call("PATCH", "/config", json={"nets": {"net0": {"tag": 20}}})
    call("PATCH", "/config", json={"nets": {"net0": {"firewall": True}}})
    assert "tag=20" in fake.changes["net0"] and "firewall=1" in fake.changes["net0"]


def test_the_cloudinit_drive_does_not_take_a_pending_ide_slot(vm):
    fake, call = vm(dict(VM))
    fake.changes["ide2"] = "local:iso/a.iso,media=cdrom"
    assert call("POST", "/cloudinit/drive", json={"storage": "local-lvm"}).json()["key"] == "ide0"
    assert fake.changes["ide2"] == "local:iso/a.iso,media=cdrom"


def test_cloudinit_snippets_keep_the_pending_parts(vm):
    fake, call = vm(dict(VM))
    call("PATCH", "/cloudinit", json={"custom": {"user": "local:snippets/user.yaml"}})
    call("PATCH", "/cloudinit", json={"custom": {"network": "local:snippets/net.yaml"}})
    assert fake.changes["cicustom"] == "user=local:snippets/user.yaml,network=local:snippets/net.yaml"


def test_a_pending_efi_disk_is_not_replaced(vm):
    fake, call = vm(dict(VM))
    call("PATCH", "/devices", json={"efidisk": {"storage": "local-lvm"}})
    before = fake.changes["efidisk0"]
    call("PATCH", "/devices", expect=422, json={"efidisk": {"storage": "local-lvm"}})       # « ajouté seulement s'il est absent »
    assert fake.changes["efidisk0"] == before


def test_vm_startup_order_keeps_the_pending_delays(vm):
    fake, call = vm(dict(VM))
    call("PATCH", "/options", json={"startup": {"up": 30}})
    call("PATCH", "/options", json={"startup": {"order": 2}})
    assert fake.changes["startup"] == "order=2,up=30"


def test_lxc_features_keep_the_pending_ones(vm):
    fake, call = vm({"hostname": "ct"})
    call("PATCH", "/options", "lxc", json={"features": {"nesting": True}})
    call("PATCH", "/options", "lxc", json={"features": {"mount": ["nfs"]}})
    assert fake.changes["features"] == "nesting=1,mount=nfs"


def test_changing_the_cpu_type_keeps_the_flags_even_pending_ones(vm):
    fake, call = vm({**VM, "cpu": "x86-64-v2-AES"})
    call("PATCH", "/cpu-options", json={"flags": {"aes": "on"}, "confirm": True})
    call("PATCH", "/config", json={"cpu": "host"})
    assert fake.changes["cpu"] == "host,flags=+aes"
