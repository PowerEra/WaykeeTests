"""Cliente SignalR mínimo (protocolo JSON sobre WebSocket) para la suite E2E.

Sirve para el hub del API (/hubs/chat, Bearer) y el del sitio (/chathub, cookie de sesión).
El token viaja en el header Authorization del negotiate y en access_token del WebSocket,
igual que el cliente de navegador; nunca se imprime.
"""
import json
import threading
import time
from urllib.parse import quote

import requests
import websocket

RS = "\x1e"


class HubError(Exception):
    pass


class HubClient:
    def __init__(self, hub_url, token=None, cookies=None):
        self.hub_url = hub_url
        self.token = token
        self.cookies = cookies or {}
        self.events = []
        self.completions = {}
        self._cv = threading.Condition()
        self._inv = 0
        self.ws = None
        self.closed = False

    def __repr__(self):
        return f"HubClient({self.hub_url})"

    def _auth_headers(self):
        h = {}
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        return h

    def connect(self, timeout=15):
        r = requests.post(self.hub_url + "/negotiate?negotiateVersion=1", headers=self._auth_headers(),
                          cookies=self.cookies, timeout=timeout)
        if r.status_code != 200:
            raise HubError(f"negotiate {r.status_code}")
        conn_token = r.json().get("connectionToken") or r.json().get("connectionId")
        ws_url = self.hub_url.replace("https://", "wss://").replace("http://", "ws://") + "?id=" + quote(conn_token)
        if self.token:
            ws_url += "&access_token=" + quote(self.token)
        header = []
        if self.cookies:
            header.append("Cookie: " + "; ".join(f"{k}={v}" for k, v in self.cookies.items()))
        self.ws = websocket.create_connection(ws_url, header=header, timeout=timeout)
        self.ws.send(json.dumps({"protocol": "json", "version": 1}) + RS)
        hs = self.ws.recv()
        if json.loads(hs.split(RS)[0]).get("error"):
            raise HubError("handshake rechazado")
        self.ws.settimeout(1)
        threading.Thread(target=self._reader, daemon=True).start()
        return self

    def _reader(self):
        buf = ""
        while not self.closed:
            try:
                data = self.ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            except Exception:
                with self._cv:
                    self.closed = True
                    self._cv.notify_all()
                return
            buf += data if isinstance(data, str) else data.decode()
            while RS in buf:
                frame, buf = buf.split(RS, 1)
                if not frame:
                    continue
                msg = json.loads(frame)
                with self._cv:
                    if msg.get("type") == 1:
                        self.events.append((time.monotonic(), msg.get("target"), msg.get("arguments") or []))
                    elif msg.get("type") == 3:
                        self.completions[msg.get("invocationId")] = msg
                    elif msg.get("type") == 7:
                        self.closed = True
                    self._cv.notify_all()

    def invoke(self, target, *args, timeout=15):
        with self._cv:
            self._inv += 1
            inv = str(self._inv)
        try:
            self.ws.send(json.dumps({"type": 1, "invocationId": inv, "target": target, "arguments": list(args)}) + RS)
        except (websocket.WebSocketException, OSError) as ex:
            self.closed = True
            raise HubError(f"conexión cerrada por el servidor: {type(ex).__name__}") from ex
        deadline = time.monotonic() + timeout
        with self._cv:
            while inv not in self.completions:
                left = deadline - time.monotonic()
                if left <= 0 or self.closed:
                    raise HubError(f"{target}: sin completion")
                self._cv.wait(left)
            c = self.completions.pop(inv)
        if c.get("error"):
            raise HubError(f"{target}: {c['error']}")
        return c.get("result")

    def wait_event(self, target, predicate=lambda args: True, timeout=10):
        """Espera un evento `target` cuyo argumentos cumplan `predicate`. Devuelve (latencia_s, args) o None."""
        start = time.monotonic()
        deadline = start + timeout
        with self._cv:
            while True:
                for ts, t, a in self.events:
                    if t == target and predicate(a):
                        return ts - start, a
                left = deadline - time.monotonic()
                if left <= 0 or self.closed:
                    return None
                self._cv.wait(left)

    def close(self):
        self.closed = True
        try:
            self.ws.close()
        except Exception:
            pass


def payload_has_message(args, message_id=None, text=None):
    blob = json.dumps(args, ensure_ascii=False)
    if message_id is not None and str(message_id) in blob:
        return True
    return text is not None and text in blob
