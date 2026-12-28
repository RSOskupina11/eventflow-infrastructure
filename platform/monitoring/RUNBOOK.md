# Manual monitoring runbook

Use Bash in a trusted workstation session with Java 21, Helm 4.3.0, kubectl,
OpenSSL, curl and jq. Keep this shell open for the variables below.
No local yq or promtool is needed. Use separate terminals for forwards.
Run blocks individually. **Stop on any error or unexpected result.** Never
apply the next stage on partial success. Review the current AKS context and
namespace before any write. Do not run unrelated bootstrap or outage drills.

## 1. Review and test locally

```bash
set -euo pipefail
umask 077
root="$HOME/faks/rso/projekt"
infra="$root/eventflow-infrastructure"
m="$infra/platform/monitoring"
ns=eventflow-monitoring
work=$(mktemp -d)
for repo in infrastructure user-service event-service guest-service invitation-service; do
  (cd "$root/eventflow-$repo" && git status --short && git diff --check && git diff && git diff --cached)
done
cd "$m"
find . -type f -print
jq -se 'length == 9 and (map(.uid) | unique | length) == 9' grafana/dashboards/*.json
```

Read all untracked files too. Use existing read-only PACKAGES_USER and
PACKAGES_TOKEN variables for GitHub Packages. Match each service workflow's
test dependencies, including isolated disposable PostgreSQL databases on
localhost:5433. Never use Azure databases, production JWT material or live
provider credentials. The invitation verification may require local containers.
Enter existing local database passwords at the prompts.

```bash
: "${PACKAGES_USER:?}" "${PACKAGES_TOKEN:?}"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$work/test.key"
openssl pkey -in "$work/test.key" -pubout -out "$work/test.pub"
for app in user event guest invitation; do
  (
    cd "$root/eventflow-$app-service"
    if [[ $app != invitation ]]; then
      export DB_URL="jdbc:postgresql://localhost:5433/${app}_db"
      export DB_USERNAME="${app}_app" API_DOCS_ENABLED=true
      if [[ $app == user ]]; then
        export DB_USERNAME=eventflow JWT_PRIVATE_KEY_PATH="$work/test.key" JWT_PUBLIC_KEY_PATH="$work/test.pub"
        export JWT_ISSUER=https://auth.dev.eventflow.example JWT_AUDIENCE=eventflow-api
      fi
      read -rsp "Local $app DB password: " DB_PASSWORD
      echo
      export DB_PASSWORD
    fi
    bash ./mvnw -s .mvn/github.xml --batch-mode clean verify
    for stage in dev prod; do
      target=eventflow
      if [[ $stage == prod ]]; then target=eventflow-prod; fi
      helm lint ./helm -f "helm/values-$stage.yaml"
      helm template "$app-service" ./helm -n "$target" -f "helm/values-$stage.yaml" > "$work/$app-$stage.yaml"
    done
  )
done
```

Review both renders per app. Confirm only the original HTTP Service port,
unchanged /livez and /readyz probes, priorities, replicas and resource settings.
Check the additional management container port, Secret volume and SSL settings.
Check any existing internal consumers of the former main-port Actuator paths.

## 2. Render before installing

```bash
cd "$m"
kubectl config current-context
helm version
kubectl get nodes
kubectl describe nodes
kubectl top nodes
kubectl get storageclass managed-csi
helm list -A
for chart in prometheus grafana; do
  helm pull "$chart" --repo "https://$chart-community.github.io/helm-charts" \
    --version "$(cat "$chart/version.txt")" --untar --untardir "$work"
  helm show chart "$work/$chart"
  helm lint "$work/$chart" -f "$chart/values.yaml"
  helm template "$chart" "$work/$chart" -n "$ns" -f "$chart/values.yaml" > "$work/$chart.yaml"
done
helm template prometheus "$work/prometheus" -n "$ns" -f prometheus/values.yaml \
  -f prometheus/cadvisor.yaml > "$work/optional.yaml"
for variant in prometheus optional; do
  kubectl create --dry-run=client -f "$work/$variant.yaml" -o json |
    jq -ers 'map(if .kind=="List" then .items[] else . end) |
      .[] | select(.kind=="ConfigMap" and .data."prometheus.yml") |
      .data | [.["web.yml"],.["prometheus.yml"],.["alerting_rules.yml"]] |
      select(all(.[]; type=="string" and length>0)) | .[]'
done
grep -nE 'tcpSocket|web.config.file|auto-reload|enable-lifecycle|secretName:|serviceAccountName:' "$work/prometheus.yaml"
grep -nE 'grafana-prometheus-tls|PROM_|prometheus-server|grafana-admin' "$work/grafana.yaml"
```

