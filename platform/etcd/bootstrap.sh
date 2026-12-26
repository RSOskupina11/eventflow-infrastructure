#!/usr/bin/env bash
# One-time bootstrap for a new PVC. Never enable shell tracing here.
set -euo pipefail
secrets="${1:?absolute path to protected provisioning directory}"
[[ "$secrets" == /* ]]
for account in root {sync,user,event,guest,invitation}-{dev,prod}; do
  [[ -s "$secrets/$account" ]] || { echo "Missing file for $account"; exit 1; }
done

local_etcd() {
  kubectl -n eventflow-config exec -i etcd-0 -- /usr/local/bin/etcdctl \
    --endpoints=https://127.0.0.1:2379 --cacert=/tls/ca.crt "$@"
}

add_account() {
  # Pass a single line to etcdctl through stdin. Keep passwords out of process arguments.
  { cat "$secrets/$1"; printf '\n'; } | local_etcd user add "$1" --interactive=false
}

add_account root
local_etcd user grant-role root root
for env in dev prod; do
  for account in sync user event guest invitation; do
    identity="$account-$env"
    add_account "$identity"
    local_etcd role add "$identity"
    prefix="/eventflow/$env/"
    if [[ "$account" == sync ]]; then
      local_etcd role grant-permission "$identity" readwrite "$prefix" --prefix
    else
      local_etcd role grant-permission "$identity" read "$prefix$account/" --prefix
    fi
    local_etcd user grant-role "$identity" "$identity"
  done
done
local_etcd auth enable
echo "Authentication enabled. Verify status before opening the listener."
