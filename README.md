# Centralized configuration

EventFlow uses one dedicated application etcd StatefulSet with an Azure Disk PVC.
The ClusterIP exposes only TLS port 2379 inside AKS. The peer binds to loopback.
Health endpoints on the metrics port are for pod probes. There is **no high
availability**. Both environments lose updates during maintenance or disk failure.
Keep protected snapshots and the provisioning credentials separately. Never expose
an empty replacement disk with bootstrap disabled. Restore data and authentication
before restoring cluster access.

## AKS capacity and scheduling

The two Standard_DS2_v2 nodes each provide 1900m allocatable CPU and about
5 GiB of allocatable memory. The subscription's four-vCPU DSv2 quota is fully
allocated. Autoscaling cannot add a third node until quota increases. AKS
system pods also consume allocatable resources. After a restart, etcd could
not fit on a suitable node. Every service needs an initial etcd fetch, so
temporarily scaling the four dev applications to zero freed room for recovery.

The scheduler fits each pod's requests on a single eligible node, even when
observed usage is low. Disk topology, per-node free memory and rolling-update
surge capacity matter. CPU limits cap bursts through throttling. Exceeding a
memory limit can cause an OOM kill. Lower CPU requests also reduce relative
CPU shares under contention. These preliminary requests reflect observed usage.
Review them after centralized monitoring and load testing, including cold starts,
rollouts, throttling, memory peaks and messaging backlogs.

| Workload | CPU / memory request per main container | Priority class | Value |
|---|---|---|---:|
| Shared etcd | 100m / 256Mi | eventflow-config | 10000 |
| Production NATS | 50m / 128Mi | eventflow-prod-messaging | 5000 |
| Production services | 75m / 512Mi | eventflow-prod | 1000 |
| Development NATS | 50m / 128Mi | eventflow-dev-messaging | 100 |
| Development services | 50m / 512Mi | Cluster default | 0 |
| Envoy proxy in either environment | 50m / 128Mi | Unchanged | — |

At desired replica counts, the listed containers request 1025m CPU and 6400Mi
memory in total. Budget separately for sidecars, controllers, system pods,
Jobs and temporary surge pods. Memory requests and all limits are unchanged.

All four classes have `globalDefault: false` and `PreemptLowerPriority`.
They are below Kubernetes system-critical priorities. Pending higher-priority
pods can displace lower-priority pods, including unrelated default-priority
workloads. Preemption cannot guarantee placement or reserve future capacity.
Check that the cluster has no other global default that changes dev priority.
Existing pods retain their priority until replaced.

### Install the scheduling release once per cluster

From the infrastructure root, use a cluster-authorized operator and the existing
`eventflow-config` namespace. Confirm the target context and check for conflicting
class ownership first. Keep this release independent of both environment releases.

```bash
helm upgrade --install eventflow-scheduling helm/scheduling -n eventflow-config --atomic --wait --timeout 5m
kubectl get priorityclass eventflow-config eventflow-prod-messaging eventflow-prod eventflow-dev-messaging
```

Verify all four values above before any workload rollout. Keep the classes
installed while current workloads or rollback revisions reference them.

### Existing cluster upgrade order

Use Helm 3 and a maintenance window. Check per-node headroom and volume placement
before each step. During the transition, old production pods may still have
priority zero. Avoid concurrent releases and keep the temporarily scaled-down dev
services paused until their dependencies are ready. Stop if a rollout stalls.

1. Install and verify the scheduling release above. Review current Helm overrides,
   backups and bound PVCs for etcd and both NATS releases. Check that the supplied
   values match the existing storage, TLS and authentication settings. Preserve
   all PVCs, credentials and certificates.
2. Upgrade the existing single-member etcd release. Expect a brief interruption
   to configuration reads and watches. Keep **bootstrap=false** on this
   initialized PVC for every upgrade. Skip the fresh-install procedure entirely.

```bash
helm upgrade etcd helm/etcd -n eventflow-config --reuse-values --set bootstrap=false --set-string priorityClassName=eventflow-config --atomic --wait --timeout 5m
kubectl -n eventflow-config rollout status statefulset/etcd --timeout=5m
kubectl -n eventflow-config exec etcd-0 -- etcdctl --endpoints=https://127.0.0.1:2379 --cacert=/tls/ca.crt --user=root auth status
```

   Confirm authentication remains enabled, the original disk is bound and a
   service reader can fetch its existing prefix through the TLS Service before
   restarting clients. If an upgrade fails, investigate placement and disk
   attachment first. Use only a known initialized revision for recovery.

3. Upgrade one NATS release at a time, starting in dev. Keep invitation sending
   paused, resolve in-flight deliveries and verify JetStream backups first.
   Each broker has one replica and will be temporarily unavailable. Use the
   existing release name, namespace and pinned chart.

