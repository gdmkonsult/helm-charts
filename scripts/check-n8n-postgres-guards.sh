#!/usr/bin/env bash
# Regression checks for the Postgres guard rails in the n8n chart.
#
# A single runaway query (e.g. a jsonb cast + containment scan over
# execution_data) used to grow until the cgroup OOM-killed the container. That
# takes the postmaster down with it, and with a single Postgres instance that
# is a full database outage for the tenant. The guards must therefore always
# end up in the CNPG Cluster, also when a tenant passes its own
# postgres.postgresql parameters.
set -euo pipefail

chart=charts/n8n

render() {
  helm template n8n-guard-check "$chart" \
    --set global.domain=guardcheck.invalid "$@" 2>/dev/null
}

# The CNPG Cluster document only (the workflow bootstrap Job renders SQL that
# also mentions statement_timeout).
cluster_doc() {
  python3 -c '
import sys
for doc in sys.stdin.read().split("\n---\n"):
    if "kind: Cluster" in doc and "postgresql.cnpg.io" in doc:
        print(doc)
'
}

assert_rendered() {
  local rendered=$1 expected=$2 label=$3
  if [[ "$rendered" != *"$expected"* ]]; then
    echo "FAIL $label: missing '$expected'" >&2
    exit 1
  fi
}

assert_absent() {
  local rendered=$1 unexpected=$2 label=$3
  if [[ "$rendered" == *"$unexpected"* ]]; then
    echo "FAIL $label: unexpected '$unexpected'" >&2
    exit 1
  fi
}

base=$(render | cluster_doc)
assert_rendered "$base" 'statement_timeout: "5min"' "instance statement_timeout"
assert_rendered "$base" 'idle_in_transaction_session_timeout: "60s"' \
  "idle_in_transaction_session_timeout"
assert_rendered "$base" 'log_min_duration_statement: "1000"' \
  "log_min_duration_statement"
assert_rendered "$base" 'log_min_error_statement: "error"' \
  "log_min_error_statement"
assert_rendered "$base" 'temp_file_limit: "2GB"' "temp_file_limit"

# Tenant parameters must survive and must not drop the guards.
tenant=$(render \
  --set-string postgres.postgresql.archive_mode=on \
  --set-string postgres.postgresql.max_connections=200 | cluster_doc)
assert_rendered "$tenant" 'archive_mode: "on"' "tenant parameter kept"
assert_rendered "$tenant" 'max_connections: "200"' "tenant parameter kept"
assert_rendered "$tenant" 'statement_timeout: "5min"' \
  "guards kept when the tenant passes its own parameters"

# A tenant may override a guard, and a tenant value for the same key wins.
assert_rendered \
  "$(render --set-string postgres.guards.statement_timeout=10min | cluster_doc)" \
  'statement_timeout: "10min"' "guard overridable"
assert_rendered \
  "$(render --set-string postgres.postgresql.statement_timeout=90s | cluster_doc)" \
  'statement_timeout: "90s"' "tenant value wins over guard"

# A guard set to "" is left out entirely.
assert_absent \
  "$(render --set-string postgres.guards.statement_timeout= | cluster_doc)" \
  'statement_timeout' "guard removable"

# The customer workflow role gets its own, tighter limit.
workflow=$(render)
assert_rendered "$workflow" \
  "SELECT format('ALTER ROLE %I SET statement_timeout = %L'" \
  "workflow role statement timeout"
assert_rendered "$workflow" 'value: "60s"' "workflow role timeout value"

echo "OK   n8n postgres guards"
