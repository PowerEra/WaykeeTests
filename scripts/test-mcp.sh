#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
# test-mcp.sh — Smoke-test suite for the Waykee MCP server
#
# Usage:
#   ./scripts/test-mcp.sh                               # prod
#   ./scripts/test-mcp.sh bot-111262.dev.powerera.com   # branch dev
#   ./scripts/test-mcp.sh localhost:5011                 # local
# ─────────────────────────────────────────────────────────────

HOST="${1:-apiprod.waykee.com}"
TOKEN="38a1d7aea3287e0926aff04fd158351eed2ab75b4e35a68ae484e26314eac2a8"

if [[ "$HOST" == localhost* || "$HOST" == 127.* ]]; then
  BASE="http://${HOST}"
else
  BASE="https://${HOST}"
fi

exec python3 - "$BASE" "$TOKEN" <<'PYEOF'
import sys, json, subprocess, re

BASE = sys.argv[1]
TOKEN = sys.argv[2]
MCP = f"{BASE}/mcp"

PASS = 0; FAIL = 0; FAILURES = []
SESSION = None

G = "\033[0;32m"; R = "\033[0;31m"; Y = "\033[0;33m"; C = "\033[0;36m"; X = "\033[0m"

def ok(name):
    global PASS; PASS += 1; print(f"  {G}✓{X} {name}")

def fail(name, reason=""):
    global FAIL; FAIL += 1; FAILURES.append(f"{name}: {reason}")
    print(f"  {R}✗{X} {name} — {reason}")

def section(name):
    print(f"\n{C}━━ {name}{X}")

