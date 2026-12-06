#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

for tool in docker kind kubectl helm python; do
    command -v "$tool" >/dev/null || { echo "Missing required tool: $tool" >&2; exit 1; }
done
docker info >/dev/null
python -c 'import fastapi, psycopg, uvicorn'

token=$(python -c 'from uuid import uuid4; print(uuid4().hex[:12])')
cluster="infrapilot-check-$token"
db="infrapilot-db-$token"
scratch=$(mktemp -d)
export KUBECONFIG="$scratch/kubeconfig"
api_pid=
cluster_created=false
db_created=false

teardown() {
    local result=$?
    trap - EXIT
    set +e
    if (( result != 0 )); then
        if [[ -f "$scratch/api.log" ]]; then cat "$scratch/api.log" >&2; fi
        if $cluster_created; then
            kubectl --context "kind-$cluster" -n infrapilot-preview get all >&2
        fi
    fi
    if [[ -n "$api_pid" ]]; then kill "$api_pid"; wait "$api_pid"; fi
    if $cluster_created; then kind delete cluster --name "$cluster" --kubeconfig "$KUBECONFIG"; fi
    if $db_created; then docker rm -fv "$db" >/dev/null; fi
    rm -f "$scratch/kubeconfig" "$scratch/api.log"
    rmdir "$scratch"
    exit "$result"
}
trap teardown EXIT

cluster_created=true
kind create cluster --name "$cluster" --kubeconfig "$KUBECONFIG" --wait 120s
docker run -d --name "$db" -p 127.0.0.1::5432 \
    -e POSTGRES_USER=infrapilot -e POSTGRES_PASSWORD=local-preview \
    -e POSTGRES_DB=infrapilot postgres:16 >/dev/null
db_created=true
db_address=$(docker port "$db" 5432/tcp)
export INFRAPILOT_DATABASE_URL="postgresql://infrapilot:local-preview@$db_address/infrapilot"
export INFRAPILOT_ACCEPTANCE_CONTEXT="kind-$cluster"
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"

api_port=$(python -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
export INFRAPILOT_API_URL="http://127.0.0.1:$api_port"
python -m uvicorn infrapilot.api:app --host 127.0.0.1 --port "$api_port" >"$scratch/api.log" 2>&1 &
api_pid=$!
python scripts/check_preview.py
