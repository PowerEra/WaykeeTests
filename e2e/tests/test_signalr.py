"""Bloque 3 de #308100: SignalR del API (/hubs/chat) y relay API→Web (/chathub) con el admin 900001."""
import uuid

import pytest
from conftest import web_login
from lib import env
from lib.signalr import HubClient, HubError, payload_has_message

pytestmark = pytest.mark.signalr
API_HUB = env.base_url() + "/hubs/chat"
WEB_HUB = env.base_url() + "/chathub"


def _post(api, wk, text):
    r = api.post("/waykee/messages", json={"WaykeeId": wk, "Message": text, "UserId": env.USERS[api.name]["id"]})
    assert r.status_code in (200, 201), r.text[:200]
    return r.json().get("messageId")


@pytest.fixture
def hubs():
    opened = []

    def open_(**kw):
        c = HubClient(**kw).connect()
        opened.append(c)
        return c
    yield open_
    for c in opened:
        c.close()


def test_hub_anonymous_connection_is_dropped():
    # El negotiate anónimo responde 200, pero el servidor cierra la conexión al conectar
    # (OnConnectedAsync exige identidad) y ningún método se puede invocar.
    c = HubClient(API_HUB).connect()
    try:
        with pytest.raises(HubError):
            c.invoke("JoinUserConversations", 0, timeout=5)
        assert c.closed
    finally:
        c.close()


def test_subscriber_receives_new_message(apis, reg, hubs):
    t = apis["user"].create_task(reg, "e2e sr sub")
    c = hubs(hub_url=API_HUB, token=env.secret(env.TOKEN_ENV["user"]))
    c.invoke("JoinUserConversations", 0)
    text = f"e2e sr {uuid.uuid4().hex[:8]}"
    _post(apis["user"], t["waykeeId"], text)
    got = c.wait_event("NewMessage", lambda a: payload_has_message(a, text=text) or
                       payload_has_message(a, message_id=None, text=str(t["waykeeId"])), timeout=10)
    assert got, "NewMessage no llegó al suscriptor"


def test_non_subscriber_gets_nothing(apis, reg, hubs):
    t = apis["user"].create_task(reg, "e2e sr nosub")
    spy = hubs(hub_url=API_HUB, token=env.secret(env.TOKEN_ENV["user2"]))
    spy.invoke("JoinUserConversations", env.USERS["user"]["id"])  # el userId del cliente se ignora
    probe = hubs(hub_url=API_HUB, token=env.secret(env.TOKEN_ENV["user"]))
    probe.invoke("JoinUserConversations", 0)
    text = f"e2e sr privado {uuid.uuid4().hex[:8]}"
    _post(apis["user"], t["waykeeId"], text)
    assert probe.wait_event("NewMessage", lambda a: True, timeout=10), "control: el suscriptor no recibió nada"
    assert spy.wait_event("NewMessage", lambda a: str(t["waykeeId"]) in str(a), timeout=3) is None


def test_relay_firehose_only_for_platform_admin(apis, reg, hubs):
    t = apis["user"].create_task(reg, "e2e sr relay")
    admin = hubs(hub_url=API_HUB, token=env.secret(env.TOKEN_ENV["admin"]))
    user2 = hubs(hub_url=API_HUB, token=env.secret(env.TOKEN_ENV["user2"]))
    admin.invoke("JoinConversationRelay")
    try:
        user2.invoke("JoinConversationRelay")
    except HubError:
        pass  # rechazo explícito también vale
    text = f"e2e sr firehose {uuid.uuid4().hex[:8]}"
    _post(apis["user"], t["waykeeId"], text)
    assert admin.wait_event("NewMessage", lambda a: str(t["waykeeId"]) in str(a), timeout=10), \
        "el relay de 900001 no recibió el evento"
    assert user2.wait_event("NewMessage", lambda a: str(t["waykeeId"]) in str(a), timeout=3) is None


def test_web_relay_delivers_api_message(apis, reg, hubs):
    """API publica → ApiHubRelay (900001) → /chathub del sitio → ApiNewMessage al navegador."""
    t = apis["user"].create_task(reg, "e2e sr web relay")
    s = web_login("user")
    c = hubs(hub_url=WEB_HUB, cookies=s.cookies.get_dict())
    c.invoke("JoinConversation", t["waykeeId"])
    text = f"e2e relay web {uuid.uuid4().hex[:8]}"
    _post(apis["user"], t["waykeeId"], text)
    got = c.wait_event("ApiNewMessage", lambda a: str(t["waykeeId"]) in str(a), timeout=10)
    assert got, "ApiNewMessage no llegó al cliente del sitio"
    assert got[0] < 5, f"latencia {got[0]:.2f}s"


def test_web_hub_join_foreign_conversation_gets_nothing(apis, reg, hubs):
    t = apis["user2"].create_task(reg, "e2e sr web ajena")
    s = web_login("user")
    c = hubs(hub_url=WEB_HUB, cookies=s.cookies.get_dict())
    try:
        c.invoke("JoinConversation", t["waykeeId"])
    except HubError:
        pass
    _post(apis["user2"], t["waykeeId"], f"e2e ajena {uuid.uuid4().hex[:6]}")
    assert c.wait_event("ApiNewMessage", lambda a: str(t["waykeeId"]) in str(a), timeout=4) is None
