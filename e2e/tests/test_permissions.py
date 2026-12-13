"""Bloque 5 de #308100: permisos (suscripción, owner de bots, not_subscriber, admin de plataforma)."""
import uuid

import pytest

from lib import env

pytestmark = pytest.mark.permissions


def test_no_subscription_is_403(apis, reg):
    t = apis["user"].create_task(reg, "e2e perm 403", Description="privado")
    u2 = apis["user2"]
    assert u2.get(f"/waykee/conversations/{t['waykeeId']}/messages").status_code == 403
    assert u2.put(f"/waykee/tasks/{t['taskId']}", json={"StatusId": 4}).status_code == 403
    r = u2.post("/waykee/messages", json={"WaykeeId": t["waykeeId"], "Message": "intruso", "UserId": env.USERS["user2"]["id"]})
    assert r.status_code == 403
    assert u2.delete(f"/waykee/tasks/{t['waykeeId']}").status_code in (403, 404)
    # control: el dueño sí lee y la tarea no cambió
    assert apis["user"].get(f"/waykee/task/{t['taskId']}").json()["data"]["task"]["statusId"] == 1


def test_bot_cannot_read_unrelated_conversation(apis, reg):
    t = apis["user"].create_task(reg, "e2e perm bot")
    assert apis["bot2"].get(f"/waykee/conversations/{t['waykeeId']}/messages").status_code == 403


@pytest.mark.parametrize("creator,bot,ok", [
    ("user2", "bot1", False),   # humano que no es owner
    ("admin", "bot1", True),    # el owner
    ("bot3", "bot2", True),     # bot del mismo owner
])
def test_bot_owner_rule(apis, reg, creator, bot, ok):
    body = {"Subject": f"e2e owner {uuid.uuid4().hex[:6]}", "AssignedToId": env.USERS[bot]["id"]}
    if ok:
        apis[creator].create_task(reg, **body)
    else:
        r = apis[creator].post("/waykee/tasks/create", json=body)
        assert r.status_code == 400 and "owner" in r.text.lower()


def test_question_to_non_subscriber_rejected(apis, reg):
    t = apis["user"].create_task(reg, "e2e perm not_subscriber")
    r = apis["user"].post("/waykee/messages", json={
        "WaykeeId": t["waykeeId"], "Message": "¿A o B?", "Category": "question",
        "QuestionTo": [env.USERS["user2"]["id"]], "UserId": env.USERS["user"]["id"]})
    assert r.status_code == 201
    q = r.json()["questions"]
    assert q["registered"] == []
    assert [x["reason"] for x in q["targetRejected"]] == ["not_subscriber"]


def test_question_to_subscriber_registered(apis, reg):
    t = apis["user"].create_task(reg, "e2e perm question ok")
    apis["user"].post(f"/waykee/{t['waykeeId']}/subscribers", json={"UserIds": [env.USERS["user2"]["id"]]})
    r = apis["user"].post("/waykee/messages", json={
        "WaykeeId": t["waykeeId"], "Message": "¿A o B?", "Category": "question",
        "QuestionTo": [env.USERS["user2"]["id"]], "UserId": env.USERS["user"]["id"]})
    assert r.status_code == 201
    assert len(r.json()["questions"]["registered"]) == 1


@pytest.mark.parametrize("who,code", [("admin", 200), ("user", 403), ("user2", 403), ("bot1", 403), ("botpm", 403)])
def test_platform_admin_endpoint_only_900001(apis, who, code):
    assert apis[who].get("/waykee/sqlconsole/admin/sources").status_code == code
