#!/usr/bin/env bash
# Corre la suite E2E (#308101) y deja reporte JUnit + JSON por corrida.
# Uso: WK_E2E_TOKEN_*=... WK_E2E_PASS_*=... [WK_E2E_WINDOW=1] e2e/run.sh <etiqueta> [args de pytest]
# Las credenciales entran por variables de entorno (marcadores del grupo 9 resueltos por el
# Bash Bridge en la línea de comando). Este script nunca las imprime y falla si alguna aparece
# en un reporte.
set -euo pipefail
cd "$(dirname "$0")"
label="${1:-run}"; shift || true
out="${WK_E2E_REPORT_DIR:-/tmp/waykee-e2e-reports}"
mkdir -p "$out"; chmod 700 "$out"
junit="$out/$label.junit.xml"; log="$out/$label.log"
set +e
python3 -m pytest --junitxml="$junit" -o junit_family=xunit2 "$@" 2>&1 | tee "$log"
rc=${PIPESTATUS[0]}
set -e
python3 lib/report.py "$junit" "$out/$label.json" "$log" || rc=5
exit "$rc"
