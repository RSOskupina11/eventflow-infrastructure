## Centralized Configuration

EventFlow uses a dedicated etcd instance deployed
to Azure Kubernetes Service through Helm.

The server provides persistent key-value storage,
prefix-based access control and configuration
watch notifications.

### Key naming convention

/eventflow/{environment}/{service}/{setting}

Example:

/eventflow/dev/user-service/registration/enabled

### Deployment

```bash
helm upgrade --install etcd ./helm/etcd \
  --namespace eventflow \
  --wait \
  --timeout 5m
```

### Security

- Internal ClusterIP connectivity
- TLS-encrypted client connections
- Dedicated read-only application accounts
- Prefix-based authorization
- Credentials managed through Kubernetes Secrets
- No application credentials stored in etcd

The deployment uses a single etcd member with
persistent Azure Disk storage. It does not provide
etcd cluster-level high availability.