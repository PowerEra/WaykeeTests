"""Cliente HTTP del Waykee API para la suite E2E.

Cada fixture que crea un waykee lo registra en `Registry` y se borra al terminar el caso
(DELETE /api/waykee/tasks/{waykeeId}, soft-delete). Los wake-ups se cancelan igual.
Ningún método imprime headers ni cuerpos con credenciales.
"""
import threading
import uuid

import requests

from .env import MIN_ID, base_url


class Api:
    def __init__(self, token: str, name: str):
        self.name = name
        self.base = base_url() + "/api"
        self.s = requests.Session()
        self.s.headers["Authorization"] = "Bearer " + token

    def __repr__(self):  # nunca el token
        return f"Api({self.name})"

    def req(self, method, path, **kw):
        kw.setdefault("timeout", 30)
        return self.s.request(method, self.base + path, **kw)

    def get(self, path, **kw):
        return self.req("GET", path, **kw)

    def post(self, path, **kw):
        return self.req("POST", path, **kw)

    def put(self, path, **kw):
        return self.req("PUT", path, **kw)

    def delete(self, path, **kw):
        return self.req("DELETE", path, **kw)

    # --- helpers de dominio ---
    def create_task(self, registry, subject=None, **body):
        body.setdefault("Subject", subject or f"e2e {uuid.uuid4().hex[:8]}")
        body.setdefault("WaykeeTypeId", 2)
        r = self.post("/waykee/tasks/create", json=body)
        assert r.status_code == 201, f"tasks/create {r.status_code}: {r.text[:300]}"
        d = r.json()["data"]
        assert d["waykeeId"] >= MIN_ID, f"waykeeId {d['waykeeId']} < {MIN_ID}"
        registry.add_waykee(self, d["waykeeId"])
        return d

    def messages(self, waykee_id):
        r = self.get(f"/waykee/conversations/{waykee_id}/messages")
        assert r.status_code == 200, f"messages {r.status_code}"
        return r.json()["data"]["messages"]

    def bridge_send(self, src, dst, text, **extra):
        body = {"SourceWaykeeId": src, "TargetWaykeeId": dst, "Message": text}
        body.update(extra)
        return self.post("/waykee/messages/bridge-send", json=body)


class Registry:
    """Fixtures a borrar al final del caso, en orden inverso."""

    def __init__(self):
        self._items = []
        self._lock = threading.Lock()

    def add_waykee(self, api, waykee_id):
        with self._lock:
            self._items.append(("waykee", api, waykee_id))

    def add_wakeup(self, api, wakeup_id):
        with self._lock:
            self._items.append(("wakeup", api, wakeup_id))

    def add_session(self, api, _unused=None):
        with self._lock:
            self._items.append(("session", api, None))

    def cleanup(self):
        errors = []
        for kind, api, ident in reversed(self._items):
            try:
                if kind == "waykee":
                    r = api.delete(f"/waykee/tasks/{ident}")
                elif kind == "wakeup":
                    r = api.delete(f"/waykee/wakeups/{ident}", params={"reason": "e2e cleanup"})
                else:
                    r = api.post("/auth/logout")
                if r.status_code not in (200, 204, 404):
                    errors.append(f"{kind} {ident}: {r.status_code}")
            except requests.RequestException as ex:
                errors.append(f"{kind} {ident}: {type(ex).__name__}")
        self._items.clear()
        return errors
