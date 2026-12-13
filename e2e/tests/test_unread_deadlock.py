"""#308125: deadlocks de no leídos en conversaciones de WhatsApp compartidas (prueba a nivel base).

Reproduce en paralelo lo que hacen /read (usp_wk2_UnreadMarkRead), el inbound de WhatsApp, las notas
directas, el SendMessageApi de la Web (EF), usp_wk2_MensajesCrear y el cambio de dueño o el accept de una
transferencia, sobre conversaciones compartidas (SharedUnread=1). Antes del arreglo salían cientos de 1205
(y 3616 dentro de los triggers) en 15 s: MarkRead tomaba la fila de no leídos del usuario y después las de
los demás asesores, y los escritores directos tomaban mensajes, dueño o canal antes que la conversación.
El arreglo (DB_waykee2 #141, waykeeapi #345, WaykeeWebSiteDotNet #229) fija un orden global: la fila de
wk2_waykees primero. Aquí los escritores usan el SQL del API ya arreglado (conversación primero).

Va directo a la base, no por HTTP, así que corre solo con WK_E2E_DB_CONC=1 y las credenciales de base en
WK_E2E_DB_USER / WK_E2E_DB_PASS. Falla cerrado: solo dbdev y solo la base waykee_e2e (o una desechable
wk_308125_*); nunca producción ni waykee_dev. Cada corrida crea su cuenta 'E2E-308125-<id>' y la borra al terminar,
aunque falle.
"""
import collections
import datetime
import os
import random
import threading
import time
import uuid

import pytest

pytestmark = [
    pytest.mark.concurrency,
    pytest.mark.skipif(os.environ.get("WK_E2E_DB_CONC") != "1", reason="prueba a nivel base: WK_E2E_DB_CONC=1"),
]
pyodbc = pytest.importorskip("pyodbc")

SERVER = "dbdev.powerera.com"
SECONDS = int(os.environ.get("WK_E2E_DB_CONC_SECS", "10"))
THREADS = int(os.environ.get("WK_E2E_DB_CONC_THREADS", "8"))
NCONV = 4
# Mismo fragmento que WaykeeAPI Helpers/ConversationLock.Sql y la Web (#308125).
LOCK = "IF EXISTS (SELECT 1 FROM dbo.wk2_waykees WITH (UPDLOCK, ROWLOCK) WHERE Id = ?) SET NOCOUNT ON;"
DEADLOCK_CODES = ("1205", "3616")
RUN_PREFIX = "E2E-308125-"   # cuenta y asuntos de cada corrida: E2E-308125-<8 hex>


def _db_name():
    name = os.environ.get("WK_E2E_DB_NAME", "waykee_e2e")
    if name != "waykee_e2e" and not name.startswith("wk_308125_"):
        pytest.exit(f"FAIL-CLOSED: base {name!r} no permitida (solo waykee_e2e o wk_308125_*)", returncode=4)
    return name


def _conn():
    user, pw = os.environ.get("WK_E2E_DB_USER", ""), os.environ.get("WK_E2E_DB_PASS", "")
    if not user or not pw or pw.startswith("{"):
        pytest.skip("faltan WK_E2E_DB_USER / WK_E2E_DB_PASS")
    c = pyodbc.connect("DRIVER={ODBC Driver 18 for SQL Server};SERVER=%s;DATABASE=%s;UID=%s;PWD=%s;"
                       "TrustServerCertificate=yes" % (SERVER, _db_name(), user, pw), autocommit=True, timeout=30)
    if c.execute("SELECT DB_NAME()").fetchval() != _db_name():
        pytest.exit("FAIL-CLOSED: la conexión no quedó en la base esperada", returncode=4)
    return c


