#!/usr/bin/env bash
# Smoke-test every Bugle endpoint. Usage: ./test_endpoints.sh [base_url] [app_name]
BASE="${1:-http://localhost:8080}"
APP="${2:-231-stacker}"

check() {  # method path [json body]
  local method="$1" path="$2" body="$3" out code
  if [ -n "$body" ]; then
    out=$(curl -s -m 25 -w $'\n%{http_code}' -X "$method" "$BASE$path" -H 'Content-Type: application/json' -d "$body")
  else
    out=$(curl -s -m 25 -w $'\n%{http_code}' -X "$method" "$BASE$path")
  fi
  code="${out##*$'\n'}"
  printf '%-4s %-45s [%s]  %s\n' "$method" "$path" "$code" "$(echo "${out%$'\n'*}" | head -c 110)"
}

check GET  /
check GET  /api/health
check GET  /api/apps
check GET  "/api/traffic?minutes=60"
check GET  "/api/traffic/$APP?minutes=60"
check GET  "/api/logs/$APP"
check POST /api/hit '{"app":"'"$APP"'","method":"GET","path":"/login","status":200,"duration_ms":50}'
check GET  /api/hits