```bash
CHART=https://nats-io.github.io/k8s/helm/charts/
helm upgrade nats nats --repo "$CHART" --version 1.3.9 -n eventflow --reuse-values -f platform/nats/values-dev.yaml --atomic --wait --timeout 5m
kubectl -n eventflow rollout status statefulset/nats --timeout=5m
```

   Check the bound PVC, broker readiness, TLS authentication and persisted
   streams and consumers. After dev verification and production approval, repeat
   those checks around the production upgrade.

```bash
helm upgrade nats nats --repo "$CHART" --version 1.3.9 -n eventflow-prod --reuse-values -f platform/nats/values-prod.yaml --atomic --wait --timeout 5m
kubectl -n eventflow-prod rollout status statefulset/nats --timeout=5m
```

4. Use the existing Gateway workflow for the custom proxy chart. A qualifying
   main push deploys dev. Verify the proxy requests and readiness, then promote
   the same inputs with the approved production dispatch. Leave the controller
   and cert-manager installations unchanged.
5. Roll out the service charts individually through their existing workflows
   in User, Event, Guest, Invitation order. For each, validate on dev, deploy
   from main, verify readiness and etcd access, then promote the verified image
   and matching chart with production approval. Check per-node headroom before
   restoring each dev replica. Verify one ready replica per dev service and
   2/2/2/1 in production. Keep sending disabled.

```bash
# From infrastructure after the successful Gateway dev deployment
gh workflow run gateway-ci-cd.yaml --ref main -f confirm_production=true
# From each service repository after its successful dev deployment
gh workflow run ci-cd.yaml --ref main -f confirm_production=true
```

## Manual rollout in order for a fresh installation

Run the following yourself after reviewing the files. Use Bash, Java 21,
Docker, GitHub CLI, Azure CLI, kubectl, Helm, Python 3, gettext (envsubst)
and OpenSSL. Work from the named repository for each step. Keep the existing
services and their dynamic ConfigMaps running until seeding is complete.

### 1. Publish the common parent and both starters

In eventflow-common, check whether the complete 0.1.1 release is already available. If it is, skip publication. Otherwise verify that the parent and both modules match the release version. Push reviewed changes
to dev for validation and main for release. Use the existing branch workflow
in each independent repository. Never include secret files in commits.

```bash
bash mvnw -B clean verify
git push origin HEAD:dev
# After validation and integration on main
git push origin main
gh workflow run ci-cd.yaml --ref main -f version=0.1.1
gh run list --workflow ci-cd.yaml
```

Wait for publication. All four consumers need read access to the eventflow-common
parent POM and configuration-spring-boot-starter. Guest and Invitation also need access to
resilience-spring-boot-starter.
If their GITHUB_TOKEN cannot download it, add the PACKAGES_READ_TOKEN secret
(classic PAT with read:packages) and matching PACKAGES_USER Actions variable.
Local Maven uses the same account with PACKAGES_TOKEN in the environment.
See the starter README for the dependency, configuration and decoder contract.

### 2. Prepare AKS and validate infrastructure

In eventflow-infrastructure configure the existing dev and prod OIDC environments
with AZURE_CLIENT_ID, AZURE_TENANT_ID, AZURE_SUBSCRIPTION_ID, AKS_RESOURCE_GROUP
(rso-rg) and AKS_CLUSTER_NAME (rso-cluster). Restrict each Azure identity to
its namespace and AKS credential retrieval. The sync workflow creates and
deletes ConfigMaps, creates and watches Jobs and reads pods and logs.
Treat Job creation as privileged access to that namespace. Protect main,
production environment approvals and the workflow files.

```bash
az login
az aks get-credentials -g rso-rg -n rso-cluster --overwrite-existing
kubectl config current-context
kubectl get namespace eventflow eventflow-prod
kubectl get storageclass managed-csi
kubectl create namespace eventflow-config
helm lint helm/etcd
helm template etcd helm/etcd -n eventflow-config
helm template etcd helm/etcd -n eventflow-config --set bootstrap=false
python3 -B platform/etcd/test_sync.py
python3 platform/etcd/sync.py dev config/dev
python3 platform/etcd/sync.py prod config/prod
```

Create missing application namespaces first if necessary. Only create the
configuration namespace once. Confirm the cluster before making changes.
Install and verify the shared scheduling release using the instructions above
before installing etcd, NATS or any service chart.

### 3. Provision TLS and accounts outside Git

For an initialized cluster missing Invitation Service, follow `eventflow-invitation-service/RUNBOOK.md` steps 2 and 4 for that reader. Skip fresh provisioning and bootstrap on existing storage.