@pytest.fixture(scope="module")
def world():
    """Crea una cuenta y NCONV conversaciones marcadas con el id de esta corrida y las borra al terminar,
    aunque la prueba falle. Remitentes solo de usuarios del seed (>= 900000) y sin valores en columnas de
    secreto (las tres son NOT NULL: van vacías), para que el verify de waykee_e2e siga en verde."""
    c = _conn()
    humans = [r[0] for r in c.execute(
        "SELECT TOP 3 user_id_int FROM up_users WHERE user_id_int >= 900000 AND IsRobot = 0 ORDER BY user_id_int")]
    bot = c.execute("SELECT TOP 1 user_id_int FROM up_users WHERE user_id_int >= 900000 AND IsRobot = 1 "
                    "ORDER BY user_id_int").fetchval()
    assert len(humans) == 3 and bot, "faltan usuarios sintéticos >= 900000"
    fixed = bool(c.execute("SELECT CASE WHEN OBJECT_DEFINITION(OBJECT_ID('dbo.usp_wk2_UnreadMarkRead')) "
                           "LIKE '%#308125%' THEN 1 ELSE 0 END").fetchval())
    run = f"{RUN_PREFIX}{uuid.uuid4().hex[:8]}"
    created = {"acc": None, "ws": []}
    try:
        org = c.execute("SELECT TOP 1 Id FROM wk2_organizations ORDER BY CASE WHEN Id >= 900000 THEN 0 ELSE 1 END, Id").fetchval()
        created["acc"] = c.execute("""SET NOCOUNT ON; INSERT INTO wk2_whatsapp_accounts (DisplayName, PhoneNumberId,
            OwnerUserId, SecretOwnerUserId, AccessTokenSecretName, AppSecretSecretName, VerifyTokenSecretName,
            DefaultOwnerUserId, CreatedById, OrganizationId, SharedUnread, IsActive) OUTPUT INSERTED.Id
            VALUES (?, ?, ?, ?, '', '', '', ?, ?, ?, 1, 0)""",
                                   run, run, humans[0], humans[0], bot, humans[0], org).fetchval()
        for i in range(NCONV):
            w = c.execute("SET NOCOUNT ON; INSERT INTO wk2_waykees (Subject, WaykeeTypeId, CreatedById) OUTPUT INSERTED.Id "
                          "VALUES (?, 30, ?)", f"{run} conv {i}", humans[0]).fetchval()
            created["ws"].append(w)
            c.execute("INSERT INTO wk2_whatsapp_conversations (WaykeeId, AccountId, ContactPhoneHash, ContactPhoneEnc, "
                      "MaskedPhone, IsTest) VALUES (?, ?, CAST(NEWID() AS varbinary(16)), 0x00, '+52***308125', 1)",
                      w, created["acc"])
            for u in humans + [bot]:
                c.execute("INSERT INTO wk2_conversation_subscribers (WaykeeId, UserId, IsSubscribed) VALUES (?, ?, 1)", w, u)
            c.execute("INSERT INTO wk2_conversation_ownership (WaykeeId, ActiveOwnerUserId) VALUES (?, ?)", w, humans[0])
            for _ in range(20):
                c.execute("INSERT INTO wk2_conversation_messages (WaykeeId, MessageText, SentDate, UserId, from_name, "
                          "MessageType) VALUES (?, 'hola', GETUTCDATE(), ?, 'cliente', 3)", w, bot)
        yield {"ws": created["ws"], "humans": humans, "bot": bot, "fixed": fixed, "run": run}
    finally:
        c.close()
        _teardown(created)


# Hijas antes que padres. Las filas de no leídos las crean los triggers de mensajes y suscriptores.
_TEARDOWN = [
    "DELETE FROM wk2_unread_summary WHERE WaykeeId IN ({ws})",
    "DELETE FROM wk2_conversation_messages WHERE WaykeeId IN ({ws})",
    "DELETE FROM wk2_conversation_subscribers WHERE WaykeeId IN ({ws})",
    "DELETE FROM wk2_conversation_ownership WHERE WaykeeId IN ({ws})",
    "DELETE FROM wk2_unread_summary WHERE WaykeeId IN ({ws})",
    "DELETE FROM wk2_whatsapp_conversations WHERE WaykeeId IN ({ws})",
    "DELETE FROM wk2_waykees WHERE Id IN ({ws})",
]


def _teardown(created):
    """Borra exactamente lo que creó esta corrida (ids capturados al insertarlos), en una transacción."""
    ws = [int(w) for w in created["ws"]]
    if not ws and not created["acc"]:
        return
    c = _conn()
    c.autocommit = False
    try:
        cur = c.cursor()
        if ws:
            ids = ",".join(str(w) for w in ws)
            for sql in _TEARDOWN:
                cur.execute(sql.format(ws=ids))
        if created["acc"]:
            cur.execute("DELETE FROM wk2_whatsapp_accounts WHERE Id = ? AND DisplayName LIKE ?",
                        created["acc"], RUN_PREFIX + "%")
            assert cur.rowcount == 1, f"teardown: la cuenta {created['acc']} no se borró"
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def _tx(c, fn):
    c.autocommit = False
    try:
        fn(c.cursor())
        c.commit()
    except Exception:
        try:
            c.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            c.autocommit = True
        except Exception:
            pass


