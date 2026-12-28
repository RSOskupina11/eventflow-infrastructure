# EventFlow monitoring for RSO

[Install and verify manually](RUNBOOK.md) · [Run the development experiment](RUNBOOK.md#11-measure-and-optimize)

In eventflow-monitoring, one Prometheus collects both environments, evaluates
local rules and serves one Grafana. The only other initial workload is
kube-state-metrics. No Operator, Alertmanager, logging or tracing stack.

## Demonstration order

| Dashboard | Evidence to show |
|---|---|
| EventFlow Overview | Reachable replicas, deployment readiness, throughput, 5xx, P95 and error budget |
| Application Performance | RED — request rate, error count per second and fraction, status, mean duration, P95/P99, route traffic and P95 |
| Kubernetes and JVM Resources | USE — process CPU, heap/non-heap, GC, threads, pool saturation and pending work, readiness, restarts and OOM errors |

Select dev, user-service and a common time range. Compare baseline and repeat
measurements from the runbook. Keep the same dashboard UIDs and JSON filenames.
The Kubernetes, Resilience, Gateway, Etcd, NATS and Invitation dashboards support
deeper diagnosis. NATS panels are empty until the later exporter stage.
Container CPU and working sets require optional cAdvisor. Use kubectl top
in parallel for the initial experiment. Process CPU and heap do not represent
whole-container utilization. Kubernetes requests and limits describe reservations
and caps. Missing data can mean idle instrumentation, a version difference or a
failed scrape. Check up before drawing conclusions.

## Availability objective

For each environment and service, target **99% successful eligible API requests
over the last hour**. This short window fits a demonstration and the three-day
retention. It measures completed instrumented /api requests, excluding internal
calls, probes and requests rejected before reaching the service.

* Eligible = 2xx + 3xx + 5xx. Successful = 2xx + 3xx. Exclude 4xx from both.
* Allowed errors = 0.01 × eligible. Budget used = 5xx / allowed errors.
  As a calculation example, 1,000 eligible requests allow 10 failures.
  Eleven failures consume 110% of that budget.
* Recording rules apply increase to each counter before summing replicas.
  The panel shows the whole service regardless of the pod filter. The separate
  RED 5xx share uses all API requests, including 4xx in its denominator.
* ApiAvailabilityBudgetExceeded requires a ratio above 1 and at least 100
  eligible requests over the rolling hour for five continuous minutes.
  A missing 5xx series counts as zero only against an existing eligible total.
  With zero eligible traffic the ratio is absent and the alert stays inactive.
  Counter extrapolation makes this an estimate. Allow an hour after rollout
  for a full window. Scrape and replica alerts cover loss of observability.
* Alerts are evaluated locally without notifications. Additional rules cover
  missing/down targets, production replica shortages, restarts, etcd and state collection.

## Collection and trust

Prometheus discovers running pods using namespace-scoped pod list/watch and
the exact workload label, container name and management port. Expect four in
eventflow (dev) and seven in eventflow-prod (prod) after rollouts. Targets
carry service, environment, namespace and pod. Spring Boot keeps the application
tag and eight HTTP SLO boundaries from 50ms to 10s. Histogram quantiles are
approximations, especially in the tails. Only known literal MVC templates are
ingested, including /internal/events/{eventId}/ownership and guest stats.
The main RED figures are public API scope. Route panels also show internal calls.
When adding a route or service, extend the exact allowlist, discovery tuple,
missing-target rule and tests. Never add raw paths or identifiers.

* Management mTLS uses User 8082 and the other services 9443. No management
  Service port or Gateway route. JWT APIs and main-port /readyz and /livez stay
  intact. Actuator health/info move to management HTTPS in deployed charts.
* Azure overlay has networkPolicy=none. ClusterIP allows cluster reachability.
  Prometheus requires a trusted Grafana client certificate and matching SAN
  even for health endpoints. Grafana verifies the server name and CA.
  The dedicated application client CA still issues only the Prometheus scraper.
  The existing server CA signs server-only leaves plus the Grafana client-only
  leaf, which grants no access to the application listeners. No additional CA.
  Protect Grafana's client key like a Prometheus API credential.
* The chart uses TCP probes because an HTTP probe cannot provide the client
  certificate. TCP only proves the socket is open. Verify authenticated readiness
  and rule state separately. The default HTTP self-scrape and reload sidecar
  are off. Native config.auto-reload watches configuration changes. Lifecycle
  and admin APIs stay disabled. Verify rule-only changes explicitly.
* Grafana requires admin login, has no API token and allows no self-registration.
  Use localhost port-forward. Grafana HTTP is still reachable within the cluster.
  Avoid logging in via cluster HTTP. Restrict permission to launch pods, exec,
  port-forward or read Secrets in monitoring and application namespaces.
* Existing HTTP infrastructure endpoints remain cluster-reachable without
  exclusive scrape access. Shared etcd uses 2381 only. Envoy uses 19001 with
  controller /metrics and proxy /stats/prometheus, separated by Gateway ownership.
  State collection uses cluster-wide list/watch for pods, nodes, deployments,
  StatefulSets and PVCs. Neither collector has Secret read permissions.
  NATS discovery is passive until exporters exist. No initial broker updates.
* Default interval 30s, timeout 10s. State, controller, optional NATS and
  cAdvisor use 60s. Existing Resilience4j bindings cover breakers, retries and
  semaphore bulkheads. Invitation outcomes count completed attempts only.
  ACCEPTED_BY_PROVIDER does not establish delivery.

## Cost envelope

| Container | Request CPU / MiB | Limit CPU / MiB |
|---|---:|---:|
| Prometheus | 100m / 512 | 1000m / 1280 |
| kube-state-metrics | 25m / 64 | 200m / 192 |
| Grafana | 50m / 256 | 500m / 512 |
| Optional exporter per broker | 10m / 32 | 100m / 96 |

Initial requests total **175m and 832Mi**, or 195m and 896Mi with both
exporters. Measure actual usage and leave space for application rollouts.
One managed-csi 4Gi Azure Disk retains up to 3 days or 2GB of blocks.
Allow additional WAL and compaction space. Single replicas have downtime.
Ephemeral Grafana loses local edits, sessions and users on pod replacement.
Git provisions the eventflow-prom datasource and nine dashboards.

## Maintenance

Repeat the dashboard ConfigMap pipeline after editing JSON and allow volume
projection plus the 60s scan. Recheck chart defaults before version changes.
The existing validation workflow never deploys to AKS.

## Sources and evidence

* [Prometheus web TLS](https://prometheus.io/docs/prometheus/latest/configuration/https/),
  [native reload](https://prometheus.io/docs/prometheus/latest/command-line/prometheus/),
  [Grafana provisioning](https://grafana.com/docs/grafana/latest/administration/provisioning/).
* [Prometheus values 31.3.1](https://github.com/prometheus-community/helm-charts/blob/prometheus-31.3.1/charts/prometheus/values.yaml),
  [configuration](https://prometheus.io/docs/prometheus/latest/configuration/configuration/),
  [state values 9.2.0](https://github.com/prometheus-community/helm-charts/blob/kube-state-metrics-9.2.0/charts/kube-state-metrics/values.yaml),
  [Grafana values 15.5.3](https://github.com/grafana-community/helm-charts/blob/grafana-15.5.3/charts/grafana/values.yaml).
* [Spring metrics](https://docs.spring.io/spring-boot/reference/actuator/metrics.html),
  [management SSL](https://docs.spring.io/spring-boot/reference/actuator/monitoring.html),
  [Resilience4j](https://resilience4j.readme.io/docs/micrometer/).
* [Gateway 1.10](https://gateway.envoyproxy.io/v1.10/tasks/observability/gateway-observability/),
  [proxy](https://gateway.envoyproxy.io/v1.10/tasks/observability/proxy-metric/),
  [etcd 3.6](https://etcd.io/docs/v3.6/metrics/),
  [NATS chart](https://github.com/nats-io/k8s/tree/main/helm/charts/nats),
  [exporter](https://github.com/nats-io/prometheus-nats-exporter).
  Exact NATS 1.3.9 templates and patch-specific runtime series require manual verification.