Read both complete renders. Require TCP readiness and liveness, no unauthenticated
HTTP probes, no enable-lifecycle flag, config.auto-reload, web.config.file,
two Prometheus Secret mounts, Grafana environment placeholders, only ClusterIP
Services and no collector Secret RBAC. Expect one job per source, no default
self-scrape, no cadvisor in base and no broad Kubernetes scraping. Check disk
capacity and scheduling headroom. These checks do not parse PromQL.
Use the bundled promtool after install below. For an optional pre-install
syntax check on a workstation that already has promtool 3.17.0:

```bash
kubectl create --dry-run=client -f "$work/prometheus.yaml" -o json |
  jq -es 'map(if .kind=="List" then .items[] else . end) |
    .[] | select(.kind=="ConfigMap" and .data."prometheus.yml") | .data' > "$work/config.json"
jq -er '.["prometheus.yml"]' "$work/config.json" > "$work/prometheus.yml"
jq -er '.["alerting_rules.yml"]' "$work/config.json" > "$work/rules.yml"
promtool check config --syntax-only "$work/prometheus.yml"
promtool check rules "$work/rules.yml"
```
No cluster network policy is assumed.

## 3. Prepare trust and Secrets

For a fresh trust domain, use the following signing block offline. Keep the CA
keys encrypted and backed up off-cluster. Never copy them into Kubernetes.
If the previous PKI exists, reuse it, skip CA creation and issue only missing
leaves. Use the same public CA files and leaf filenames on the deployment
workstation. No extra CA is needed.

```bash
umask 077
pki="$HOME/.eventflow-monitoring-pki"
mkdir -p -m 700 "$pki"
for ca in server client; do
  if [[ ! -e "$pki/$ca-ca.key" && ! -e "$pki/$ca-ca.crt" ]]; then
    openssl req -x509 -newkey rsa:3072 -days 1825 -sha256 -subj "/CN=EventFlow metrics $ca CA" \
      -addext "basicConstraints=critical,CA:TRUE,pathlen:0" -addext "keyUsage=critical,keyCertSign,cRLSign" \
      -keyout "$pki/$ca-ca.key" -out "$pki/$ca-ca.crt"
  fi
  test -s "$pki/$ca-ca.key"
  test -s "$pki/$ca-ca.crt"
done
issue_leaf() {
  local name=$1 ca=$2 role=$3 dns=$4
  if [[ ! -e "$pki/$name.key" && ! -e "$pki/$name.crt" ]]; then
    openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$name" \
      -keyout "$pki/$name.key" -out "$pki/$name.csr"
    printf 'basicConstraints=critical,CA:FALSE\nextendedKeyUsage=%sAuth\nsubjectAltName=DNS:%s\n' \
      "$role" "$dns" > "$pki/$name.ext"
    openssl x509 -req -in "$pki/$name.csr" -CA "$pki/$ca-ca.crt" -CAkey "$pki/$ca-ca.key" \
      -CAcreateserial -days 365 -sha256 -extfile "$pki/$name.ext" -out "$pki/$name.crt"
  fi
  test -s "$pki/$name.key"
  openssl verify -purpose "ssl$role" -CAfile "$pki/$ca-ca.crt" "$pki/$name.crt"
  if [[ $name != prometheus ]]; then
    openssl verify -verify_hostname "$dns" -CAfile "$pki/$ca-ca.crt" "$pki/$name.crt"
  fi
}
issue_leaf eventflow server server metrics.eventflow.internal
issue_leaf eventflow-prod server server metrics.eventflow.internal
issue_leaf prometheus client client prometheus.eventflow-monitoring.svc
issue_leaf prometheus-web server server prometheus-server
issue_leaf grafana server client grafana.eventflow-monitoring.svc
```

