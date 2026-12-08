# Sourced by accept-kind.sh, which owns teardown.
for tool in java keytool mvn curl git; do command -v "$tool" >/dev/null; done
docker run -d --name "$registry" -p 127.0.0.1::5000 registry:2 >/dev/null
registry_port=$(docker port "$registry" 5000/tcp | cut -d: -f2)
docker network connect kind "$registry"
for node in $(kind get nodes --name "$cluster"); do
    folder="/etc/containerd/certs.d/localhost:$registry_port"
    docker exec "$node" mkdir -p "$folder"
    printf '[host."http://%s:5000"]\n' "$registry" | docker exec -i "$node" sh -c "cat > '$folder/hosts.toml'"
done
export INFRAPILOT_ACCEPTANCE_IMAGE="localhost:$registry_port/infrapilot/payments"
export INFRAPILOT_ACCEPTANCE_COMMIT=d5737fe5fad5fcba563a0a655548977930af9bf5
export INFRAPILOT_JENKINS_REPOSITORY=davidakud1-eng/dp-mywebapp
export INFRAPILOT_JENKINS_USER=infrapilot
export INFRAPILOT_JENKINS_JOB=preview-build
export INFRAPILOT_JENKINS_BUILD_SCRIPT="$PWD/scripts/jenkins-acceptance-build.sh"
export JENKINS_HOME="$scratch/jenkins"
mkdir -p "$JENKINS_HOME/init.groovy.d"
cp scripts/jenkins-acceptance-job.groovy "$JENKINS_HOME/init.groovy.d/acceptance.groovy"
port=$(python -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
export INFRAPILOT_JENKINS_URL="https://127.0.0.1:$port"
export SSL_CERT_FILE="$scratch/jenkins.pem"
keytool -genkeypair -alias jenkins -keyalg RSA -keysize 2048 -validity 2 \
    -dname CN=127.0.0.1 -ext SAN=IP:127.0.0.1 -storetype PKCS12 \
    -keystore "$scratch/jenkins.p12" -storepass acceptance -keypass acceptance >/dev/null
keytool -exportcert -rfc -alias jenkins -keystore "$scratch/jenkins.p12" \
    -storepass acceptance -file "$SSL_CERT_FILE" >/dev/null
curl -fsSL --max-time 120 https://get.jenkins.io/war-stable/2.528.3/jenkins.war -o "$scratch/jenkins.war"
java -Djenkins.install.runSetupWizard=false -jar "$scratch/jenkins.war" \
    --httpPort=-1 --httpsPort="$port" --httpsListenAddress=127.0.0.1 \
    --httpsKeyStore="$scratch/jenkins.p12" --httpsKeyStorePassword=acceptance \
    >"$scratch/jenkins.log" 2>&1 &
jenkins_pid=$!
for ((i=0; i<90; i++)); do
    if [[ -s "$JENKINS_HOME/acceptance-token" ]]; then
        export INFRAPILOT_JENKINS_TOKEN
        INFRAPILOT_JENKINS_TOKEN=$(cat "$JENKINS_HOME/acceptance-token")
        if curl -fsS --max-time 3 --cacert "$SSL_CERT_FILE" \
            --user "$INFRAPILOT_JENKINS_USER:$INFRAPILOT_JENKINS_TOKEN" \
            "$INFRAPILOT_JENKINS_URL/job/preview-build/api/json" >/dev/null 2>&1; then
            return
        fi
    fi
    sleep 2
done
echo "Jenkins did not become ready" >&2
exit 1