def mcp_call(mid, method, params=None):
    """Send a JSON-RPC call to the MCP endpoint, return parsed JSON result."""
    global SESSION
    if params is None:
        params = {}
    body = json.dumps({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
    hdrs = [
        "-H", f"Authorization: Bearer {TOKEN}",
        "-H", "Content-Type: application/json",
        "-H", "Accept: application/json, text/event-stream",
    ]
    if SESSION:
        hdrs += ["-H", f"Mcp-Session-Id: {SESSION}"]

    try:
        r = subprocess.run(
            ["curl", "-sS", "-D", "/tmp/mcp_h", "--max-time", "30", "-X", "POST", MCP] + hdrs + ["-d", body],
            capture_output=True, text=True, timeout=35
        )
        raw = r.stdout
    except Exception as e:
        return {"__error": str(e)}

    # Capture session from headers
    if SESSION is None:
        try:
            with open("/tmp/mcp_h") as f:
                for line in f:
                    if "mcp-session-id" in line.lower():
                        SESSION = line.split(":", 1)[1].strip()
                        break
        except:
            pass

    # Parse SSE data: line
    for line in raw.split("\n"):
        if line.startswith("data:"):
            try:
                return json.loads(line[5:].strip())
            except:
                pass
    # Fallback: try raw JSON
    try:
        return json.loads(raw)
    except:
        return {"__error": f"unparseable: {raw[:200]}"}

def mcp_notify(method):
    """Send a notification (no id)."""
    body = json.dumps({"jsonrpc": "2.0", "method": method})
    hdrs = [
        "-H", f"Authorization: Bearer {TOKEN}",
        "-H", "Content-Type: application/json",
        "-H", "Accept: application/json, text/event-stream",
    ]
    if SESSION:
        hdrs += ["-H", f"Mcp-Session-Id: {SESSION}"]
    subprocess.run(
        ["curl", "-sS", "--max-time", "10", "-X", "POST", MCP] + hdrs + ["-d", body],
        capture_output=True, text=True, timeout=15
    )

def get(d, path):
    """Safely navigate a dict by dot-separated path."""
    keys = path.split(".")
    v = d
    for k in keys:
        if isinstance(v, list):
            v = v[int(k)]
        elif isinstance(v, dict):
            v = v.get(k)
        else:
            return None
    return v

def test_tool(name, args=None, check=None):
    """Call a tool and verify it returns status=success. Optionally run a check lambda."""
    r = mcp_call(test_tool.counter, "tools/call", {"name": name, "arguments": args or {}})
    test_tool.counter += 1

    # Check RPC-level error
    rpc_err = get(r, "error.message")
    if rpc_err:
        fail(name, f"RPC: {rpc_err}")
        return

    # Get tool text output
    text = get(r, "result.content.0.text")
    if not text:
        fail(name, "No tool output")
        return

    try:
        td = json.loads(text)
    except:
        fail(name, f"Bad JSON: {text[:100]}")
        return

    if td.get("status") != "success":
        fail(name, td.get("message", "unknown error"))
        return

    if check:
        try:
            if check(td):
                ok(name)
            else:
                fail(name, "Check returned False")
        except Exception as e:
            fail(name, f"Check error: {e}")
    else:
        ok(name)

test_tool.counter = 100

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
host = BASE.replace("https://", "").replace("http://", "")
print(f"\n{C}╔══════════════════════════════════════════════════╗{X}")
print(f"{C}║   Waykee MCP Smoke Tests                         ║{X}")
print(f"{C}║   Target: {host:<39s} ║{X}")
print(f"{C}╚══════════════════════════════════════════════════╝{X}")

# ── 1. CONNECTION & INITIALIZE ──
section("1. Connection & Initialize")

r = mcp_call(1, "initialize", {
    "protocolVersion": "2025-03-26",
    "capabilities": {},
    "clientInfo": {"name": "mcp-test", "version": "1.0"}
})

if SESSION:
    ok("Session ID obtained")
else:
    fail("Initialize", "No session ID returned")

si = get(r, "result.serverInfo.name")
if si == "Waykee":
    ok("Server name: Waykee")
else:
    fail("Server name", f"Expected 'Waykee', got '{si}'")

if get(r, "result.capabilities.tools"):
    ok("Capability: tools")
else:
    fail("Capability: tools", "missing")

if get(r, "result.capabilities.prompts"):
    ok("Capability: prompts")
else:
    fail("Capability: prompts", "missing")

instr = get(r, "result.instructions")
if instr and len(str(instr)) > 50:
    ok(f"ServerInstructions present ({len(str(instr))} chars)")
else:
    fail("ServerInstructions", "missing or too short")

mcp_notify("notifications/initialized")
ok("Initialized notification sent")

# ── 2. PROMPTS ──
section("2. Prompts")

r = mcp_call(2, "prompts/list", {})
prompts_list = get(r, "result.prompts") or []
prompt_names = [p.get("name") for p in prompts_list]
if "waykee-onboarding" in prompt_names:
    ok(f"prompts/list → waykee-onboarding found ({len(prompts_list)} prompts)")
else:
    fail("prompts/list", f"waykee-onboarding not in {prompt_names}")

r = mcp_call(3, "prompts/get", {"name": "waykee-onboarding"})
role = get(r, "result.messages.0.role")
content = get(r, "result.messages.0.content")
if isinstance(content, dict):
    text = content.get("text", "")
elif isinstance(content, str):
    text = content
else:
    text = ""

if role == "user" and "Onboarding" in text:
    ok("prompts/get waykee-onboarding (dynamic)")
    if "Your Identity" in text:
        ok("  → Contains user identity")
    else:
        fail("  → User identity", "missing")
    if "Dashboard" in text:
        ok("  → Contains dashboard")
    else:
        fail("  → Dashboard", "missing")
    if "Pending Tasks" in text:
        ok("  → Contains pending tasks")
    else:
        fail("  → Pending tasks", "missing")
    if "Registered Systems" in text:
        ok("  → Contains systems list")
    else:
        fail("  → Systems list", "missing")
else:
    fail("prompts/get waykee-onboarding", f"role={role}, content empty={not text}")

# ── 3. TOOLS LIST ──
section("3. Tools List")

r = mcp_call(4, "tools/list", {})
tools = get(r, "result.tools") or []
tc = len(tools)
if tc >= 23:
    ok(f"tools/list → {tc} tools registered")
else:
    fail("tools/list", f"Expected ≥23 tools, got {tc}")

tool_names = {t["name"] for t in tools}
for tn in ["RagSearch", "GetBotContext", "SearchTasks", "CreateTask",
           "GetDashboard", "SendMessage", "GetDbFullSchema"]:
    if tn in tool_names:
        ok(f"Tool exists: {tn}")
    else:
        fail(f"Tool exists: {tn}", "not found")

# ── 4. CATALOG TOOLS ──
section("4. Catalog Tools")

test_tool("GetUsers", check=lambda d: len(d["data"]) > 0)
test_tool("GetStatuses", check=lambda d: len(d["data"]) > 0)
test_tool("GetPriorities", check=lambda d: len(d["data"]) > 0)
test_tool("GetWaykeeTypes", check=lambda d: len(d["data"]) > 0)
test_tool("GetWaykeeTypes", {"isTaskType": True},
          check=lambda d: all(t["isTaskType"] for t in d["data"]))
test_tool("GetFolders")
test_tool("GetDashboard", check=lambda d: "totalTasks" in d["data"])

# ── 5. RAG TOOLS ──
section("5. RAG Tools")

test_tool("RagSearch", {"query": "MCP server", "topK": 3},
          check=lambda d: len(d["data"]) > 0)
test_tool("RagStatus", check=lambda d: "TotalEmbeddings" in d["data"])

# ── 6. TASK TOOLS ──
section("6. Task Tools")

test_tool("SearchTasks", {"pageSize": 5},
          check=lambda d: len(d["data"]["tasks"]) > 0)
test_tool("SearchTasks", {"statusId": 2, "pageSize": 3})
test_tool("GetTaskDetails", {"waykeeId": 111262},
          check=lambda d: "task" in d["data"])

# ── 7. DOCUMENTATION TOOLS ──
section("7. Documentation Tools")

test_tool("SearchDocumentation", {"searchText": "MCP", "pageSize": 3},
          check=lambda d: len(d["data"]) > 0)
test_tool("GetDocumentation", {"waykeeId": 110701},
          check=lambda d: d.get("data") is not None)
test_tool("GetBotContext", {"waykeeId": 110701},
          check=lambda d: "fullContext" in d["data"])
test_tool("GetRelations", {"waykeeId": 110701})

# ── 8. CONVERSATION TOOLS ──
section("8. Conversation Tools")

test_tool("GetConversations", {"days": 30},
          check=lambda d: "conversations" in d["data"])
test_tool("GetMessages", {"waykeeId": 111262},
          check=lambda d: "messages" in d["data"])

# ── 9. DB DOC TOOLS ──
section("9. Database Documentation Tools")

test_tool("GetDbCatalog", {"waykeeId": 110042},
          check=lambda d: d["data"]["catalogId"] == 2)
test_tool("GetDbTables", {"catalogId": 2},
          check=lambda d: d["count"] > 50)
test_tool("GetDbTableDetail", {"tableId": 135},
          check=lambda d: "columns" in d["data"])
test_tool("GetDbContext", {"waykeeId": 110701})
test_tool("GetDbFullSchema", {"catalogId": 2},
          check=lambda d: "content" in d["data"])

# ── 10. MODULE METADATA ──
section("10. Module Metadata Tools")

test_tool("GetModuleMetadata", {"waykeeId": 110390})

# ── 11. AUTH ERROR HANDLING ──
section("11. Auth Error Handling")

old_token = TOKEN
TOKEN = "invalid_token_12345"
SESSION = None  # new session needed

r = mcp_call(900, "initialize", {
    "protocolVersion": "2025-03-26",
    "capabilities": {},
    "clientInfo": {"name": "test-bad", "version": "1.0"}
})
mcp_notify("notifications/initialized")
r2 = mcp_call(901, "tools/call", {"name": "GetStatuses", "arguments": {}})

text2 = get(r2, "result.content.0.text") or "{}"
try:
    td2 = json.loads(text2)
    bad_status = td2.get("status", "")
except:
    bad_status = "error"  # RPC error is also acceptable

if bad_status == "error":
    ok("Bad token rejected correctly")
else:
    fail("Bad token", f"Expected error, got '{bad_status}'")

TOKEN = old_token
SESSION = None

# ━━ SUMMARY ━━
total = PASS + FAIL
print(f"\n{C}━━ Summary ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━{X}")
print(f"  {G}Passed:{X}  {PASS} / {total}")
if FAIL > 0:
    print(f"  {R}Failed:{X}  {FAIL} / {total}")
    print(f"\n{R}  Failed tests:{X}")
    for f in FAILURES:
        print(f"    {R}✗{X} {f}")
    print()
    sys.exit(1)
else:
    print(f"\n  {G}All tests passed.{X}\n")
    sys.exit(0)
PYEOF