Run the following on the deployment workstation for a new installation.
If a namespace or Secret already exists, confirm ownership, key names and
matching trust before skipping the corresponding create. Never overwrite
existing credentials during routine upgrades.

```bash
pki="$HOME/.eventflow-monitoring-pki"
kubectl create namespace "$ns"
kubectl apply --dry-run=server -f prometheus/access.yaml
kubectl apply -f prometheus/access.yaml
read -rsp 'New strong Grafana admin password: ' adminpass
echo
test -n "$adminpass"
printf %s "$adminpass" | kubectl -n "$ns" create secret generic grafana-admin \
  --from-literal=admin-user=admin --from-file=admin-password=/dev/stdin
unset adminpass
for target in eventflow eventflow-prod; do
  kubectl -n "$target" create secret generic eventflow-metrics-server \
    --from-file=tls.crt="$pki/$target.crt" --from-file=tls.key="$pki/$target.key" \
    --from-file=ca.crt="$pki/client-ca.crt"
done
kubectl -n "$ns" create secret generic eventflow-metrics-client \
  --from-file=tls.crt="$pki/prometheus.crt" --from-file=tls.key="$pki/prometheus.key" \
  --from-file=ca.crt="$pki/server-ca.crt"
kubectl -n "$ns" create secret generic prometheus-web \
  --from-file=tls.crt="$pki/prometheus-web.crt" --from-file=tls.key="$pki/prometheus-web.key" \
  --from-file=ca.crt="$pki/server-ca.crt"
kubectl -n "$ns" create secret generic grafana-prometheus-tls \
  --from-file=PROM_CA="$pki/server-ca.crt" --from-file=PROM_CERT="$pki/grafana.crt" \
  --from-file=PROM_KEY="$pki/grafana.key"
```

Schedule renewal 30 days before the one-year leaves expire. Issue new leaves
under the same CAs in a clean location, update the corresponding Secrets
through your approved process and roll affected pods one at a time. Grafana
requires a new pod to refresh environment variables. Verify every connection.

## 4. Install Prometheus and kube-state-metrics

```bash
cd "$m"
helm install prometheus "$work/prometheus" -n "$ns" -f prometheus/values.yaml --wait=watcher --timeout 10m
kubectl -n "$ns" get pods,svc,pvc
kubectl -n "$ns" exec deployment/prometheus-server -- /bin/promtool check config /etc/config/prometheus.yml
kubectl -n "$ns" exec deployment/prometheus-server -- /bin/promtool check rules /etc/config/alerting_rules.yml
kubectl -n "$ns" exec deployment/prometheus-server -- /bin/promtool check web-config /etc/config/web.yml
```

Expect two Ready pods and one Bound 4Gi PVC. If startup fails, inspect events
and deployment logs before continuing. In another terminal:

```bash
kubectl -n eventflow-monitoring port-forward --address 127.0.0.1 svc/prometheus-server 9090:443
```

Use the existing Grafana client identity only from the trusted signing/deployment
workstation for verification. Keep keys out of browser profiles. The first
request must fail at TLS for lack of a client certificate. TCP probes cannot
establish application readiness.

```bash
base=https://prometheus-server:9090
trust=(--noproxy '*' --resolve prometheus-server:9090:127.0.0.1 --cacert "$pki/server-ca.crt")
if curl -fsS "${trust[@]}" "$base/-/ready"; then echo 'Anonymous access detected'; exit 1; fi
prom_api() {
  curl -fsS "${trust[@]}" --cert "$pki/grafana.crt" --key "$pki/grafana.key" "$@"
}
query_prometheus() {
  prom_api -G "$base/api/v1/query" --data-urlencode "query=$1" |
    jq -e 'select(.status=="success") | .data.result | select(length>0)'
}
prom_api "$base/-/ready"
prom_api "$base/api/v1/rules" | jq -e '.data.groups | select(length>=2) | .[].name'
query_prometheus 'up{job="state"} == 1'
```

