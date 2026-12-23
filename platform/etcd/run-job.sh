#!/usr/bin/env bash
set -euo pipefail
export TARGET_ENV="${1:?dev or prod}"
export JOB="${2:-etcd-sync-$(date +%s)}"
case "$TARGET_ENV" in
  dev) namespace=eventflow ;;
  prod) namespace=eventflow-prod ;;
  *) exit 2 ;;
esac
[[ "$JOB" =~ ^etcd-sync-[0-9-]+$ ]]
python3 platform/etcd/sync.py "$TARGET_ENV" "config/$TARGET_ENV"
kubectl -n "$namespace" create configmap "$JOB" \
  --from-file=platform/etcd/sync.py --from-file="config/$TARGET_ENV"
trap 'kubectl -n "$namespace" delete configmap "$JOB" --ignore-not-found' EXIT
envsubst '${JOB} ${TARGET_ENV}' < platform/etcd/job.yaml | kubectl -n "$namespace" create -f -
kubectl -n "$namespace" wait --for=condition=complete --timeout=180s "job/$JOB" || {
  kubectl -n "$namespace" logs "job/$JOB" || true
  exit 1
}
kubectl -n "$namespace" logs "job/$JOB"
