#!/usr/bin/env bash
# Manual only. Use the dev user-service port-forward in RUNBOOK.md.
set -euo pipefail
set +x
read -rsp 'Short-lived dev profile:read JWT: ' token
echo
[[ "$token" =~ ^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$ ]] || exit 1

# Closed loop with bounded concurrency. No redirects, retries, response bodies or token arguments.
profile_reads() {
  local end=$1 status failures=0 count=0
  while (( SECONDS < end )); do
    status=$(printf 'Authorization: Bearer %s\n' "$token" |
      curl -q --noproxy '*' -sS --max-time 4 --header @- --output /dev/null \
        --write-out '%{http_code}' http://127.0.0.1:18081/api/users/me)
    case "$status" in
      200) ;;
      5??) failures=$((failures+1))
           if (( failures >= 3 )); then echo 'Repeated server errors, stopping.' >&2; return 1; fi ;;
      *) echo "Unexpected HTTP $status, stopping." >&2; return 1 ;;
    esac
    count=$((count+1))
    sleep 0.25
  done
  printf 'Requests %d, HTTP 5xx %d\n' "$count" "$failures"
}

echo 'Warm-up (2 minutes)'
profile_reads "$((SECONDS+120))"
echo "Measurement starts $(date -u +%FT%TZ)"
profile_reads "$((SECONDS+360))"
echo "Measurement ends $(date -u +%FT%TZ)"
unset token
