# n8n Helm Chart

A Helm chart for deploying [n8n](https://n8n.io/) workflow automation on Kubernetes.

## Components

- **n8n main** — The main n8n server instance
- **n8n runner** — External task runner for code execution
- **PostgreSQL** — Database backend (via CloudNativePG operator)

## Prerequisites

- Kubernetes 1.24+
- Helm 3.x
- [CloudNativePG operator](https://cloudnative-pg.io/) installed (for PostgreSQL)
- cert-manager (for TLS)
- Traefik ingress controller (or change `ingress.className`)

## Installation

```bash
helm install n8n ./charts/n8n \
  --namespace n8n \
  --create-namespace \
  --set global.domain=n8n.example.com
```

## Configuration

| Parameter | Description | Default |
|---|---|---|
| `global.domain` | Domain name for n8n (required) | `""` |
| `main.enabled` | Enable main n8n instance | `true` |
| `main.replicaCount` | Number of main replicas | `1` |
| `main.image.repository` | Main image repository | `ghcr.io/gdmkonsult/n8n` |
| `main.image.tag` | Main image tag | `v1.123.6` |
| `main.service.port` | Main service port | `5678` |
| `main.persistence.enabled` | Enable data persistence | `true` |
| `main.persistence.size` | PVC size | `10Gi` |
| `runner.enabled` | Enable task runner | `true` |
| `runner.replicaCount` | Number of runner replicas | `1` |
| `runner.image.repository` | Runner image repository | `n8nio/runners` |
| `runner.image.tag` | Runner image tag | `1.123.6` |
| `postgres.enabled` | Enable PostgreSQL | `true` |
| `postgres.instances` | Number of PostgreSQL instances | `1` |
| `postgres.database` | Database name | `n8n` |
| `postgres.workflowDatabase` | Separate workflow database for customer use (empty = disabled) | `n8n_workflow` |
| `postgres.workflowUser` | Login role owning the workflow database | `n8n_workflow` |
| `postgres.workflowPassword` | Workflow role password (auto-generated if empty) | `""` |
| `postgres.storage.size` | PostgreSQL storage size | `20Gi` |
| `postgres.guards.statement_timeout` | Max statement runtime for the instance. Guards against a runaway query OOM-killing the container (which takes the database down). `""` disables it. | `"5min"` |
| `postgres.guards.idle_in_transaction_session_timeout` | Max time a session may sit idle in a transaction | `"60s"` |
| `postgres.guards.log_min_duration_statement` | Log statements slower than this (ms) | `"1000"` |
| `postgres.guards.log_min_error_statement` | Log statements that raise an error | `"error"` |
| `postgres.guards.temp_file_limit` | Max disk a single query may use for temp files | `"2GB"` |
| `postgres.workflowRoleStatementTimeout` | Per-role `statement_timeout` for the customer workflow role (Postgres nodes in n8n workflows). `""` leaves the role without its own limit. | `"60s"` |
| `files.persistence.enabled` | Mount a PVC at `/files` and unlock n8n's filesystem file nodes (`N8N_RESTRICT_FILE_ACCESS_TO=/files`). Shared RWX between main and workers. Disabling after enable deletes the PVC and its data. | `false` |
| `files.persistence.size` | Filespace PVC size | `5Gi` |
| `files.persistence.storageClass` | StorageClass (empty = cluster default) | `""` |
| `ingress.enabled` | Enable ingress | `true` |
| `ingress.className` | Ingress class name | `traefik` |
| `ingress.tls.enabled` | Enable TLS | `true` |
| `config.timezone` | Timezone | `Europe/Stockholm` |
| `config.runners.enabled` | Enable external runners | `true` |
| `secrets.encryptionKey` | n8n encryption key (auto-generated) | `""` |
| `secrets.runnerToken` | Runner auth token (auto-generated) | `""` |
| `inferens.enabled` | Auto-provision GDM inference credential in n8n | `false` |
| `inferens.apiKey` | API key used for GDM inference credential | `""` |
| `inferens.endpoint` | OpenAI-compatible inference base URL | `""` |
| `inferens.credentialName` | Credential name created in n8n | `"GDM Inference"` |
| `inferens.defaultModel` | Optional default model hint in credential | `""` |
| `mcp.enabled` | MCP feature toggle value (set by llmportal n8n form) | `false` |

## Secrets

The chart auto-generates `encryptionKey` and `runnerToken` on first install and preserves them across upgrades. You can also set them explicitly in your values file.

When `inferens.enabled=true`, you must also set:

- `secrets.adminEmail`
- `secrets.adminPassword`
- `inferens.apiKey`

The chart then runs a bootstrap sidecar that logs into n8n and creates/updates an OpenAI-compatible credential pointing at the configured inference endpoint.

If you use llmportal's n8n application form, `mcp.enabled` is also written from the MCP switch. Keep `mcp.enabled` disabled unless inference/GDM models are enabled for the organization.

## Workflow database

The chart provisions a separate PostgreSQL database (`n8n_workflow`) owned by a
dedicated login role (`n8n_workflow`) alongside n8n's internal database. This
gives customers credentials they can use from Postgres nodes in n8n workflows
without access to n8n's own database.

- The password is auto-generated on first install and preserved across upgrades
  (same mechanism as `secrets.encryptionKey`).
- A `post-install`/`post-upgrade` hook Job creates the role and database
  idempotently and keeps the role password in sync with the chart secret.
- Connection details are published in the `<release>-secrets` Secret under
  `WORKFLOW_DB_HOST`, `WORKFLOW_DB_PORT`, `WORKFLOW_DB_NAME`,
  `WORKFLOW_DB_USER` and `WORKFLOW_DB_PASSWORD`.
- Set `postgres.workflowDatabase: ""` to disable provisioning.

## Database guard rails

The Postgres instance runs with a `statement_timeout` and a few related
settings (`postgres.guards`). They exist because a single runaway query can
otherwise grow until the cgroup OOM-kills the container: the OOM kill takes
the postmaster down with it, and with `postgres.instances: 1` that is a full
database outage for the tenant, not just a slow query.

- The guards are rendered into the CNPG Cluster on top of any
  `postgres.postgresql` parameters, so they apply to every tenant even when
  the tenant passes its own parameter set.
- A tenant value for the same key wins over the guard, and a guard set to `""`
  is left out entirely.
- The customer-facing workflow role (`postgres.workflowUser`) gets its own,
  tighter `statement_timeout` (`postgres.workflowRoleStatementTimeout`), since
  it runs customer SQL from n8n workflows.
- Changing these parameters makes CloudNativePG roll the instance once to
  apply them, so schedule the upgrade like any other database change.

## Upgrading

```bash
helm upgrade n8n ./charts/n8n --namespace n8n
```