def _ops(bot):
    def markread(c, w, u):      # POST /read
        cur = c.cursor()
        cur.execute("EXEC dbo.usp_wk2_UnreadMarkRead @UserId = ?, @WaykeeId = ?", u, w)
        cur.fetchall()

    def inbound(c, w, u):       # WhatsAppInboundProcessor: conversación, canal, mensaje, awaiting y touch
        def f(cur):
            cur.execute(LOCK, w)
            cur.execute("SELECT WaykeeId FROM wk2_whatsapp_conversations WITH (UPDLOCK, HOLDLOCK) WHERE WaykeeId = ?", w)
            cur.fetchall()
            cur.execute("INSERT INTO wk2_conversation_messages (WaykeeId, MessageText, SentDate, UserId, from_name, "
                        "MessageType) VALUES (?, 'msg cliente', GETUTCDATE(), ?, 'cliente', 3)", w, bot)
            cur.execute("EXEC dbo.usp_wk2_whatsapp_awaiting_refresh @WaykeeId = ?", w)
            cur.execute("UPDATE wk2_whatsapp_conversations SET LastInboundUtc = GETUTCDATE() WHERE WaykeeId = ?", w)
        _tx(c, f)

    def note(c, w, u):          # WhatsAppMessageWriter / TransferStore: nota directa
        def f(cur):
            cur.execute(LOCK, w)
            cur.execute("INSERT INTO wk2_conversation_messages (WaykeeId, MessageText, SentDate, UserId, MessageType, "
                        "Category) VALUES (?, 'nota', GETUTCDATE(), ?, 0, 'info')", w, bot)
        _tx(c, f)

    def efsend(c, w, u):        # Web SendMessageApi (EF)
        def f(cur):
            cur.execute(LOCK, w)
            cur.execute("INSERT INTO wk2_conversation_messages (WaykeeId, MessageText, SentDate, UserId, MessageType, "
                        "ContentFormat) VALUES (?, 'respuesta asesor', GETUTCDATE(), ?, 0, 0)", w, u)
            cur.execute("UPDATE wk2_waykees SET LastMessageDate = GETUTCDATE() WHERE Id = ?", w)
        _tx(c, f)

    def sp(c, w, u):            # API POST /messages
        c.cursor().execute("SET NOCOUNT ON; DECLARE @n int; EXEC dbo.usp_wk2_MensajesCrear @Mensaje = 'api', "
                           "@FechaEmision = ?, @Usuario_id = ?, @WaykeeId = ?, @Origen = 0, @Mensaje_Id_Temp = NULL, "
                           "@NewMessageId = @n OUTPUT", datetime.datetime.utcnow(), u, w)

    def owner(c, w, u):         # PUT owner / transfer accept
        def f(cur):
            cur.execute(LOCK, w)
            cur.execute("UPDATE wk2_conversation_ownership SET ActiveOwnerUserId = ? WHERE WaykeeId = ?", u, w)
        _tx(c, f)

    return locals()


SCENARIOS = {
    "read_only": ["markread"],
    "read_inbound": ["markread", "markread", "inbound"],
    "read_efsend": ["markread", "markread", "efsend"],
    "read_owner": ["markread", "owner", "inbound"],
    "writers": ["inbound", "note", "efsend", "sp"],
    "all": ["markread", "markread", "inbound", "note", "efsend", "sp", "owner"],
}


def _run(world, mix):
    ops, ok, errs = _ops(world["bot"]), collections.Counter(), collections.Counter()
    stop = time.time() + SECONDS

    def worker():
        c = _conn()
        while time.time() < stop:
            name, w, u = random.choice(mix), random.choice(world["ws"]), random.choice(world["humans"])
            try:
                ops[name](c, w, u)
                ok[name] += 1
            except pyodbc.Error as e:
                code = next((k for k in DEADLOCK_CODES if k in str(e)), "other")
                errs[(name, code)] += 1
                try:
                    c.close()
                except Exception:
                    pass
                c = _conn()
        c.close()

    ts = [threading.Thread(target=worker) for _ in range(THREADS)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return ok, errs


@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_no_deadlocks_in_shared_whatsapp_unread(world, scenario):
    ok, errs = _run(world, SCENARIOS[scenario])
    assert sum(ok.values()) > 0, "no corrió ninguna operación"
    if errs and not world["fixed"]:
        pytest.xfail(f"{dict(errs)}: la base no tiene la migración 20261213_308125 (DB_waykee2 #141)")
    assert not errs, f"{scenario}: {dict(errs)} en {SECONDS}s con {THREADS} hilos (ok={dict(ok)})"