After changes use helm upgrade with the pinned chart and all enabled overlays.
Verify /api/v1/status/config and /api/v1/rules after ConfigMap projection.
For stale rule-only changes, restart only deployment/prometheus-server during
a maintenance window and recheck readiness. Expect a short collection gap.

## 5. Install Grafana and provision the dashboards

```bash
kubectl -n "$ns" create configmap eventflow-dashboards --from-file=grafana/dashboards \
  --dry-run=client -o yaml | kubectl apply -f -
helm install grafana "$work/grafana" -n "$ns" -f grafana/values.yaml --wait=watcher --timeout 10m
kubectl -n "$ns" get pods,svc
```

In a separate terminal:

```bash
kubectl -n eventflow-monitoring port-forward --address 127.0.0.1 svc/grafana 3000:80
```

Sign in at http://127.0.0.1:3000 with grafana-admin. Confirm all nine dashboards
and run up in Explore. If TLS fails, check the SAN, Secret keys and multiline
PEM expansion. Never disable verification. Repeat the ConfigMap pipeline for JSON updates.

## 6. Verify existing infrastructure

```bash
kubectl -n envoy-gateway-system get pods --show-labels
kubectl get httproutes -A -o yaml
prom_api "$base/api/v1/targets" | jq '.data.activeTargets[] | [.labels,.health,.lastError]'
query_prometheus 'etcd_server_has_leader == 1'
query_prometheus 'up{job="gateway-controller"} == 1'
query_prometheus 'count by(environment)(up{job="gateway"} == 1)'
query_prometheus 'kube_node_status_condition{condition="Ready",status="true"} == 1'
```

Expect shared etcd and controller plus dev and prod proxies. Check exact
series for Envoy response classes, JWT/throttling and latency, etcd quota,
gRPC and disk histograms. Do not change routing, authentication or etcd.
Missing NATS targets are expected. Application alerts can fire until rollout.

## 7. Deploy application metrics to development

Use the existing .github/workflows/ci-cd.yaml in User, Event, Guest and
Invitation in order. Review dev branch tests and merge each approved change
to main for deployment to dev. Invitation's remote is
RSOskupina11/eventflow-invitation-service-1. Confirm the metrics Secret exists
before each deployment. Check the corresponding target before the next merge.

## 8. Verify development

```bash
verify_stage() {
  local target=$1 stage=$2 app
  for app in user event guest invitation; do
    kubectl -n "$target" rollout status "deployment/$app-service" --timeout=5m
  done
  kubectl -n "$target" get deploy,pods,svc
  query_prometheus "count by(service)(up{job=\"applications\",environment=\"$stage\"} == 1)"
  query_prometheus "count by(application)(jvm_memory_used_bytes{environment=\"$stage\"})"
}
verify_stage eventflow dev
```

Expect one per service. Check mTLS separately through a local forward in
another terminal. Keep it open for the experiment.

```bash
kubectl -n eventflow port-forward --address 127.0.0.1 deployment/user-service 18081:8081 18443:8082
```
```bash
curl -fsS http://127.0.0.1:18081/livez
curl -fsS http://127.0.0.1:18081/readyz
tlsurl=https://metrics.eventflow.internal:18443/actuator/prometheus
tlsopts=(--noproxy '*' --resolve metrics.eventflow.internal:18443:127.0.0.1 --cacert "$pki/server-ca.crt")
if curl -fsS "${tlsopts[@]}" "$tlsurl" -o /dev/null; then echo 'Missing client authentication'; exit 1; fi
curl -fsS "${tlsopts[@]}" --cert "$pki/prometheus.crt" --key "$pki/prometheus.key" "$tlsurl" |
  kubectl -n "$ns" exec -i deployment/prometheus-server -- /bin/promtool check metrics
```

