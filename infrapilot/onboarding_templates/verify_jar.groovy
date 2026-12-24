        stage('Verify executable JAR') {
            steps {
                sh '''
                    set -eu
                    python3 - <<'PY_JAR'
from pathlib import Path
from zipfile import ZipFile

executables = []
for jar in sorted(Path("target").glob("*.jar")):
    with ZipFile(jar) as archive:
        if "META-INF/MANIFEST.MF" in archive.namelist():
            manifest = archive.read("META-INF/MANIFEST.MF")
            if b"Main-Class:" in manifest and b"Spring-Boot-Version:" in manifest:
                executables.append(jar)
if len(executables) != 1:
    raise SystemExit("Expected one executable Spring Boot JAR in target.")
Path(".infrapilot-release/jar").write_text(str(executables[0]), encoding="utf-8")
PY_JAR
                    port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
                    java -jar "$(cat .infrapilot-release/jar)" --server.address=127.0.0.1 --server.port="$port"                         > .infrapilot-release/app.log 2>&1 &
                    app_pid=$!
                    trap 'kill "$app_pid" 2>/dev/null || true; wait "$app_pid" 2>/dev/null || true' EXIT
                    for attempt in $(seq 1 30); do
                        if curl --noproxy '*' --fail --silent --max-time 2 "http://127.0.0.1:$port/actuator/health" > /dev/null; then
                            exit 0
                        fi
                        kill -0 "$app_pid" 2>/dev/null || break
                        sleep 1
                    done
                    echo 'The executable JAR did not pass its local health check.' >&2
                    exit 1
                '''
            }
        }