Prefer a managed private CA. The following is a one-time example for a fresh
installation. Use a protected directory outside all repositories, never reuse
an existing provisioning directory, and store the results in your secret manager.
Keep the CA private key offline. Only the server receives its TLS private key.
Passwords must be unique single lines without a trailing newline.

```bash
umask 077
D="$HOME/eventflow-etcd-provisioning"
mkdir "$D" || exit 1
openssl req -x509 -newkey rsa:3072 -nodes -days 1825 -subj /CN=EventFlow-CA \
  -keyout "$D/ca.key" -out "$D/ca.crt" -addext 'basicConstraints=critical,CA:TRUE'
openssl req -new -newkey rsa:3072 -nodes -subj /CN=etcd.eventflow-config.svc.cluster.local \
  -keyout "$D/tls.key" -out "$D/tls.csr"
printf '%s\n' 'subjectAltName=DNS:etcd.eventflow-config.svc.cluster.local,IP:127.0.0.1' \
  'extendedKeyUsage=serverAuth' > "$D/server.ext"
openssl x509 -req -in "$D/tls.csr" -CA "$D/ca.crt" -CAkey "$D/ca.key" \
  -CAcreateserial -days 365 -extfile "$D/server.ext" -out "$D/tls.crt"
for account in root {sync,user,event,guest,invitation}-{dev,prod}; do
  openssl rand -hex 32 | tr -d '\n' > "$D/$account"
done
kubectl -n eventflow-config create secret generic etcd-server \
  --from-file="$D/tls.crt" --from-file="$D/tls.key" --from-file="$D/ca.crt"
kubectl -n eventflow-config create secret generic etcd-admin --from-file=password="$D/root"
for env in dev prod; do
  ns=eventflow
  if [[ "$env" == prod ]]; then ns=eventflow-prod; fi
  kubectl -n "$ns" create secret generic "etcd-sync-$env" \
    --from-file=password="$D/sync-$env" --from-file="$D/ca.crt"
  for svc in user event guest invitation; do
    kubectl -n "$ns" create secret generic "$svc-etcd" \
      --from-literal=username="$svc-$env" --from-file=password="$D/$svc-$env" \
      --from-file="$D/ca.crt"
  done
done
```

Restrict access to etcd-admin to operators. No application or sync Job mounts it.
Leave all database, JWT and other existing Secrets unchanged. Plan certificate
renewal before expiry and restart clients when changing their mounted trust or credentials.

### 4. Install and secure the platform

Use the default loopback-only mode for a **new PVC**. The bootstrap script
creates root, eight read-only prefix roles and two environment-specific read/write
roles. Sync needs reads for revision comparisons. Roles enforce isolation even
if a client requests another prefix. The script runs once. If interrupted,
inspect existing users and roles locally and complete missing steps before
opening the listener. Never rerun password generation against existing data.

```bash
helm upgrade --install etcd helm/etcd -n eventflow-config --set bootstrap=true --wait --timeout 5m
bash platform/etcd/bootstrap.sh "$D"
kubectl -n eventflow-config exec etcd-0 -- etcdctl --endpoints=https://127.0.0.1:2379 \
  --cacert=/tls/ca.crt auth status
```

Confirm authentication is enabled. If status requires authentication use
--user=root with an interactive kubectl exec -it session and enter the password
at the prompt. Stop on any bootstrap error. Then open the internal listener.
Use bootstrap=false for future manual platform upgrades on the initialized PVC.

```bash
helm upgrade etcd helm/etcd -n eventflow-config --set bootstrap=false --wait --timeout 5m
kubectl -n eventflow-config get sts,pvc,svc
```

### 5. Seed configuration before deploying any new service image

Review the two sets of mappings against any live overrides. The Git baseline
enables registration and event creation, allows 50 events per organizer and
500 guests per event, enables CSV import with 200 rows and 1048576 bytes,
and uses default and maximum page sizes of 20 and 100. Invitation sending is disabled with a maximum batch size of 50.

Push reviewed infrastructure changes to dev and then main. The first main push
that includes Gateway workflow changes will also validate and deploy Gateway.
Later config-only pushes skip Gateway. Production Gateway promotion checks a
successful main push with identical chart trees and workflow contents.

```bash
git push origin HEAD:dev
# After validation and integration on main
git push origin main
gh run list --workflow etcd-config-ci-cd.yaml
# After the development Job succeeds and production values are approved
gh workflow run etcd-config-ci-cd.yaml --ref main -f confirm_production=true
gh run list --workflow etcd-config-ci-cd.yaml
```

Check each run with gh run view RUN_ID --log. For an operator-managed initial
seed or recovery from the same reviewed checkout, the equivalent commands are
shown below. Run the production command only after production approval.

```bash
bash platform/etcd/run-job.sh dev
bash platform/etcd/run-job.sh prod
```

Verify data with the corresponding reader password at the prompt. Repeat for
each service and environment. Confirm user-dev cannot read event or prod keys
by changing only the requested prefix.

