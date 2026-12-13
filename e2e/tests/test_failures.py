"""Bloque 7 de #308100: fallos y recuperación. DESTRUCTIVO: solo dentro de la ventana de #308080.

Autorizado (P-AHKC): `systemctl restart` de waykeeapi-e2e, waykee-web-e2e y waykee-worker-e2e por
ssh earaiza@localhost, con carga ligera. Nunca otra unit (en particular, nunca waykeeapi-e2e-308074).
"Base caída / credencial mala" se prueba SOLO con waykee-e2e-guard sobre copias temporales de los
appsettings en /tmp (modo 600) que se borran en el mismo comando. La config real no se toca.
"""
import json
import shlex
import threading
import time
import uuid

import pytest
import requests

import conftest
from conftest import host
from lib import env
from lib.signalr import HubClient

pytestmark = [pytest.mark.failures, pytest.mark.destructive, pytest.mark.host]
UNITS = ("waykeeapi-e2e", "waykee-web-e2e", "waykee-worker-e2e")
RECOVERY_S = 60


def restart(unit):
    assert unit in UNITS, f"unit no autorizada por #308080: {unit}"
    t0 = time.time()
    rc, out, err = host(f"sudo -n systemctl restart {unit}", timeout=120)
    assert rc == 0, f"restart {unit} rc={rc}: {err[-300:]}"
    return t0


