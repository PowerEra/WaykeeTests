"""Configuración de la suite E2E y validación fail-closed del destino (#308101).

La suite solo corre contra la instancia waykee-e2e (base waykee_e2e). Cualquier otra URL,
o una instancia que no declare environment=Dev con el contentRoot de waykee-e2e, aborta la
corrida antes del primer caso. Las credenciales llegan por variables de entorno (las pone
run.sh con los marcadores del grupo 9); nunca se imprimen.
"""
import os

import requests

E2E_BASE = "https://waykee-e2e.dev.powerera.com"
E2E_CONTENT_ROOT = "/var/www/waykee-e2e/api"
# Hosts que la suite nunca toca como destino. Solo el bloque de aislamiento les manda
# peticiones de lectura con tokens E2E, para probar que los rechazan.
FOREIGN_HOSTS = {
    "prod": "https://app.waykee.com",
    "wk2dev": "https://wk2-dev.waykee.com",
}
FORBIDDEN_FRAGMENTS = ("app.waykee.com", "apiprod", "wk2-dev", "wk2srv", "waykee_dev", "ubuntu2", ":5000")

MIN_ID = 900000

USERS = {
    "admin": {"id": 900001, "username": "e2e.admin"},
    "user": {"id": 900002, "username": "e2e.user"},
    "user2": {"id": 900004, "username": "e2e.user2"},
    "bot1": {"id": 900011},
    "bot2": {"id": 900012},
    "bot3": {"id": 900013},
    "botdev": {"id": 900021},
    "botpm": {"id": 900022},
}
TOKEN_ENV = {k: f"WK_E2E_TOKEN_{k.upper()}" for k in USERS}
PASSWORD_ENV = {k: f"WK_E2E_PASS_{k.upper()}" for k in ("admin", "user", "user2")}


class TargetRejected(Exception):
    pass


def base_url() -> str:
    return os.environ.get("WK_E2E_BASE_URL", E2E_BASE).rstrip("/")


def validate_target() -> dict:
    """Falla cerrado si el destino no es exactamente la instancia E2E. Devuelve /version."""
    url = base_url()
    if url != E2E_BASE:
        raise TargetRejected(f"WK_E2E_BASE_URL debe ser exactamente {E2E_BASE}")
    if any(f in url for f in FORBIDDEN_FRAGMENTS):
        raise TargetRejected("la URL base menciona un destino prohibido")
    try:
        r = requests.get(f"{url}/api/waykee/version", timeout=15)
        v = r.json()
    except Exception as ex:  # sin /version no hay forma de saber dónde estamos
        raise TargetRejected(f"/api/waykee/version no respondió: {type(ex).__name__}")
    if v.get("environment") != "Dev":
        raise TargetRejected(f"environment={v.get('environment')!r}, se esperaba 'Dev'")
    if not str(v.get("contentRoot", "")).rstrip("/").startswith(E2E_CONTENT_ROOT):
        raise TargetRejected("contentRoot no es el de waykee-e2e (podría ser wk2-dev)")
    return v


def secret(env_name: str) -> str:
    val = os.environ.get(env_name, "")
    if not val or (val.startswith("{") and val.endswith("}")):
        raise TargetRejected(f"falta la credencial {env_name} (o el marcador no se resolvió)")
    return val


def all_secret_values() -> list:
    names = list(TOKEN_ENV.values()) + list(PASSWORD_ENV.values()) + ["WK_E2E_FOREIGN_TOKEN"]
    return [os.environ[n] for n in names if os.environ.get(n)]
