"""Casos que necesitan turnos reales del worker E2E (LLM). Se saltan con razón explícita mientras
el worker E2E no tenga llave Anthropic propia con tope (decisión de Enrique, #307894)."""
import time
import uuid

import pytest

from lib import env

pytestmark = pytest.mark.requires_llm


def _wait_bot_reply(api, wk, bot_id, after_id, timeout=300):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for m in api.messages(wk):
            if m["senderId"] == bot_id and m["id"] > after_id:
                return m
        time.sleep(5)
    return None


def test_bot_replies_in_its_conversation(apis, reg):
    t = apis["admin"].create_task(reg, "e2e llm reply", AssignedToId=env.USERS["botdev"]["id"],
                                  Description="Responde solo con la palabra PONG.")
    assert _wait_bot_reply(apis["admin"], t["waykeeId"], env.USERS["botdev"]["id"], t["messageId"])


def test_parent_child_bridge_roundtrip(apis, reg):
    parent = apis["admin"].create_task(reg, "e2e llm parent", AssignedToId=env.USERS["botpm"]["id"])
    child = apis["botpm"].create_task(reg, "e2e llm child", AssignedToId=env.USERS["botdev"]["id"],
                                      ParentId=parent["waykeeId"], SourceWaykeeId=parent["waykeeId"],
                                      Description="Contesta por bridge-send al padre con la palabra LISTO.")
    assert _wait_bot_reply(apis["admin"], parent["waykeeId"], env.USERS["botdev"]["id"], child["messageId"])


def test_wakeup_wakes_the_bot(apis, reg):
    t = apis["admin"].create_task(reg, "e2e llm wake", AssignedToId=env.USERS["botdev"]["id"])
    r = apis["botdev"].post("/waykee/wakeups", json={"TargetWaykeeId": t["waykeeId"], "DelayMinutes": 1,
                                                     "Message": f"Responde PONG {uuid.uuid4().hex[:6]}"})
    assert r.status_code == 201
    reg.add_wakeup(apis["botdev"], r.json()["data"]["id"])
    assert _wait_bot_reply(apis["admin"], t["waykeeId"], env.USERS["botdev"]["id"], t["messageId"], timeout=420)
