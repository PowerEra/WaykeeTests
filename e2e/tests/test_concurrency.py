"""Bloque 6 de #308100: concurrencia (escrituras paralelas, idempotencia, bridges en paralelo, ciclo)."""
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from lib import env
from lib.client import Api

pytestmark = pytest.mark.concurrency
N = 10
DEADLOCK_BUG = ("BUG #308101: escrituras concurrentes en la misma conversación (POST /messages, bridge-send, "
                "questions/ask) -> deadlock SQL 1205 en los triggers de wk2_conversation_messages, HTTP 500 sin "
                "reintento. Reportado al PM #307894; no se arregla aquí.")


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
    assert all(code in (200, 201, 500) for code, _ in res), res
    ids = [mid for code, mid in res if code in (200, 201)]
    assert len(set(ids)) == len(ids) and min(ids) >= env.MIN_ID
    msgs = [m for m in apis["user"].messages(wk) if f"e2e conc {tag} #" in m["content"]]
    # lo confirmado está, sin duplicados; un 500 no deja mensaje fantasma
    assert sorted(m["id"] for m in msgs) == sorted(ids)
    # el orden del hilo es consistente con los Ids (nada se reordena ni se duplica)
    order = [m["id"] for m in msgs]
    assert order == sorted(order) or order == sorted(order, reverse=True)
    if len(ids) < N:
        pytest.xfail(f"{N - len(ids)}/{N} con 500. " + DEADLOCK_BUG)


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
    assert ok and all(r.status_code in (200, 201, 500) for r in res), [r.status_code for r in res]
    ids = {r.json().get("data", r.json())["id"] for r in ok}
    assert len(ids) == 1, f"la misma ClientKey creó varias preguntas: {ids}"
    # una sola pregunta abierta para esa llave; se retira al terminar
    ref = ok[0].json().get("data", ok[0].json())["shortRef"]
    assert u.post(f"/waykee/questions/{ref}/cancel").status_code == 200
    if len(ok) < len(res):
        pytest.xfail(f"{len(res) - len(ok)}/{len(res)} con 500. " + DEADLOCK_BUG)


@pytest.mark.xfail(strict=False, reason=(
    "BUG #308101: bridge-send en paralelo sobre el mismo par -> deadlock SQL 1205 dentro de un trigger "
    "(3616), HTTP 500, y escritura a medias: el original queda en el origen sin su espejo en el destino. "
    "Reproduce con o sin bridge previo. No se arregla aquí; se reporta al PM #307894."), raises=AssertionError)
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


def test_bridge_cycle_rejected(apis, reg):
    u = apis["user"]
    a, b, c = (u.create_task(reg, f"e2e cycle {x}") for x in "ABC")
    assert u.bridge_send(a["waykeeId"], b["waykeeId"], "e2e ab", Category="info").status_code == 201
    assert u.bridge_send(b["waykeeId"], c["waykeeId"], "e2e bc", Category="info").status_code == 201
    r = u.bridge_send(c["waykeeId"], a["waykeeId"], "e2e ca", Category="info")
    assert r.status_code == 409, r.status_code
