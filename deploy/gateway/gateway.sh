#!/usr/bin/env bash
# Start/stop the local LiteLLM gateway.  Usage: gateway.sh start|stop|status|test [model]
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
PORT="${GATEWAY_PORT:-4000}"
KEY=sk-rca-local
LOG="$ROOT/.gateway.log"
PIDF="$ROOT/.gateway.pid"
BIN="$ROOT/.venv-gateway/bin/litellm"
URL="http://127.0.0.1:$PORT"

up() { curl -s -o /dev/null -m 2 "$URL/health/liveliness"; }

case "${1:-}" in
  start)
    if up; then echo "gateway already running on $URL"; exit 0; fi
    [[ -x "$BIN" ]] || { echo "gateway not installed: run make gateway-setup"; exit 1; }
    nohup "$BIN" --config "${GATEWAY_CONFIG:-$HERE/litellm_config.yaml}" --host 127.0.0.1 --port "$PORT" >"$LOG" 2>&1 &
    echo $! > "$PIDF"
    for _ in $(seq 1 60); do up && { echo "gateway up on $URL (log: $LOG)"; exit 0; }; sleep 1; done
    echo "gateway failed to start; last log lines:"; tail -20 "$LOG"; exit 1 ;;
  stop)
    [[ -f "$PIDF" ]] && kill "$(cat "$PIDF")" 2>/dev/null; rm -f "$PIDF"
    pkill -f "litellm --config .* --port $PORT" 2>/dev/null
    for _ in $(seq 1 10); do up || { echo "gateway stopped"; exit 0; }; sleep 1; done
    echo "gateway still responding on $URL"; exit 1 ;;
  status)
    up && echo "running on $URL" || { echo "not running"; exit 1; } ;;
  test)
    up || "$0" start || exit 1
    MODELS="${2:-gpt-oss-120b gpt-oss-20b nova-premier nova-pro nova-lite}"
    FAIL=1
    for m in $MODELS; do
      printf '%-14s ' "$m"
      R=$(curl -s -m 120 "$URL/v1/messages" -H "x-api-key: $KEY" -H "content-type: application/json" \
          -H "anthropic-version: 2023-06-01" \
          -d "{\"model\":\"$m\",\"max_tokens\":200,\"messages\":[{\"role\":\"user\",\"content\":\"Reply with the single word OK\"}]}")
      if echo "$R" | grep -q '"type":"message"'; then echo "OK"; FAIL=0
      else echo "FAIL $(echo "$R" | head -c 220)"; fi
    done
    [[ $FAIL -eq 0 ]] && echo "at least one model works: make run-gw MODEL=<name>" || echo "no model works (see errors above)"
    exit $FAIL ;;
  *) echo "usage: $0 start|stop|status|test [model]"; exit 2 ;;
esac