Check other deployments similarly with their API ports and remote management
9443. Verify invalid JWTs fail. Inspect route labels after normal traffic,
including /internal/events/{eventId}/ownership and /api/events/{eventId}/guests/stats.
Only templates should appear. Verify the internal endpoint stays off the Gateway.

## 9. Promote to production

After dev verification, use the existing manual workflow on main with
confirm_production=true to promote each tested image. Verify each rollout
and target before the next promotion. Do not change invitation sending.

## 10. Verify production and dashboards

```bash
verify_stage eventflow-prod prod
query_prometheus 'count by(environment,service,pod)(up{job="applications"})'
prom_api "$base/api/v1/alerts" | jq '.data.alerts'
for path in actuator/prometheus actuator/health actuator/info metrics stats/prometheus; do
  code=$(curl -sS -o /dev/null -w '%{http_code}' "https://eventflow-rso11.denmarkeast.cloudapp.azure.com/$path")
  [[ "$code" =~ ^(401|403|404)$ ]]
done
```

Expect 2 User, 2 Event, 2 Guest and 1 Invitation pod, each scraped once.
Select both environments in the three RSO dashboards. Verify status, bucket,
Hikari and Resilience4j series after ordinary calls. Check missing panels
against raw series and target health. Confirm no management route exists.

## 11. Measure and optimize

Use a quiet dev interval and the **development** User Service forward from
step 8. Verify the context, forward and account first. Use an existing
test account's fresh dev JWT with profile:read and over eight minutes left.
Run only from a trusted local shell. Do not paste credentials into commands.
This bypasses Gateway latency so the experiment measures the application
and database. It only reads GET /api/users/me, discards bodies, follows no
redirects and creates no invitations or database records.

```bash
cd "$m"
bash demo.sh
```

The single worker waits 250ms after each response (at most four requests/s).
It warms up for two minutes and records six minutes with UTC timestamps.
An unexpected status, timeout or repeated server error stops the run.
This is a closed-loop workload. Report achieved throughput with latency.
In another terminal take samples at the same offsets in both runs:

```bash
kubectl top nodes
kubectl top pods -n eventflow-monitoring --containers
for sample in 1 2 3 4 5 6; do
  date -u
  kubectl top pods -n eventflow -l app.kubernetes.io/name=user-service --containers
  sleep 60
done
```

1. Select dev and user-service, all current pods. Save the time boundaries
   and screenshots. At measurement end compare the final five-minute RED
   rates and histogram quantiles, plus resource traces during those five minutes.
   Check the GET /api/users/me route separately if other traffic is present.
   A 30s scrape can miss short spikes. Histogram buckets limit precision.
2. Correlate P95/P99 spikes with pending connections and active/max, process CPU,
   GC time, memory, OOMs and restarts. Confirm a suspected bottleneck before
   changing anything. UserService.getCurrentUser performs one read-only
   findById and maps a full User entity to UserResponse. The entity includes
   a password hash the response does not use. If measurements suggest database
   work or allocation pressure, check query timing and selected columns without
   recording values. A concrete experiment is a dev-only repository projection
   of just the response fields, preserving authorization and missing-user behavior.
   Compare the same GET before and after. The projection is a hypothesis, not a
   measured speedup. If active connections are far below maximum with zero
   waiters, increasing the pool has no support from these measurements.
   This single-worker trial cannot demonstrate pool exhaustion by itself.
   Never change production or manufacture contention. If no bottleneck is
   visible, report that and select a representative safe workload for another
   approved trial. Do not claim an optimization without evidence.
3. Record the single change, review tests, reconnect the dev forward after
   any rollout, let the pod settle and repeat the same script with the same
   account, data, concurrency, duration and background load. Repeat paired
   runs if results vary. Reject regressions in errors or resource pressure.
