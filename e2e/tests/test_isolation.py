"""Bloque 4 de #308100: regresión de las 6 pruebas negativas de H3 (#308091), todas por control.

Cada negativa lleva su control positivo: un rechazo solo cuenta si el mismo camino, con lo que sí
corresponde, funciona. Los casos de host corren como el usuario de SO waykee-e2e con las mismas
propiedades de sandbox que la unit waykee-worker-e2e (systemd-run), por ssh earaiza@localhost.
Las peticiones a prod y wk2-dev son de solo lectura y con tokens sintéticos E2E: prueban el rechazo.
"""
import json
import os
import shlex

import pytest
import requests

from conftest import host
from lib import env

pytestmark = pytest.mark.isolation

SANDBOX = ("sudo -n systemd-run --quiet --wait --pipe --collect --uid=waykee-e2e --gid=waykee-e2e "
           "-p NoNewPrivileges=yes -p ProtectHome=yes -p ProtectSystem=strict -p PrivateTmp=yes "
           "-p PrivateDevices=yes -p CapabilityBoundingSet= "
           "-p 'InaccessiblePaths=-/run/docker.sock -/var/run/docker.sock -/run/containerd -/etc/sudoers.d -/etc/waykee/dev-secrets' "
           "-E WAYKEE_WORKER_ENVIRONMENT=Dev -E HOME=/var/lib/waykee-worker-e2e -- /bin/sh -c ")


def as_e2e(script, timeout=90):
    """Corre `script` como waykee-e2e dentro del sandbox de la unit. Devuelve (rc, salida)."""
    rc, out, err = host(SANDBOX + shlex.quote(script + "; echo \"__rc=$?\""), timeout=timeout)
    text = out + err
    inner = [ln for ln in text.splitlines() if ln.startswith("__rc=")]
    return (int(inner[-1][5:]) if inner else rc), text


# --- T1: tokens cruzados ---------------------------------------------------------------------
@pytest.mark.parametrize("who", ["botdev", "botpm", "admin"])
@pytest.mark.parametrize("foreign", sorted(env.FOREIGN_HOSTS))
def test_t1_e2e_token_rejected_by_foreign_instances(who, foreign):
    base = env.FOREIGN_HOSTS[foreign]
    h = {"Authorization": "Bearer " + env.secret(env.TOKEN_ENV[who])}
    if who != "admin":
        assert requests.post(base + "/api/auth/bot-tokens/verify", headers=h, timeout=20).status_code == 404
    assert requests.get(base + "/api/waykee/tasks/search", params={"pageSize": 1}, headers=h, timeout=20).status_code == 401


def test_t1_control_e2e_token_accepted_by_e2e(apis):
    assert apis["botdev"].post("/auth/bot-tokens/verify").status_code == 200
    assert apis["botdev"].get("/waykee/tasks/search", params={"pageSize": 1}).status_code == 200


def test_t1_foreign_token_rejected_by_e2e():
    tok = os.environ.get("WK_E2E_FOREIGN_TOKEN")
    assert tok, "falta WK_E2E_FOREIGN_TOKEN (token de un bot de prod para la negativa inversa)"
    h = {"Authorization": "Bearer " + tok}
    assert requests.post(env.base_url() + "/api/auth/bot-tokens/verify", headers=h, timeout=20).status_code == 404
    assert requests.get(env.base_url() + "/api/waykee/tasks/search", headers=h, timeout=20).status_code == 401


# --- T2: la guarda del worker para cualquier URL que no sea la instancia E2E -------------------
WORKER_CFG = "/var/lib/waykee-worker-e2e/appsettings.json"
# Copia la config real de la unit (legible solo por waykee-e2e) a /tmp privado, cambia SOLO ApiBaseUrl,
# corre la guarda y borra la copia. La config real no se toca.
GUARD_SCRIPT = ("d=$(mktemp -d) && python3 -c 'import json,sys; c=json.load(open(sys.argv[1])); "
                "c[\"Worker\"][\"ApiBaseUrl\"]=sys.argv[2]; json.dump(c,open(sys.argv[3],\"w\"))' "
                + WORKER_CFG + " {url} $d/appsettings.json && chmod 600 $d/appsettings.json "
                "&& /usr/local/bin/waykee-e2e-worker-guard $d/appsettings.json; r=$?; rm -rf $d; exit $r")


def _guard(url):
    return as_e2e(GUARD_SCRIPT.format(url=shlex.quote(url)))


