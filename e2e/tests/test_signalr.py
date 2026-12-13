"""Bloque 3 de #308100: SignalR del API (/hubs/chat) y relay API→Web (/chathub) con el admin 900001."""
import uuid

import pytest
import requests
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


def _api_version():
    v = requests.get(env.base_url() + "/api/waykee/version", timeout=10).json().get("version", "0")
    return tuple(int(x) for x in v.split(".")[:3])


def test_hub_anonymous_negotiate_is_401():
    # Contrato (#308109, API 1.3.400+): sin token de usuario el negotiate responde 401 + WWW-Authenticate: Bearer.
    # Antes respondía 200 y OnConnectedAsync cortaba la conexión; en un API viejo se acepta ese comportamiento.
    r = requests.post(API_HUB + "/negotiate?negotiateVersion=1", timeout=10)
    if _api_version() >= (1, 3, 400):
        assert r.status_code == 401, r.text[:200]
        assert r.headers.get("WWW-Authenticate", "").startswith("Bearer")
        bad = requests.post(API_HUB + "/negotiate?negotiateVersion=1", headers={"Authorization": "Bearer e2e-basura"}, timeout=10)
        assert bad.status_code == 401 and 'error="invalid_token"' in bad.headers.get("WWW-Authenticate", "")
        return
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
