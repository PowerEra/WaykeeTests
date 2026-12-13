"""Bloque 6 de #308100: concurrencia (escrituras paralelas, idempotencia, bridges en paralelo, ciclo)."""
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from lib import env
from lib.client import Api

pytestmark = pytest.mark.concurrency
N = 10
# #308107 arregló el deadlock SQL 1205 de las escrituras concurrentes a una misma conversación
# (POST /messages, bridge-send, questions/ask). Un 500 aquí ya es regresión.


def test_parallel_posts_same_conversation(apis, reg):
    t = apis["user"].create_task(reg, "e2e conc posts")
    wk, tag = t["waykeeId"], uuid.uuid4().hex[:8]
    tok = env.secret(env.TOKEN_ENV["user"])

    def post(i):
        api = Api(tok, "user")  # una sesión HTTP por hilo
        r = api.post("/waykee/messages", json={"WaykeeId": wk, "Message": f"e2e conc {tag} #{i}",
                                               "UserId": env.USERS["user"]["id"]})
        return r.status_code, r.json().get("messageId")

    with ThreadPoolExecutor(N) as ex:
        res = list(ex.map(post, range(N)))
    assert all(code in (200, 201) for code, _ in res), res
    ids = [mid for _, mid in res]
    assert len(set(ids)) == len(ids) and min(ids) >= env.MIN_ID
    msgs = [m for m in apis["user"].messages(wk) if f"e2e conc {tag} #" in m["content"]]
    # todos están, sin duplicados ni fantasmas
    assert sorted(m["id"] for m in msgs) == sorted(ids)
    # El hilo va por hora de envío, con desempate por Id. La hora la pone el API al recibir; en paralelo
    # el Id lo da el orden en que cada escritor obtiene la conversación, así que no tienen por qué coincidir.
    keys = [(m["sent_date"], m["id"]) for m in msgs]
    assert keys == sorted(keys) or keys == sorted(keys, reverse=True), keys


def test_ask_with_same_client_key_is_idempotent(apis, reg):
    u = apis["user"]
    src = u.create_task(reg, "e2e conc ask src")
    dst = u.create_task(reg, "e2e conc ask dst", AssignedToId=env.USERS["user2"]["id"], ResponsibleId=env.USERS["user2"]["id"])
    body = {"SourceWaykeeId": src["waykeeId"], "TargetWaykeeId": dst["waykeeId"], "Text": "¿idempotente?",
            "ClientKey": f"e2e-{uuid.uuid4().hex}"}
    tok = env.secret(env.TOKEN_ENV["user"])
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(lambda _: Api(tok, "user").post("/waykee/questions/ask", json=body), range(4)))
    ok = [r for r in res if r.status_code in (200, 201)]
    assert len(ok) == len(res), [r.status_code for r in res]
    ids = {r.json().get("data", r.json())["id"] for r in ok}
    assert len(ids) == 1, f"la misma ClientKey creó varias preguntas: {ids}"
    # una sola pregunta abierta para esa llave; se retira al terminar
    ref = ok[0].json().get("data", ok[0].json())["shortRef"]
    assert u.post(f"/waykee/questions/{ref}/cancel").status_code == 200


def test_parallel_bridge_sends(apis, reg):
    u = apis["user"]
    a, b = u.create_task(reg, "e2e conc bridge A"), u.create_task(reg, "e2e conc bridge B")
    tag = uuid.uuid4().hex[:8]
    tok = env.secret(env.TOKEN_ENV["user"])

    def send(i):
        return Api(tok, "user").bridge_send(a["waykeeId"], b["waykeeId"], f"e2e conc br {tag} #{i}", Category="info")

    with ThreadPoolExecutor(5) as ex:
        res = list(ex.map(send, range(5)))
    origin = [m for m in u.messages(a["waykeeId"]) if f"e2e conc br {tag}" in m["content"]]
    mirror = [m for m in u.messages(b["waykeeId"]) if f"e2e conc br {tag}" in m["content"]]
    assert len(origin) == len(mirror), f"escritura a medias: {len(origin)} originales vs {len(mirror)} espejos"
    assert all(r.status_code == 201 for r in res), [(r.status_code, r.text[:120]) for r in res]
    bridge_ids = {r.json().get("data", r.json())["bridgeId"] for r in res}
    assert len(bridge_ids) == 1, f"bridges duplicados por carrera: {bridge_ids}"
    assert len(mirror) == 5


def test_parallel_bridge_sends_both_directions(apis, reg):
    """A->B y B->A a la vez: el bridge bloquea las dos conversaciones en el mismo orden (#308107)."""
    u = apis["user"]
    a, b = u.create_task(reg, "e2e conc bidir A"), u.create_task(reg, "e2e conc bidir B")
    assert u.bridge_send(a["waykeeId"], b["waykeeId"], "e2e bidir abre", Category="info").status_code == 201
    tag = uuid.uuid4().hex[:8]
    tok = env.secret(env.TOKEN_ENV["user"])
    pairs = [(a, b) if i % 2 == 0 else (b, a) for i in range(6)]

    def send(i):
        src, dst = pairs[i]
        return Api(tok, "user").bridge_send(src["waykeeId"], dst["waykeeId"], f"e2e bidir {tag} #{i}", Category="info")

    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(send, range(6)))
    assert all(r.status_code == 201 for r in res), [(r.status_code, r.text[:120]) for r in res]
    # cada envío deja su original y su espejo: 6 copias en cada lado
    in_a = [m for m in u.messages(a["waykeeId"]) if f"e2e bidir {tag}" in m["content"]]
    in_b = [m for m in u.messages(b["waykeeId"]) if f"e2e bidir {tag}" in m["content"]]
    assert len(in_a) == len(in_b) == 6, (len(in_a), len(in_b))


def test_bridge_cycle_rejected(apis, reg):
    u = apis["user"]
    a, b, c = (u.create_task(reg, f"e2e cycle {x}") for x in "ABC")
    assert u.bridge_send(a["waykeeId"], b["waykeeId"], "e2e ab", Category="info").status_code == 201
    assert u.bridge_send(b["waykeeId"], c["waykeeId"], "e2e bc", Category="info").status_code == 201
    r = u.bridge_send(c["waykeeId"], a["waykeeId"], "e2e ca", Category="info")
    assert r.status_code == 409, r.status_code
