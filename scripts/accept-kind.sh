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
jenkins_pid=
registry=""
cluster_created=false
db_created=false

teardown() {
    local result=$?
    trap - EXIT
    set +e
    if (( result != 0 )); then
        if [[ -f "$scratch/api.log" ]]; then cat "$scratch/api.log" >&2; fi
        # Jenkins stores build console output separately from its controller log.
        for log in "$scratch"/jenkins/jobs/preview-build/builds/*/log; do
            if [[ -f "$log" ]]; then
                printf '\nJenkins build console (%s)\n' "$(basename "$(dirname "$log")")" >&2
                tail -120 "$log" >&2
            fi
        done
        if $cluster_created; then
            kubectl --context "kind-$cluster" -n infrapilot-preview get all >&2
            kubectl --context "kind-$cluster" -n infrapilot-preview get events \
                --field-selector type=Warning --sort-by=.lastTimestamp >&2
        fi
    fi
    if [[ -n "$jenkins_pid" ]]; then kill "$jenkins_pid"; wait "$jenkins_pid"; fi
    if [[ -n "$registry" ]]; then
        if (( result != 0 )); then
            docker inspect --format '{{json .State}} {{json .NetworkSettings.Networks}}' "$registry" >&2
            docker logs --tail 50 "$registry" >&2
        fi
        docker rm -fv "$registry" >/dev/null
    fi
    if (( result != 0 )) && [[ -f "$scratch/jenkins.log" ]]; then tail -100 "$scratch/jenkins.log" >&2; fi
    if [[ -n "$api_pid" ]]; then kill "$api_pid"; wait "$api_pid"; fi
    if $cluster_created; then kind delete cluster --name "$cluster" --kubeconfig "$KUBECONFIG"; fi
    if $db_created; then docker rm -fv "$db" >/dev/null; fi
    rm -rf -- "$scratch"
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
if [[ ${1:-} == --jenkins ]]; then
    registry="infrapilot-registry-$token"
    source scripts/start-acceptance-jenkins.sh
    python scripts/check_jenkins_kind.py
elif [[ ${1:-} == --github-actions ]]; then
    python scripts/check_github_kind.py
else
    python scripts/check_preview.py
fi
