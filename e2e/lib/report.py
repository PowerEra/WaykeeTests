"""Convierte el JUnit de una corrida a JSON y verifica que ningún reporte filtre credenciales.

Uso: report.py <junit.xml> <salida.json> <log>  — exit 5 si algún valor secreto aparece.
"""
import json
import os
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lib.env import all_secret_values  # noqa: E402


def main(junit, out_json, log):
    cases = []
    root = ET.parse(junit).getroot()
    for tc in root.iter("testcase"):
        status, detail = "passed", ""
        for tag in ("failure", "error", "skipped"):
            el = tc.find(tag)
            if el is not None:
                status = {"failure": "failed", "error": "error", "skipped": "skipped"}[tag]
                detail = (el.get("message") or "")[:500]
        cases.append({"id": f"{tc.get('classname')}::{tc.get('name')}", "status": status,
                      "time_s": float(tc.get("time") or 0), "detail": detail})
    summary = {s: sum(1 for c in cases if c["status"] == s) for s in ("passed", "failed", "error", "skipped")}
    with open(out_json, "w") as f:
        json.dump({"summary": summary, "cases": cases}, f, ensure_ascii=False, indent=1)
    leaked = []
    for path in (junit, out_json, log):
        text = open(path, encoding="utf-8", errors="replace").read()
        leaked += [path for v in all_secret_values() if len(v) >= 8 and v in text]
    if leaked:
        print(f"SECRETO EN REPORTE: {sorted(set(leaked))}", file=sys.stderr)
        return 5
    print(f"resumen: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
