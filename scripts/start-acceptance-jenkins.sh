# Sourced by accept-kind.sh, which owns teardown.
if [[ ! "${INFRAPILOT_ACCEPTANCE_COMMIT:-}" =~ ^[0-9a-f]{40}$ ]]; then
    echo "Provide the full 40-character dp-mywebapp commit SHA." >&2
    exit 1
fi
export INFRAPILOT_ACCEPTANCE_COMMIT
for tool in java keytool mvn curl git skopeo trivy; do command -v "$tool" >/dev/null; done
docker run -d --name "$registry" --network kind registry:2 >/dev/null
registry_ip=$(docker inspect --format '{{(index .NetworkSettings.Networks "kind").IPAddress}}' "$registry")
if [[ ! "$registry_ip" =~ ^[0-9]+(\.[0-9]+){3}$ ]]; then
    echo "No IPv4 address assigned to the registry on the kind network" >&2
    exit 1
fi
registry_address="$registry_ip:5000"
for ((attempt=0; attempt<15; attempt++)); do
    if curl -fsS --max-time 2 "http://$registry_address/v2/" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done
curl -fsS --max-time 2 "http://$registry_address/v2/" >/dev/null
for node in $(kind get nodes --name "$cluster"); do
    folder="/etc/containerd/certs.d/$registry_address"
    docker exec "$node" mkdir -p "$folder"
    printf '[host."http://%s"]\n' "$registry_address" | docker exec -i "$node" sh -c "cat > '$folder/hosts.toml'"
done
export INFRAPILOT_ACCEPTANCE_IMAGE="$registry_address/infrapilot/payments"
export INFRAPILOT_JENKINS_DP_IMAGE_REPOSITORY="$INFRAPILOT_ACCEPTANCE_IMAGE"
export INFRAPILOT_JENKINS_REPOSITORY=davidakud1-eng/dp-mywebapp
export INFRAPILOT_JENKINS_USER=infrapilot
export INFRAPILOT_JENKINS_JOB=preview-build
export INFRAPILOT_JENKINS_BUILD_SCRIPT="$PWD/scripts/jenkins-acceptance-build.sh"
export JENKINS_HOME="$scratch/jenkins"
mkdir -p "$JENKINS_HOME/init.groovy.d"
cp scripts/jenkins-acceptance-job.groovy "$JENKINS_HOME/init.groovy.d/acceptance.groovy"
port=$(python -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
export INFRAPILOT_JENKINS_URL="https://127.0.0.1:$port"
system_ca_bundle=${SSL_CERT_FILE:-/etc/ssl/certs/ca-certificates.crt}
export SSL_CERT_FILE="$scratch/acceptance-ca-bundle.pem"
keytool -genkeypair -alias jenkins -keyalg RSA -keysize 2048 -validity 2 \
    -dname CN=127.0.0.1 -ext SAN=IP:127.0.0.1 -storetype PKCS12 \
    -keystore "$scratch/jenkins.p12" -storepass acceptance -keypass acceptance >/dev/null
keytool -exportcert -rfc -alias jenkins -keystore "$scratch/jenkins.p12" \
    -storepass acceptance -file "$scratch/jenkins.pem" >/dev/null
cat "$system_ca_bundle" "$scratch/jenkins.pem" > "$SSL_CERT_FILE"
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