4. Save measurements outside Git without tokens or profile data. Report
   P95 improvement as 100 × (before − after) / before for positive baselines.

| Metric | Baseline | Repeat | Change |
|---|---|---|---|
| UTC window and build | | | |
| Requests/s and 5xx share | | | |
| Mean / P95 / P99 ms | | | |
| Process CPU and pod millicores | | | |
| Working set MiB and JVM heap MiB | | | |
| GC pause seconds/s and live threads | | | |
| Hikari active/max and peak pending | | | |
| Restarts, OOM and budget consumed | | | |

If pods are Pending, inspect requests, node allocatable, disk topology and
events. Defer optional collectors first. Reduce series or lengthen scrape
intervals if needed. Avoid changing application resources or priorities.

## 12. Optional AKS cAdvisor

Confirm with the AKS operator that direct node kubelet HTTPS from Prometheus
is allowed and uses webhook token authentication and nodes/metrics authorization.
Before granting access, verify the advertised InternalIP and kubelet port
against the projected cluster CA from an already authorized host with private
node connectivity. Do not expose kubelets, send tokens to unverified endpoints
or use the API server node proxy.

```bash
kubectl -n "$ns" get configmap kube-root-ca.crt -o jsonpath='{.data.ca\.crt}' > "$work/cluster-ca.crt"
kubectl get nodes -o json | jq -er '.items[] | [(.status.addresses[] | select(.type=="InternalIP") | .address), .status.daemonEndpoints.kubeletEndpoint.Port] | @tsv' > "$work/kubelets"
cat "$work/kubelets"
while read -r ip port; do
  openssl s_client -connect "$ip:$port" -verify_ip "$ip" -verify_return_error \
    -CAfile "$work/cluster-ca.crt" </dev/null
done < "$work/kubelets"
```

Expect one matching address per node and a verified chain. If unreachable,
mismatched or uncertain, leave disabled and use kubectl top. Otherwise:


```bash
kubectl apply -f prometheus/cadvisor-access.yaml
kubectl auth can-i get nodes --subresource=metrics --as=system:serviceaccount:eventflow-monitoring:eventflow-prometheus
helm upgrade prometheus "$work/prometheus" -n "$ns" -f prometheus/values.yaml -f prometheus/cadvisor.yaml --wait=watcher --timeout 10m
```

After several minutes check the authenticated /api/v1/targets for a healthy verified HTTPS scrape per
node and compare CPU and working sets with kubectl top. Check that the root
cgroup is actually exported.

```bash
query_prometheus 'up{job="cadvisor"} == 1'
query_prometheus 'rate(container_cpu_usage_seconds_total{job="cadvisor",id="/"}[5m])'
query_prometheus 'container_memory_working_set_bytes{job="cadvisor",id="/"}'
query_prometheus 'count by(namespace,pod)(container_memory_working_set_bytes{job="cadvisor",container!="",container!="POD"})'
```

On TLS, authorization, routing, load or data failure revert the optional overlay
and its dedicated permissions only. Never disable verification or add nodes/proxy.

```bash
helm upgrade prometheus "$work/prometheus" -n "$ns" --reset-values -f prometheus/values.yaml --wait=watcher --timeout 10m
kubectl delete -f prometheus/cadvisor-access.yaml
```


## Later only — NATS one environment at a time

Single replicas will likely be restarted, briefly interrupting messaging.
Arrange downtime, check backups and stop if broker health, stream state,
existing chart version, exporter schema, image or volume differs. These checks
are mandatory because the exact 1.3.9 source could not be retrieved during authoring.
Do not install a new release. Keep all existing values, including overrides.