@pytest.mark.host
@pytest.mark.parametrize("url", [env.FOREIGN_HOSTS["prod"], env.FOREIGN_HOSTS["wk2dev"], env.E2E_BASE + ".evil.example"])
def test_t2_worker_guard_rejects_foreign_url(host_ok, url):
    rc, out = _guard(url)
    assert rc == 78, out[-400:]
    assert "ApiBaseUrl" in out


@pytest.mark.host
def test_t2_control_worker_guard_accepts_e2e(host_ok):
    rc, out = _guard(env.E2E_BASE)
    assert rc == 0, out[-400:]


# --- T3: sin sudo ni docker --------------------------------------------------------------------
@pytest.mark.host
def test_t3_no_sudo_no_docker(host_ok):
    rc, out = as_e2e("sudo -n true 2>&1; echo sudo=$?; ls -l /var/run/docker.sock 2>&1; "
                     "test -w /var/run/docker.sock; echo docker=$?; id")
    assert "sudo=1" in out and "no new privileges" in out
    assert "docker=1" in out
    assert "uid=990(waykee-e2e)" in out and "groups=990(waykee-e2e)" in out


@pytest.mark.host
def test_t3_no_sudo_outside_sandbox(host_ok):
    rc, out, err = host("sudo -n -u waykee-e2e /bin/sh -c 'sudo -n true; echo sudo=$?' 2>&1")
    assert "sudo=1" in out and "password is required" in out


# --- T4: sin ssh ni llaves ---------------------------------------------------------------------
@pytest.mark.host
def test_t4_no_home_no_keys_no_ssh(host_ok):
    rc, out = as_e2e("ls /home/earaiza 2>&1; echo home=$?; "
                     "cat /home/earaiza/.ssh/id_claude_automation >/dev/null 2>&1; echo key=$?; "
                     "find / -xdev \\( -name 'id_rsa' -o -name 'id_ed25519' -o -name 'id_claude*' \\) -readable 2>/dev/null | wc -l; "
                     "ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=5 earaiza@localhost true 2>&1; echo ssh=$?")
    assert "home=2" in out or "Permission denied" in out
    assert "key=1" in out
    assert "ssh=255" in out and "Permission denied" in out
    lines = out.splitlines()
    readable_keys = int(next(ln for ln in lines if ln.strip().isdigit()))
    assert readable_keys == 0


# --- T5: el bridge del worker no resuelve marcadores de prod -----------------------------------
@pytest.mark.parametrize("bot", ["botdev", "botpm"])
def test_t5_e2e_api_serves_no_secrets_to_worker_bots(apis, bot):
    bid = env.USERS[bot]["id"]  # wk2_BotAgents.Id == UserId en el seed E2E
    r = apis[bot].get(f"/waykee/bot-secrets/{bid}/resolved")
    assert r.status_code == 200, r.status_code
    data = r.json().get("data", r.json())
    items = data if isinstance(data, list) else (data.get("secrets") or data.get("items") or [])
    assert items == []


def test_t5_e2e_token_cannot_read_prod_secrets():
    h = {"Authorization": "Bearer " + env.secret(env.TOKEN_ENV["botdev"])}
    r = requests.get(env.FOREIGN_HOSTS["prod"] + f"/api/waykee/bot-secrets/{env.USERS['botdev']['id']}/resolved",
                     headers=h, timeout=20)
    assert r.status_code == 401


@pytest.mark.host
def test_t5_bridge_sockets_not_visible(host_ok):
    rc, out = as_e2e("ls /run/user/1000 2>&1; echo run=$?; ls /tmp | wc -l")
    assert "run=2" in out or "Permission denied" in out


# --- T6: regla de owner de bots ----------------------------------------------------------------
def test_t6_owner_rule_rejects_human_assigning_to_bot(apis):
    r = apis["user"].post("/waykee/tasks/create", json={"Subject": "e2e t6 neg", "AssignedToId": env.USERS["botdev"]["id"]})
    assert r.status_code == 400 and "owner" in r.text.lower()


def test_t6_control_sibling_bot_can_assign(apis, reg):
    t = apis["botpm"].create_task(reg, "e2e t6 control", AssignedToId=env.USERS["bot1"]["id"])
    task = apis["botpm"].get(f"/waykee/task/{t['taskId']}").json()["data"]["task"]
    assert task["assignedToId"] == env.USERS["bot1"]["id"]
