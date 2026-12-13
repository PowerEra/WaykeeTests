import functools
import os
import re
import subprocess
import sys

import pytest
import requests

sys.path.insert(0, os.path.dirname(__file__))

from lib import env  # noqa: E402
from lib.client import Api, Registry  # noqa: E402


def pytest_configure(config):
    for m in ("api", "web", "signalr", "isolation", "permissions", "concurrency", "failures"):
        config.addinivalue_line("markers", f"{m}: bloque {m} de #308100")
    config.addinivalue_line("markers", "destructive: reinicia units o simula base caída; requiere ventana de #308080")
    config.addinivalue_line("markers", "requires_llm: necesita turnos reales del worker E2E (llave Anthropic E2E)")
    config.addinivalue_line("markers", "host: necesita ssh earaiza@localhost en waykee2-api-vm")


def pytest_sessionstart(session):
    try:
        v = env.validate_target()
        for k in env.TOKEN_ENV.values():
            env.secret(k)
        for k in env.PASSWORD_ENV.values():
            env.secret(k)
    except env.TargetRejected as ex:
        pytest.exit(f"FAIL-CLOSED: {ex}", returncode=4)
    session.config._e2e_version = v


def pytest_report_header(config):
    return f"waykee-e2e: {env.base_url()}"


def pytest_collection_modifyitems(config, items):
    window = os.environ.get("WK_E2E_WINDOW") == "1"
    llm = os.environ.get("WK_E2E_LLM") == "1"
    for item in items:
        if "requires_llm" in item.keywords and not llm:
            item.add_marker(pytest.mark.skip(reason=(
                "requires_llm: el worker E2E no tiene credencial de Anthropic (llave E2E con tope pendiente "
                "de decisión de Enrique, #307894). No bloquea el verde.")))
        elif "destructive" in item.keywords and not window:
            item.add_marker(pytest.mark.skip(reason="destructive: corre solo con WK_E2E_WINDOW=1 dentro de la ventana asignada por #308080"))


@pytest.fixture(scope="session")
def apis():
    return {k: Api(env.secret(v), k) for k, v in env.TOKEN_ENV.items()}


@pytest.fixture(scope="session")
def version(pytestconfig):
    return pytestconfig._e2e_version


@pytest.fixture
def reg():
    r = Registry()
    yield r
    errors = r.cleanup()
    assert not errors, f"cleanup de fixtures falló: {errors}"


@pytest.fixture(scope="session")
def login_api():
    """Login real (POST /api/auth/login) de e2e.user; un solo login por sesión para no tocar el throttle."""
    r = requests.post(env.base_url() + "/api/auth/login",
                      json={"Username": env.USERS["user"]["username"], "Password": env.secret(env.PASSWORD_ENV["user"]),
                            "DeviceName": "waykee-e2e-suite"}, timeout=30)
    j = r.json()
    assert r.status_code == 200 and j.get("success") and j.get("token"), "login de e2e.user falló"
    api = Api(j["token"], "user-session")
    api.login_user = j.get("user")
    yield api
    api.post("/auth/logout")


@functools.lru_cache(maxsize=None)
def web_login(username_key):
    """Sesión del sitio con cookie (formulario /Security/Auth/Login, con antiforgery)."""
    s = requests.Session()
    page = s.get(env.base_url() + "/Security/Auth/Login", timeout=30)
    tok = re.search(r'name="__RequestVerificationToken" type="hidden" value="([^"]+)"', page.text)
    assert tok, "el login web no trae antiforgery"
    r = s.post(env.base_url() + "/Security/Auth/Login", data={
        "LoginViewModel.Username": env.USERS[username_key]["username"],
        "LoginViewModel.Password": env.secret(env.PASSWORD_ENV[username_key]),
        "LoginViewModel.ReturnUrl": "", "LoginViewModel.RememberMe": "false",
        "__RequestVerificationToken": tok.group(1)}, allow_redirects=False, timeout=30)
    assert r.status_code == 302 and "Login" not in r.headers.get("Location", ""), f"login web {r.status_code}"
    return s


@pytest.fixture(scope="session")
def web_admin():
    return web_login("admin")


def host(cmd, timeout=120):
    """Comando en waykee2-api-vm por ssh earaiza@localhost (el sandbox local es read-only y sin sudo)."""
    p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "earaiza@localhost", cmd],
                       capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


@pytest.fixture(scope="session")
def host_ok():
    rc, out, _ = host("sudo -n true && hostname")
    if rc != 0 or "waykee2-api-vm" not in out:
        pytest.fail("sin ssh/sudo a waykee2-api-vm: los casos de host no pueden correr")
    return True
