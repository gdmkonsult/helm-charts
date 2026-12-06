#!/usr/bin/env bash
# Regression checks for n8n's container-memory-derived heap cap and auth-proxy
# cookie secret wiring.
set -euo pipefail

chart=charts/n8n
render() {
  helm template n8n-runtime-check "$chart" \
    --set global.domain=runtimecheck.invalid "$@" 2>/dev/null
}

assert_rendered() {
  local rendered=$1 expected=$2 label=$3
  if [[ "$rendered" != *"$expected"* ]]; then
    echo "FAIL $label: missing '$expected'" >&2
    exit 1
  fi
}

standard=$(render --set size=standard)
assert_rendered "$standard" 'value: "--max-old-space-size=3584"' \
  "standard profile heap cap (4Gi container)"

premium_plus=$(render --set size=premium-plus)
assert_rendered "$premium_plus" 'value: "--max-old-space-size=7680"' \
  "premium-plus main heap cap (8Gi container)"
assert_rendered "$premium_plus" 'value: "--max-old-space-size=3584"' \
  "premium-plus worker heap cap (4Gi container)"

custom=$(
  render \
    --set-string config.nodeOptions='--trace-warnings --max-old-space-size=8196'
)
assert_rendered "$custom" \
  'value: "--trace-warnings --max-old-space-size=3584"' \
  "preserve custom flags while clamping the heap"

auth=$(
  render \
    --set authProxy.enabled=true \
    --set-string authProxy.cookieSecret=stable-cookie
)
assert_rendered "$auth" 'AUTH_PROXY_COOKIE_SECRET: "stable-cookie"' \
  "persisted cookie Secret"
assert_rendered "$auth" '--cookie-secret=$(AUTH_PROXY_COOKIE_SECRET)' \
  "auth-proxy reads the cookie Secret through env"
assert_rendered "$auth" 'key: AUTH_PROXY_COOKIE_SECRET' \
  "auth-proxy env references the cookie Secret key"

echo "OK   n8n runtime settings"