def wait_until(fn, timeout=RECOVERY_S, every=1.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        try:
            if fn():
                return time.monotonic() - t0
        except requests.RequestException:
            pass
        time.sleep(every)
    return None


def api_up():
    r = requests.get(env.base_url() + "/api/waykee/version", timeout=5)
    return r.status_code == 200 and r.json().get("environment", r.json().get("data", {}).get("environment")) == "Dev"


def web_up():
    return requests.get(env.base_url() + "/Security/Auth/Login", timeout=5).status_code == 200


def _post(api, wk, text):
    r = api.post("/waykee/messages", json={"WaykeeId": wk, "Message": text, "UserId": env.USERS[api.name]["id"]}, timeout=10)
    return r.json().get("messageId") if r.status_code in (200, 201) else None


def test_api_restart_under_load_recovers_without_losing_acked_writes(apis, reg):
    u = apis["user"]
    t = u.create_task(reg, "e2e fail api restart")
    tag, acked, stop = uuid.uuid4().hex[:8], [], threading.Event()

    def load():
        i = 0
        while not stop.is_set():
            i += 1
            try:
                mid = _post(u, t["waykeeId"], f"e2e load {tag} #{i}")
                if mid:
                    acked.append(mid)
            except requests.RequestException:
                pass  # no confirmado: no cuenta como pérdida
            time.sleep(0.5)

    th = threading.Thread(target=load, daemon=True)
    th.start()
    time.sleep(3)
    restart("waykeeapi-e2e")
    took = wait_until(api_up)
    time.sleep(3)
    stop.set()
    th.join(15)
    assert took is not None, f"el API no volvió en {RECOVERY_S}s"
    stored = {m["id"] for m in u.messages(t["waykeeId"]) if f"e2e load {tag}" in m["content"]}
    lost = set(acked) - stored
    assert acked and not lost, f"{len(lost)} escrituras confirmadas se perdieron"


def test_signalr_after_api_restart(apis, reg):
    """Clientes nuevos del hub del API reciben eventos, y el relay API→Web se reconecta solo."""
    u = apis["user"]
    t = u.create_task(reg, "e2e fail signalr")
    c = HubClient(env.base_url() + "/hubs/chat", token=env.secret(env.TOKEN_ENV["user"])).connect()
    try:
        c.invoke("JoinUserConversations", 0)
        _post(u, t["waykeeId"], f"e2e post-restart {uuid.uuid4().hex[:6]}")
        assert c.wait_event("NewMessage", lambda a: str(t["waykeeId"]) in str(a), timeout=10)
    finally:
        c.close()
    s = conftest.web_login("user")
    w = HubClient(env.base_url() + "/chathub", cookies=s.cookies.get_dict()).connect()
    try:
        w.invoke("JoinConversation", t["waykeeId"])

        def relayed():
            _post(u, t["waykeeId"], f"e2e relay retry {uuid.uuid4().hex[:6]}")
            return w.wait_event("ApiNewMessage", lambda a: str(t["waykeeId"]) in str(a), timeout=4) is not None
        assert wait_until(relayed, every=0) is not None, "el relay ApiHubRelay no se reconectó"
    finally:
        w.close()


def test_web_restart_recovers_login():
    restart("waykee-web-e2e")
    assert wait_until(web_up) is not None, f"el sitio no volvió en {RECOVERY_S}s"
    conftest.web_login.cache_clear()  # las cookies previas pueden no sobrevivir al reinicio
    assert conftest.web_login("user").get(env.base_url() + "/Dashboard", allow_redirects=False, timeout=30).status_code == 200


def test_worker_restart_reconnects_both_lanes():
    t0 = restart("waykee-worker-e2e")

    def lanes_up():
        rc, out, _ = host(f"sudo -n journalctl -u waykee-worker-e2e --since @{int(t0)} --no-pager -o cat")
        return all(f"Lane started for bot {b}" in out for b in (900021, 900022)) and out.count("Connected to " + env.E2E_BASE) >= 2
    assert wait_until(lanes_up, every=3) is not None, "el worker no levantó las dos lanes"
    rc, out, _ = host("systemctl is-active waykee-worker-e2e")
    assert out.strip() == "active"


# --- base caída / credencial mala: solo la guarda, sobre copias en /tmp -------------------------
FAKE_MARKER = "{" + "NoExisteMarcadorE2e" + "}"
MUTATIONS = {
    "db_host_prod": [r"(?i)(server|data source)=[^;]+", r"\1=dbprod.powerera.com"],
    "catalog_waykee_dev": [r"(?i)(database|initial catalog)=[^;]+", r"\1=waykee_dev"],
    "catalog_wrong": [r"(?i)(database|initial catalog)=[^;]+", r"\1=waykee_e2e_x"],
}
# El mutador corre en el host; recibe la ruta real, la copia mutada y (regex, reemplazo) o "mode644".
MUTATOR = ("import json,re,sys,os\n"
           "src,dst,kind=sys.argv[1],sys.argv[2],sys.argv[3]\n"
           "t=open(src).read()\n"
           "if kind=='env_prod':\n"
           "    c=json.loads(t); c.setdefault('Waykee',{})['Environment']='Production'; t=json.dumps(c)\n"
           "elif kind.startswith('marker:'):\n"
           "    c=json.loads(t); c['E2eProbe']=kind[7:]; t=json.dumps(c)\n"
           "elif kind not in ('control','mode644'):\n"
           "    p,r=json.loads(kind); t=re.sub(p,lambda m: m.expand(r),t)\n"
           "open(dst,'w').write(t); os.chmod(dst,0o644 if kind=='mode644' else 0o600)\n")


def _guard(component, kind):
    files = {"api": ["/var/www/waykee-e2e/api/appsettings.json"],
             "web": ["/var/www/waykee-e2e/web/appsettings.json", "/var/www/waykee-e2e/web/appsettings.Production.json"]}[component]
    arg = kind if kind in ("control", "mode644", "env_prod") or kind.startswith("marker:") else json.dumps(MUTATIONS[kind])
    steps = ["umask 077", "d=$(mktemp -d /tmp/wk-e2e-guard.XXXXXX)", f"printf '%s' {shlex.quote(MUTATOR)} > $d/m.py"]
    copies = []
    for i, f in enumerate(files):
        # se muta solo el archivo que manda (el último: en la Web, appsettings.Production.json gana)
        k = arg if i == len(files) - 1 else "control"
        steps.append(f"python3 $d/m.py {f} $d/{i}.json {shlex.quote(k)}")
        copies.append(f"$d/{i}.json")
    steps.append(f"/usr/local/bin/waykee-e2e-guard {component} {' '.join(copies)} >$d/out 2>&1; r=$?")
    steps.append("grep -v -i -E 'password|pwd=' $d/out; rm -rf $d; echo __rc=$r")
    rc, out, err = host("; ".join(steps), timeout=60)
    rcs = [ln for ln in out.splitlines() if ln.startswith("__rc=")]
    assert rcs, f"la guarda no corrió: {err[-300:]}"
    return int(rcs[-1][5:]), out


@pytest.mark.parametrize("component", ["api", "web"])
def test_guard_control_accepts_real_config(component):
    rc, out = _guard(component, "control")
    assert rc == 0, out[-400:]


@pytest.mark.parametrize("kind", sorted(MUTATIONS) + ["env_prod", "mode644", "marker:" + FAKE_MARKER])
@pytest.mark.parametrize("component", ["api", "web"])
def test_guard_rejects_bad_db_or_config(component, kind):
    if component == "web" and kind == "env_prod":
        pytest.skip("Waykee:Environment solo se valida en el appsettings del API")
    rc, out = _guard(component, kind)
    assert rc == 78, out[-400:]


@pytest.mark.xfail(strict=True, reason="hallazgo #308101: la guarda no valida la contraseña ni la conectividad "
                                       "(ni un marcador sin resolver dentro de la cadena); una credencial mala "
                                       "solo se detecta al arrancar el API")
@pytest.mark.parametrize("pwd", ["wrong", "marker"])
def test_guard_detects_bad_password(pwd):
    val = FAKE_MARKER if pwd == "marker" else "e2e-wrong-" + uuid.uuid4().hex[:8]
    MUTATIONS["password_bad"] = [r"(?i)(password|pwd)=[^;]+", r"\1=" + val]
    try:
        rc, _ = _guard("api", "password_bad")
    finally:
        MUTATIONS.pop("password_bad")
    assert rc == 78


def test_zz_final_state_healthy():
    """Estado de cierre que se confirma a #308080: tres units active, version Dev, login web 200."""
    rc, out, _ = host("systemctl is-active " + " ".join(UNITS))
    assert out.split() == ["active"] * 3, out
    assert api_up()
    assert web_up()
    rc, _, _ = host("ls /tmp/wk-e2e-guard.* 2>/dev/null")
    assert rc != 0, "quedaron copias temporales de appsettings en /tmp"