```bash
kubectl -n eventflow-config exec -it etcd-0 -- etcdctl \
  --endpoints=https://127.0.0.1:2379 --cacert=/tls/ca.crt --user=user-dev \
  get /eventflow/dev/user/ --prefix
```

### 6. Verify and roll out the four consumers

Use each service README for local PostgreSQL and JWT prerequisites. From each
repository run the following with PACKAGES_USER and PACKAGES_TOKEN supplied
securely. All four services use `.github/workflows/ci-cd.yaml`. Follow the Invitation Service runbook for its database, NATS, RSVP and Resend prerequisites. Reuse the `invitation-etcd` Secret from step 3 and the reader from step 4.

```bash
./mvnw -s .mvn/github.xml clean verify
for env in dev prod; do
  helm lint helm -f "helm/values-$env.yaml"
  helm template smoke helm -f "helm/values-$env.yaml"
done
docker build --secret id=PACKAGES_USER,env=PACKAGES_USER \
  --secret id=PACKAGES_TOKEN,env=PACKAGES_TOKEN -t eventflow-local-check .
git push origin HEAD:dev
# After validation and integration on main
git push origin main
kubectl -n eventflow get pods
# After successful dev deployment and runtime checks
gh workflow run ci-cd.yaml --ref main -f confirm_production=true
gh run list --workflow ci-cd.yaml
kubectl -n eventflow-prod get pods
```

Helm removes the old chart-owned dynamic ConfigMaps and config-reader roles.
Retain the independently managed user-service-dynamic ConfigMap for rollback
until old pods are gone. After the rollback window, remove it only if unused.

### 7. Live changes and failure drill

Use flat YAML with one double-quoted boolean or decimal per line. A mapping
such as `app.registration.enabled: "false"` in config/dev/user-service.yaml
sets /eventflow/dev/user/app.registration.enabled. The other prefixes use
/eventflow/{dev,prod}/{event,guest,invitation}/.
All known keys are mandatory in Git. For retirement first roll out compatible
readers, remove the key from both files and SCHEMA, and explicitly add the
exact relative key to RETIRED for that service. Unknown stored keys are left
alone. A Job validates, reads existing revisions and atomically applies only
differences through the internal etcd v3 JSON gateway. A conflicting write
fails the comparison. Review and retry from current main. Reapplying unchanged
files should report zero changes. Configuration sync never upgrades the chart.

Record pod identity and restart counts, change only dev registration to false,
validate and push the reviewed change to main from the infrastructure repo.
Repeat the pod check after sync. Test registration with a valid disposable
request and expect the existing registration-disabled response. Restore true
through Git and repeat. Also exercise Event creation and Guest CSV import with
your existing authenticated tests and temporary dev-only limits.

```bash
kubectl -n eventflow get pods -o custom-columns=NAME:.metadata.name,UID:.metadata.uid,RESTARTS:.status.containerStatuses[*].restartCount
python3 platform/etcd/sync.py dev config/dev
git add config/dev/user-service.yaml
git commit -m "Exercise development registration switch"
git push origin main
gh run list --workflow etcd-config-ci-cd.yaml
kubectl -n eventflow port-forward service/user-service 8081:8081
# In another terminal, with an approved test payload outside Git
curl -i -H 'Content-Type: application/json' --data-binary @register-test.json http://localhost:8081/api/auth/register
curl -i http://localhost:8081/livez
```

Only in an isolated test cluster or approved maintenance window, disable dev
registration first and simulate an outage. This affects **both environments**.
Do not start deployments during the drill. Wait at least 40 seconds, repeat
the registration, liveness and pod checks, then restore the member. Expect
cached behavior and a degraded configuration health contributor, with unchanged
pod UIDs. Check logs and apply a new dev change after recovery to prove resync.
The cache is memory-only. AKS uses fail-fast startup during outages.

```bash
kubectl -n eventflow-config scale statefulset/etcd --replicas=0
kubectl -n eventflow logs deployment/user-service --since=2m
kubectl -n eventflow-config scale statefulset/etcd --replicas=1
kubectl -n eventflow-config rollout status statefulset/etcd --timeout=5m
```

## Centralized monitoring

[Monitoring](platform/monitoring/README.md) shares one Prometheus and Grafana
in `eventflow-monitoring` across dev and production. Prometheus discovers
application pods over mutual TLS and collects Kubernetes, gateway and etcd
metrics. NATS exporters and cAdvisor are optional. Grafana connects to
Prometheus over mutual TLS. Grafana uses versioned dashboards and local port forwarding.
Follow the [manual runbook](platform/monitoring/RUNBOOK.md) **before merging
service changes** to prepare certificate Secrets. Monitoring has no deployment workflow.
