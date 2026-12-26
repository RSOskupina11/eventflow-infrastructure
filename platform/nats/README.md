# Private EventFlow JetStream

Manual releases only. Gateway and etcd pipelines do not manage NATS. Use the official nats chart **1.3.9**, release **nats** independently in eventflow and eventflow-prod. The official chart defaults supply startup, liveness and readiness probes. Both environments use one broker, file-backed JetStream and managed-csi (2 GiB dev, 4 GiB prod). This has no failover. Plan downtime for restarts. The application creates its own stream with a smaller 256 MiB budget.

Each namespace needs its own nats-tls Secret (tls.crt, tls.key) and nats-auth Secret (NATS_USER, NATS_PASSWORD). Use unique high-entropy values, separate private CAs, and certificates covering nats.<namespace>.svc.cluster.local. The rendered broker configuration references environment variables. No credentials belong in chart values. The client needs the matching credentials in invitation-runtime and ca.crt in invitation-nats-ca. Use the Invitation Service RUNBOOK.md for first provisioning. Keep the CA private key offline. This dedicated broker has one authenticated principal with JetStream administration privileges. Introduce separate least-privilege accounts before adding other clients.

Run from the infrastructure root. Review context, namespace, storage and rendered output first. For prod set E=prod and NS=eventflow-prod together and obtain production approval. Use Helm 3 for --atomic.

```bash
E=dev
NS=eventflow
CHART=https://nats-io.github.io/k8s/helm/charts/
helm template nats nats --repo "$CHART" --version 1.3.9 -n "$NS" -f "platform/nats/values-$E.yaml"
helm upgrade --install nats nats --repo "$CHART" --version 1.3.9 -n "$NS" -f "platform/nats/values-$E.yaml" --atomic --wait --timeout 5m
helm status nats -n "$NS"
kubectl -n "$NS" rollout status statefulset/nats
kubectl -n "$NS" get svc/nats,pvc
kubectl -n "$NS" logs statefulset/nats --since=15m
```

Only the client port belongs on the private ClusterIP. Never route broker or monitoring traffic through Envoy. Restrict pod network access using the cluster's existing controls. Before maintenance pause invitation sends, check unresolved PROCESSING jobs and preserve PVC snapshots. Coordinate broker and client restarts for credential rotation. Stage trust changes before certificate expiry. Do not delete the PVC to recover from outages. Check broker logs, DNS, disk, TLS and authentication first. After any restore, reconcile the database outbox and DELIVERY_UNKNOWN records before enabling sends. Never roll back invitation receipts independently of provider reconciliation.

References include [NATS Kubernetes deployment](https://docs.nats.io/running-a-nats-service/nats-kubernetes) and the [pinned chart](https://github.com/nats-io/k8s/tree/nats-1.3.9/helm/charts/nats).
