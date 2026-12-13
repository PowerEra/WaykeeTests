"""Bloque 2 de #308100: Web con Selenium (login, dashboard, chat, conversaciones, tareas y preguntas)."""
import uuid

import pytest
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from lib import env

pytestmark = pytest.mark.web
SERVER_ERROR_MARKS = ("An unhandled exception", "Error.\nAn error occurred", "HTTP Error 500", "502 Bad Gateway")


@pytest.fixture(scope="module")
def browser():
    opts = webdriver.ChromeOptions()
    for a in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--window-size=1400,1000"):
        opts.add_argument(a)
    d = webdriver.Chrome(options=opts)
    d.set_page_load_timeout(45)
    yield d
    d.quit()


def _login(d, key):
    d.delete_all_cookies()
    d.get(env.base_url() + "/Security/Auth/Login")
    d.find_element(By.ID, "LoginViewModel_Username").send_keys(env.USERS[key]["username"])
    d.find_element(By.ID, "LoginViewModel_Password").send_keys(env.secret(env.PASSWORD_ENV[key]))
    d.find_element(By.CSS_SELECTOR, "form button[type=submit]").click()
    WebDriverWait(d, 30).until(lambda x: "/Security/Auth/Login" not in x.current_url)


@pytest.fixture(scope="module")
def logged(browser):
    _login(browser, "user")
    return browser


def _page_ok(d, path):
    d.get(env.base_url() + path)
    WebDriverWait(d, 30).until(lambda x: x.execute_script("return document.readyState") == "complete")
    assert "/Security/Auth/Login" not in d.current_url, f"{path} mandó al login"
    src = d.page_source
    assert not any(m in src for m in SERVER_ERROR_MARKS), f"{path} con error de servidor"
    return src


def test_login_page_and_bad_password(browser):
    browser.delete_all_cookies()
    browser.get(env.base_url() + "/Security/Auth/Login")
    browser.find_element(By.ID, "LoginViewModel_Username").send_keys(f"e2e.nouser.{uuid.uuid4().hex[:6]}")
    browser.find_element(By.ID, "LoginViewModel_Password").send_keys("x")
    browser.find_element(By.CSS_SELECTOR, "form button[type=submit]").click()
    WebDriverWait(browser, 20).until(lambda x: x.execute_script("return document.readyState") == "complete")
    assert "/Security/Auth/Login" in browser.current_url


def test_dashboard_after_login(logged):
    _page_ok(logged, "/Dashboard")


def test_conversations_lists_fixture(logged, apis, reg):
    subject = f"e2e web conv {uuid.uuid4().hex[:8]}"
    apis["user"].create_task(reg, subject)
    _page_ok(logged, "/Waykee/Conversations")
    WebDriverWait(logged, 30).until(lambda x: subject in x.page_source)


def test_chat_shows_message_and_live_update(logged, apis, reg):
    t = apis["user"].create_task(reg, "e2e web chat", Description=f"inicial {uuid.uuid4().hex[:6]}")
    first = apis["user"].messages(t["waykeeId"])[0]["content"]
    _page_ok(logged, f"/Waykee/Chat/{t['waykeeId']}")
    WebDriverWait(logged, 30).until(lambda x: first in x.page_source)
    # Mensaje publicado por el API con la página abierta: llega en vivo por el relay API→Web.
    live = f"e2e en vivo {uuid.uuid4().hex[:8]}"
    r = apis["user"].post("/waykee/messages", json={"WaykeeId": t["waykeeId"], "Message": live,
                                                    "UserId": env.USERS["user"]["id"]})
    assert r.status_code in (200, 201)
    WebDriverWait(logged, 20).until(lambda x: live in x.page_source)


def test_chat_of_foreign_conversation_denied(browser, apis, reg):
    t = apis["user2"].create_task(reg, f"e2e ajena {uuid.uuid4().hex[:8]}", Description="secreto de user2")
    _login(browser, "user")
    browser.get(env.base_url() + f"/Waykee/Chat/{t['waykeeId']}")
    WebDriverWait(browser, 30).until(lambda x: x.execute_script("return document.readyState") == "complete")
    assert "secreto de user2" not in browser.page_source


def test_tasks_create_page(logged):
    _page_ok(logged, "/Tasks/Create")
    assert logged.find_elements(By.TAG_NAME, "form")


def test_questions_panel(logged):
    _page_ok(logged, "/Questions")
