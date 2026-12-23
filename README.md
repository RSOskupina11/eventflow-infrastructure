# Centralized configuration

EventFlow uses one dedicated application etcd StatefulSet with an Azure Disk PVC.
The ClusterIP exposes only TLS port 2379 inside AKS. The peer binds to loopback.
Health endpoints on the metrics port are for pod probes. There is **no high
availability**. Both environments lose updates during maintenance or disk failure.
Keep protected snapshots and the provisioning credentials separately. Never expose
an empty replacement disk with bootstrap disabled. Restore data and authentication
before restoring cluster access.

## Manual rollout in order

Run the following yourself after reviewing the files. Use Bash, Java 21,
Docker, GitHub CLI, Azure CLI, kubectl, Helm, Python 3, gettext (envsubst)
and OpenSSL. Work from the named repository for each step. Keep the existing
services and their dynamic ConfigMaps running until seeding is complete.

### 1. Publish the common parent and both starters

In eventflow-common run the following. Push reviewed changes
to dev for validation and main for release. Use the existing branch workflow
in each independent repository. Never include secret files in commits.

```bash
bash mvnw -B clean verify
git push origin HEAD:dev
# After validation and integration on main
git push origin main
gh workflow run ci-cd.yaml --ref main -f version=0.1.0
gh run list --workflow ci-cd.yaml
```

Wait for publication. All three consumers need read access to the eventflow-common
parent POM and configuration-spring-boot-starter. Guest also needs access to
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

### 3. Provision TLS and accounts outside Git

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
for account in root {sync,user,event,guest}-{dev,prod}; do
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
  for svc in user event guest; do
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
creates root, six read-only prefix roles and two environment-specific read/write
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
and uses default and maximum page sizes of 20 and 100.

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

### 6. Verify and roll out the three consumers

Use each service README for local PostgreSQL and JWT prerequisites. From each
repository run the following with PACKAGES_USER and PACKAGES_TOKEN supplied
securely. User uses ci-cd.yaml.yml and Event and Guest use ci-cd.yaml.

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
workflow=ci-cd.yaml
if [[ -f .github/workflows/ci-cd.yaml.yml ]]; then workflow=ci-cd.yaml.yml; fi
gh workflow run "$workflow" --ref main -f confirm_production=true
gh run list --workflow "$workflow"
kubectl -n eventflow-prod get pods
```

Helm removes the old chart-owned dynamic ConfigMaps and config-reader roles.
Retain the independently managed user-service-dynamic ConfigMap for rollback
until old pods are gone. After the rollback window, remove it only if unused.

### 7. Live changes and failure drill

Use flat YAML with one double-quoted boolean or decimal per line. A mapping
such as `app.registration.enabled: "false"` in config/dev/user-service.yaml
sets /eventflow/dev/user/app.registration.enabled. The other prefixes use
/eventflow/{dev,prod}/{event,guest,invitation}/. Invitation is reserved only.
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