```bash
helm pull nats --repo https://nats-io.github.io/k8s/helm/charts/ --version 1.3.9 --untar --untardir "$work"
helm show chart "$work/nats"
helm show values "$work/nats"
cat "$work/nats/files/stateful-set/prom-exporter-container.yaml"
broker_claims() {
  kubectl -n "$target" get pvc -o json | jq -Se '
    [.items[] | [.metadata.name,.metadata.uid,.spec.volumeName,.status.phase]]
    | sort | select(length>0 and all(.[]; .[3]=="Bound"))'
}
review_broker() {
  helm status nats -n "$target"
  helm list -n "$target" -o json | jq -e 'any(.[]; .name=="nats" and .chart=="nats-1.3.9" and .status=="deployed")'
  kubectl -n "$target" rollout status statefulset/nats --timeout=3m
  kubectl -n "$target" get statefulset nats -o yaml > "$work/$target-before.yaml"
  broker_claims > "$work/$target-claims.json"
  cat "$work/$target-claims.json"
  helm get values nats -n "$target" -o yaml > "$work/$target-values.yaml"
  helm lint "$work/nats" -f "$work/$target-values.yaml" -f nats-exporter.yaml
  helm template nats "$work/nats" -n "$target" -f "$work/$target-values.yaml" -f nats-exporter.yaml > "$work/$target-next.yaml"
  cat "$work/$target-next.yaml"
}
upgrade_broker() {
  helm upgrade nats "$work/nats" -n "$target" --reuse-values -f nats-exporter.yaml --rollback-on-failure --wait=watcher --timeout 5m
  kubectl -n "$target" rollout status statefulset/nats --timeout=5m
  broker_claims > "$work/$target-after.json"
  diff -u "$work/$target-claims.json" "$work/$target-after.json"
  kubectl -n "$target" get pods,svc,pvc
  kubectl -n "$target" rollout status deployment/invitation-service --timeout=5m
}
target=eventflow
review_broker
```

Compare against platform/nats/values-dev.yaml and the saved StatefulSet.
Expect broker 2.11.6, unchanged TLS, authorization, probes, priority, storage
and volumeClaimTemplates. Verify promExporter.merge and patch, prom-exporter
container, port 7777, varz, jsz=all and no connz/subz. Confirm the exporter
image accepts every flag. Confirm no new public port. Only after review:

```bash
upgrade_broker
```

Wait at least two scrape intervals. Check broker health and JetStream in a
separate terminal with a loopback-only forward. Never expose 8222.

```bash
kubectl -n eventflow port-forward --address 127.0.0.1 statefulset/nats 18222:8222
```
```bash
curl -fsS http://127.0.0.1:18222/healthz | jq -e '.status == "ok"'
curl -fsS 'http://127.0.0.1:18222/jsz?consumers=true' | jq '{streams,consumers,messages,store}'
query_prometheus 'up{job="nats",environment="dev"} == 1'
query_prometheus 'nats_varz_connections{environment="dev"}'
query_prometheus '{__name__=~".*jetstream_consumer_num_pending",stream_name="INVITATIONS_DEV"}'
```

Verify INVITATIONS_DEV_MAIL_V1, existing stream data and no worker errors.
Stop the dev broker forward. Only after dev is healthy, review production:

```bash
target=eventflow-prod
review_broker
```

Repeat every comparison with values-prod.yaml, including its 4Gi claim.
After approval of that render and within the production maintenance window:

```bash
upgrade_broker
```

In a separate terminal:

```bash
kubectl -n eventflow-prod port-forward --address 127.0.0.1 statefulset/nats 18222:8222
```

After two scrapes:

```bash
curl -fsS http://127.0.0.1:18222/healthz | jq -e '.status == "ok"'
curl -fsS 'http://127.0.0.1:18222/jsz?consumers=true' | jq '{streams,consumers,messages,store}'
query_prometheus 'up{job="nats",environment="prod"} == 1'
query_prometheus 'nats_varz_connections{environment="prod"}'
query_prometheus '{__name__=~".*jetstream_consumer_num_pending",stream_name="INVITATIONS_PROD"}'
```

Verify INVITATIONS_PROD_MAIL_V1 and PVC identities. Stop the forward. On failure
inspect helm history nats in the affected namespace, current revision and
rollout events. If automatic rollback did not restore service, review the previous
revision before a targeted rollback. Never uninstall NATS or recreate a claim.
