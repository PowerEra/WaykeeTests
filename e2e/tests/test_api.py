"""Bloque 1 de #308100: API (auth, tareas, mensajes, documentación, wake-ups, suscripciones)."""
import datetime as dt
import io
import uuid

import pytest
import requests

from lib import env

pytestmark = pytest.mark.api


def test_version_declares_e2e(version):
    assert version["environment"] == "Dev"
    assert version["contentRoot"].rstrip("/") == env.E2E_CONTENT_ROOT


def test_login_returns_session_token(login_api):
    who = login_api.get("/auth/whoami").json()["data"]
    assert who["userId"] == env.USERS["user"]["id"]
    assert who["isBot"] is False


def test_login_wrong_password_rejected():
    # Usuario inexistente: no consume intentos de una cuenta real (throttle de login).
    r = requests.post(env.base_url() + "/api/auth/login",
                      json={"Username": f"e2e.nouser.{uuid.uuid4().hex[:6]}", "Password": "x"}, timeout=30)
    assert r.status_code in (200, 401, 429)
    assert r.json().get("success") is False and not r.json().get("token")


def test_logout_revokes_session_token():
    r = requests.post(env.base_url() + "/api/auth/login", json={
        "Username": env.USERS["user2"]["username"], "Password": env.secret(env.PASSWORD_ENV["user2"]),
        "DeviceName": "waykee-e2e-logout"}, timeout=30)
    tok = r.json()["token"]
    h = {"Authorization": "Bearer " + tok}
    assert requests.get(env.base_url() + "/api/auth/whoami", headers=h, timeout=30).status_code == 200
    assert requests.post(env.base_url() + "/api/auth/logout", headers=h, timeout=30).status_code == 200
    assert requests.get(env.base_url() + "/api/auth/whoami", headers=h, timeout=30).status_code == 401


@pytest.mark.parametrize("bot", ["bot1", "bot2", "bot3", "botdev", "botpm"])
def test_bot_token_verify_and_whoami(apis, bot):
    api = apis[bot]
    assert api.post("/auth/bot-tokens/verify").status_code == 200
    who = api.get("/auth/whoami").json()["data"]
    assert who["userId"] == env.USERS[bot]["id"]
    assert who["isBot"] is True and who["ownerUserId"] == env.USERS["admin"]["id"]


def test_verify_rejects_user_and_garbage_tokens(apis):
    assert apis["user"].post("/auth/bot-tokens/verify").status_code == 404
    r = requests.get(env.base_url() + "/api/waykee/tasks/search",
                     headers={"Authorization": "Bearer " + uuid.uuid4().hex}, timeout=30)
    assert r.status_code == 401


def test_task_lifecycle_create_update_search(apis, reg):
    u = apis["user"]
    subject = f"e2e lifecycle {uuid.uuid4().hex[:8]}"
    t = u.create_task(reg, subject, Description="mensaje inicial")
    assert t["taskId"] >= env.MIN_ID and t["messageId"] >= env.MIN_ID
    task = u.get(f"/waykee/task/{t['taskId']}").json()["data"]["task"]
    assert task["subject"] == subject and task["assignedToId"] == env.USERS["user"]["id"]
    assert u.put(f"/waykee/tasks/{t['taskId']}", json={"StatusId": 2}).status_code == 200
    assert u.get(f"/waykee/task/{t['taskId']}").json()["data"]["task"]["statusId"] == 2
    found = u.get("/waykee/tasks/search", params={"searchText": subject}).json()["data"]["tasks"]
    assert [x["waykeeId"] for x in found] == [t["waykeeId"]]


def test_task_relation_parent_child(apis, reg):
    u = apis["user"]
    parent = u.create_task(reg, "e2e parent")
    child = u.create_task(reg, "e2e child", ParentId=parent["waykeeId"])
    assert child.get("relationId"), "ParentId no creó la relación"
    rel = u.get(f"/waykee/documentation/{parent['waykeeId']}/relations").json()["data"]
    assert child["waykeeId"] in [c["waykeeId"] for c in rel["children"]]


def test_deleted_fixture_leaves_search(apis, reg):
    u = apis["user"]
    subject = f"e2e delete {uuid.uuid4().hex[:8]}"
    t = u.create_task(reg, subject)
    assert u.delete(f"/waykee/tasks/{t['waykeeId']}").status_code == 200
    found = u.get("/waykee/tasks/search", params={"searchText": subject}).json()["data"]["tasks"]
    assert found == []


def test_simple_message_with_session_token(apis, login_api, reg):
    t = apis["user"].create_task(reg, "e2e simple")
    # SimpleMessage necesita un token de sesión ligado a un WaykeeId: sin él, 400.
    r = login_api.post("/waykee/messages/simple", json={"Message": "hola"})
    assert r.status_code == 400
    text = f"e2e legacy {uuid.uuid4().hex[:8]}"
    # Con token de usuario (no bot) el legacy exige UserId en el body.
    r = apis["user"].post("/waykee/messages", json={"WaykeeId": t["waykeeId"], "Message": text,
                                                    "UserId": env.USERS["user"]["id"]})
    assert r.status_code in (200, 201), r.text[:200]
    assert text in [m["content"] for m in apis["user"].messages(t["waykeeId"])]


def test_bridge_send_autocreates_and_mirrors(apis, reg):
    u = apis["user"]
    a, b = u.create_task(reg, "e2e bridge A"), u.create_task(reg, "e2e bridge B")
    text = f"e2e bridge {uuid.uuid4().hex[:8]}"
    r = u.bridge_send(a["waykeeId"], b["waykeeId"], text, Category="info", OneShot=True)
    assert r.status_code == 201, r.text[:300]
    d = r.json()["data"] if "data" in r.json() else r.json()
    assert d.get("bridgeAutoCreated") is True and d.get("bridgeClosed") is True
    assert any(text in m["content"] for m in u.messages(a["waykeeId"]))
    assert any(text in m["content"] and m.get("isBridged") for m in u.messages(b["waykeeId"]))


def test_bridge_send_requires_source_with_bot_token(apis, reg):
    t = apis["user"].create_task(reg, "e2e bridge nosource")
    r = apis["user"].post("/waykee/messages/bridge-send", json={"TargetWaykeeId": t["waykeeId"], "Message": "x"})
    assert r.status_code == 400 and "SourceWaykeeId" in r.text


def test_cross_session_question_ask_answer(apis, reg):
    u, u2 = apis["user"], apis["user2"]
    src = u.create_task(reg, "e2e ask src")
    dst = u.create_task(reg, "e2e ask dst", AssignedToId=env.USERS["user2"]["id"], ResponsibleId=env.USERS["user2"]["id"])
    r = u.post("/waykee/questions/ask", json={"SourceWaykeeId": src["waykeeId"], "TargetWaykeeId": dst["waykeeId"],
                                              "Text": "¿A o B?", "ClientKey": f"e2e-{uuid.uuid4().hex}"})
    assert r.status_code == 201, r.text[:300]
    q = r.json().get("data", r.json())
    ref = q["shortRef"]
    assert q["status"] == "open"
    # quien no es asignado de la sesión destino no puede contestar
    assert u.post(f"/waykee/questions/{ref}/answer", json={"Text": "yo"}).status_code in (403, 409, 400)
    r = u2.post(f"/waykee/questions/{ref}/answer", json={"Text": "B"})
    assert r.status_code == 200, r.text[:300]
    got = u.get(f"/waykee/questions/{ref}").json()["data"]["question"]
    assert got["status"] == "answered" and got["answerText"] == "B"
    assert got["answerMessageId"] >= env.MIN_ID


def test_upload_attachment(apis, reg):
    u = apis["user"]
    t = u.create_task(reg, "e2e upload")
    content = b"e2e,attachment\n1,2\n"
    r = u.post("/waykee/messages/upload", files={"file": ("e2e.csv", io.BytesIO(content), "text/csv")},
               data={"waykeeId": str(t["waykeeId"]), "messageContent": "adjunto e2e"})
    # Contrato (#308109): 200 con JSON plano {success, messageId, attachments[], attachmentId, downloadUrl, ...}, sin {status,data}.
    assert r.status_code == 200, r.text[:300]
    d = r.json()
    assert d["success"] is True and d["messageId"] >= env.MIN_ID
    assert [a["fileName"] for a in d["attachments"]] == ["e2e.csv"]
    files = u.get(f"/waykee/messages/{d['messageId']}/files").json()["data"]["files"]
    assert files[0]["fileSize"] == len(content)
    assert [f["fileName"] for f in files] == ["e2e.csv"]
    # un no suscrito no lista los adjuntos
    assert apis["user2"].get(f"/waykee/messages/{d['messageId']}/files").status_code in (403, 404)


def test_documentation_create_update(apis, reg):
    u = apis["user"]
    r = u.post("/waykee/documentation/create", json={
        "Subject": "e2e doc", "WaykeeTypeId": 7, "Content": "<h2>e2e</h2>", "BotContext": "e2e bc", "Version": "1.0"})
    assert r.status_code == 201, r.text[:300]
    wk = r.json()["data"]["waykeeId"]
    reg.add_waykee(u, wk)
    assert wk >= env.MIN_ID
    r = u.put(f"/waykee/documentation/{wk}", json={"Content": "<h2>e2e v2</h2>", "BotContext": "e2e bc v2",
                                                     "Version": "1.1", "ModifiedById": env.USERS["user"]["id"]})
    assert r.status_code == 200, r.text[:300]
    doc = u.get(f"/waykee/documentation/{wk}").json()["data"]["documentation"]
    assert doc["version"] == "1.1" and "v2" in doc["content"]


def test_wakeup_schedule_and_cancel(apis, reg):
    u = apis["user"]
    t = u.create_task(reg, "e2e wakeup")
    fire = (dt.datetime.utcnow() + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = u.post("/waykee/wakeups", json={"TargetWaykeeId": t["waykeeId"], "FireAt": fire, "Message": "e2e", "Note": "e2e"})
    assert r.status_code == 201, r.text[:300]
    wid = r.json()["data"]["id"]
    reg.add_wakeup(u, wid)
    assert u.get(f"/waykee/wakeups/{wid}").json()["data"]["status"] == 0
    assert u.delete(f"/waykee/wakeups/{wid}", params={"reason": "e2e"}).status_code == 200
    assert u.get(f"/waykee/wakeups/{wid}").json()["data"]["status"] == 2


def test_subscribe_and_unsubscribe(apis, reg):
    u, u2 = apis["user"], apis["user2"]
    t = u.create_task(reg, "e2e subs")
    wk = t["waykeeId"]
    assert u2.get(f"/waykee/conversations/{wk}/access").json()["data"]["has_access"] is False
    assert u.post(f"/waykee/{wk}/subscribers", json={"UserIds": [env.USERS["user2"]["id"]]}).status_code in (200, 201)
    assert u2.get(f"/waykee/conversations/{wk}/access").json()["data"]["has_access"] is True
    assert u2.get(f"/waykee/conversations/{wk}/messages").status_code == 200
    assert u.delete(f"/waykee/{wk}/subscribers/{env.USERS['user2']['id']}").status_code == 200
    assert u2.get(f"/waykee/conversations/{wk}/messages").status_code == 403
