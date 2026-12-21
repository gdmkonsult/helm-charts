## Switching between stable and Flow images

The image tag for the Eneo backend, frontend, ARQ worker, Celery worker, and
Celery beat is controlled by `appVersion` in `Chart.yaml`. It is deliberately
not derived from the Helm release name or pod name.

### Stable release

Set `appVersion` to the released Eneo version, for example:

```yaml
appVersion: "2.1.1"
```

Keep the Flow-only processes disabled unless the selected image explicitly
supports them:

```yaml
celeryWorker:
	enabled: false
celeryBeat:
	enabled: false
```

### Upgrading to Eneo 2.2

The chart emits both the legacy `INTRIC_BACKEND_*` frontend variables and the
new `ENEO_BACKEND_*` names so 2.1 and 2.2 images remain supported during the
transition. It also emits both `FEDERATION_PER_TENANT_ENABLED` and its
replacement, `FEDERATION_ENABLED`.

Eneo 2.2 introduces a guarded migration for legacy File/Icon content. Existing
content remains readable while the worker reports `waiting_for_capacity`. Check
the worker log for the required cumulative bytes, reserve sufficient PostgreSQL
payload, WAL, and safety headroom, then set the acknowledgement in release
values to at least the reported number:

```yaml
config:
  fileIconBackfillInlineCapacityAck: "<required-bytes>"
```

Do not raise this value without confirming storage capacity. The default `0`
intentionally leaves the migration paused. Eneo 2.2 continues to use the ARQ
worker entrypoint and does not recognize the Flow-only Celery switches, so keep
`celeryWorker.enabled` and `celeryBeat.enabled` disabled for this release.

### Object storage (Eneo 2.3+)

To store files on an in-cluster RustFS instance from llmportal (S3-lagring),
connect it in **Admin > File storage** with endpoint
`https://<app>-io.<namespace>.svc.cluster.local:9000`, region `us-east-1`,
path-style addressing and an access key from llmportal.

Eneo trusts the instance's private CA automatically: at install/upgrade the
chart looks up the RustFS server certificates in its namespace (Secrets
`*-server-tls` labelled `app.kubernetes.io/name=rustfs`,
`app.kubernetes.io/managed-by=rustfs-operator`), bundles their `ca.crt` into
ConfigMap `<fullname>-object-content-ca`, mounts it into backend, workers and
the migration job and sets `OBJECT_CONTENT_CA_BUNDLE`. Without RustFS in the
namespace nothing is rendered.

Because the lookup runs when the chart renders, a RustFS instance created
after Eneo needs one re-render. llmportal does that itself: it changes
`config.objectContentCaRevision` (ignored by the chart) when the namespace's
RustFS CAs change, and Reloader restarts the pods if the bundle changed.

Overrides:

```yaml
config:
  objectContentCaSecret: my-ca-secret     # trust ca.crt of this Secret only
  objectContentCaAutoDetect: false        # no automatic CA
```

Plain-HTTP endpoints are not supported by this chart.

### Upgrading to Eneo 2.4

Eneo 2.4 changes what the operator has to provide. The chart handles the
mechanical parts; the rest is a checklist.

**MobilityGuard is gone.** 2.4 removed the `mobilityguard_*` settings and
replaced them with the `OIDC_*` names. The backend refuses to start while a
`MOBILITYGUARD_*` variable is set without its `OIDC_*` replacement
(`removed_env.check_removed_variables` calls `sys.exit(1)`), so the chart no
longer renders those keys. A release that still has them in
`<release>-secrets` keeps them until the next upgrade rewrites the secret —
remove them there if the release still uses MobilityGuard.

**`TRUSTED_PROXY_COUNT` is now set.** 2.4 resolves the client address from
the N-th `X-Forwarded-For` entry from the right, where 2.3 counted from
N+1. The chart sets `config.trustedProxyCount` to `1`, which is correct for
the chart's own ingress: Traefik is the only proxy in front of the backend
and it replaces the incoming header, so the header holds exactly one entry.
Raise it only if another proxy (a load balancer in front of Traefik) appends
to the header as well — never higher than the real proxy count, or the
backend trusts a client-supplied address. With the value left at `0` the
backend falls back to the socket peer (the Traefik pod IP) for every
request, which puts every client in one bucket for the per-IP rate limits
and records the proxy IP in the audit log.

**`UPLOAD_TMP_DIR` must be on a local filesystem.** 2.4 keeps each process's
working files in `eneo-scratch/proc-<id>` under `UPLOAD_TMP_DIR` and takes
an exclusive `flock` on a lock file there to tell live directories from
abandoned ones. Upstream states that a directory shared between hosts over a
network filesystem is not supported. The chart therefore mounts a node-local
`emptyDir` over `/tmp/eneo-scratch` on the backend and the worker, while the
shared-tmp PVC stays mounted at `/tmp` for `job-staging/` — the backend
writes a staged upload there and the worker reads it, so it has to stay
shared. Size the local directory with `backend.scratchSizeLimit` and
`worker.scratchSizeLimit` (10 GiB by default).

**Question logs are emptied and audit rows lose their names.** Migration
`202611090600` clears every stored question log and deletes logs nothing
references; `202611091000` removes the file names from audit rows. Export
the audit log *before* upgrading if you still need those names.

**Plan for downtime.** Migration `202611091200` rewrites every `sessions`
row under a lock, and several migrations build indexes concurrently. The
backend's `init-db` container runs the migrations on startup, so the upgrade
takes as long as the migration set. If `init-db` is interrupted, run it
again.

**Object storage must not keep versions.** 2.4 refuses to start the backend
and the worker unless the bucket grants `GetBucketVersioning`,
`GetBucketObjectLockConfiguration` and `ListBucketVersions`, versioning was
never enabled (not even suspended) and Object Lock is off. A bucket that
keeps versions raises `ObjectStoreKeepsVersionsError`. Deployments without
an object-storage connection are unaffected.

**New optional settings**, all off by default and not set by the chart:
`BROWSER_SESSION_ENABLED`, `BROWSER_SESSION_MAX_AGE` (must be at least
`JWT_EXPIRY_TIME`) and `WEB_APP_ENABLED` (needs `BROWSER_SESSION_ENABLED`).
The chart sets `DEFAULT_TIMEZONE` from `global.timeZone`, the same value it
already passes as the `TZ` env, so the model's notion of "today" follows the
container's clock.

**`FEDERATION_PER_TENANT_ENABLED` is deprecated.** The chart now renders
only `FEDERATION_ENABLED`; both names are read by 2.3 and 2.4, and 2.4 logs
a deprecation warning for the old one. The value comes from the same
`config.federationPerTenantEnabled` setting, so the behaviour is unchanged.

### Upgrading to a new major/minor version (2.2 → 2.3, 2.3 → 3.0, ...)

Before bumping `appVersion` across a minor or major boundary, read the
operator-facing change lists — the GitHub release notes alone do not cover
operator actions:

1. **https://eneo.ai/versioner.html** — Swedish release notes with a
   "Viktig förändring – kräver åtgärd!" section per version (operator
   actions, removed variables, migration steps). Updated after the release;
   check it again a few days later if the new version is not listed yet.
2. **https://docs.eneo.ai/guides/upgrade-X-Y-0** — the step-by-step upgrade
   guide for the target version (e.g. `upgrade-2-2-0`).
3. **`frontend/packages/whats-new/releases.json`** at the release tag in the
   eneo repo — the machine-readable source behind versioner.html; also the
   file whose missing `date` failed the v2.3.0 image build.
4. **`docs/deployment/`** at the release tag — env templates
   (`env_backend.template`), `TOOL_RUNTIME.md`, `OBJECT_CONTENT.md` and
   `README.md` describe new/removed environment variables and services.

Then diff the chart's emitted variables against the new
`env_backend.template` and remove anything the new version no longer reads
(2.3 dropped `USING_CRAWL`, `USING_IMAGE_GENERATION`, `TAVILY_API_KEY` and
`FLUX_API_KEY`; 2.2 renamed `INTRIC_*` to `ENEO_*`).

### Upgrading to Eneo 2.3

Eneo 2.3 derives API key hashes from `API_KEY_HASH_SECRET` instead of
`JWT_SECRET`. The chart generates it once in `<release>-secrets` and preserves
it on upgrades, so existing API keys keep resolving. Set
`secrets.apiKeyHashSecret` only when migrating a deployment whose API keys
were hashed with a specific `JWT_SECRET` you intend to rotate.

Release images publish without the `v` prefix (`2.3.0-rc.6`, not `v2.3.0`).
The stable updater picks the newest GitHub release tag, which can be a final
release whose image build failed (as with `v2.3.0`); if pods hit
ImagePullBackOff, pin `appVersion` to the newest tag with published images.

### Flow preview

Set `appVersion` to a commit-pinned Flow image tag (`<branch>-<sha7>`), for
example:

```yaml
appVersion: "feature-flows-and-builder-3704a79fd252"
```

Do not use the bare branch tag (e.g. `refactor-flows-tidy-ai-builder`): it is
rebuilt on every push, so nodes that pull it later (rescheduling, node loss)
silently get a different build than the rest of the release. The
`feature/flows-and-builder` branch carries Flows on top of develop (2.2+).

Enable both Flow execution processes in the release values:

```yaml
celeryWorker:
	enabled: true
celeryBeat:
	enabled: true
```

Both are required: `celery-worker` runs the image's `task-execution-worker`
(`flows.execute`) and `celery-beat` runs `task-maintenance-worker`, which
reconciles stale runs, redispatches, review checkpoints, and audit/webhook
outbox work. Without them, Flow runs can remain queued or fail to self-heal
after an interruption. Despite the names they are ARQ processes; the chart sets
their `command`, since `run.sh` ignores `RUN_AS_CELERY_*`.

Flow images built from develop refuse to start while retired settings differ
from their old default. Set this in the release values of Flow releases:

```yaml
config:
  tenantWorkerSemaphoreTtlSeconds: "39600"
```

### API key hashes and `API_KEY_HASH_SECRET`

Eneo hashes API keys with HMAC-SHA256 over a secret. Up to Eneo 2.3 that
secret was `JWT_SECRET`; from chart 1.0.213 the chart writes a separate
`API_KEY_HASH_SECRET` into `<release>-secrets` and Eneo prefers it
(`settings.api_key_hash_secret or settings.jwt_secret`).

The chart generates `API_KEY_HASH_SECRET` **once** and preserves it on later
upgrades, but a release that predates the key has none: the first upgrade to
chart 1.0.213 or later generates a **random** value, the hash secret changes,
and every stored `api_keys_v2.key_hash` stops matching. Eneo has no rehash
routine, so all existing API keys fail with 401 and must be reissued.

To keep existing keys working, pin the hash secret to the release's current
`JWT_SECRET` in the release values before upgrading:

```yaml
secrets:
  apiKeyHashSecret: "<the release's current JWT_SECRET>"
```

The value is then identical to what Eneo used before, so stored hashes keep
validating. Do this for every release whose secret has no
`API_KEY_HASH_SECRET` yet.

### Apply a switch

Change `Chart.yaml` and the release values, then validate and upgrade the same
Helm release:

```bash
helm lint charts/eneo

helm template <release> charts/eneo \
	--namespace <namespace> \
	--set-string global.domain=<domain> \
	-f <release-values.yaml>

helm upgrade <release> charts/eneo \
	--namespace <namespace> \
	-f <release-values.yaml> \
	--wait
```

Use `helm upgrade --install` instead of `helm upgrade` when the release may not
exist yet. The namespace, domain, and release name must remain the same when
switching an existing installation so that the existing database and generated
secrets are reused.

The chart runs database migrations as a pre-install/pre-upgrade hook before the
application workloads are rolled out. Review the rendered image tags and the
Celery resources before applying a switch:

```bash
helm template <release> charts/eneo \
	--namespace <namespace> \
	--set-string global.domain=<domain> \
	-f <release-values.yaml> \
	| grep -E 'image:|name: eneo-(celery-worker|celery-beat)|RUN_AS_CELERY'
```

### Roll back

Use Helm history to identify the previous revision and roll back the release:

```bash
helm history <release> --namespace <namespace>
helm rollback <release> <revision> --namespace <namespace> --wait
```

Do not switch only the frontend or only the backend image. All application
images come from `Chart.yaml.appVersion` and must stay on the same channel.

## Tool runtime (Eneo 2.3.0 and later)

Only chart 1.0.202 and later (Eneo 2.3.0+) contain the runtime; older charts
ignore `toolRuntime.enabled`. llmportal refuses to enable it on such releases.

`toolRuntime.enabled: true` deploys `ghcr.io/eneo-ai/eneo-tool-runtime` (same
`appVersion` as the backend), which serves the **Ask a file**, **Create a
file**, **Charts** and **Compute** Functions. Off by default; not available on
Flow `appVersion`s.

### Choosing functions

`toolRuntime.enabled: true` turns on all four. To turn on only some, set them
individually; a boolean under `toolRuntime.functions` wins over `enabled`:

```yaml
toolRuntime:
  functions:
    fileAnalysis: true   # Ask a file  (/mcp/file-analysis)
    fileCreation: false  # Create a file (/mcp/file-creation, /templates/*)
    charts: true         # Charts      (/mcp/charts)
    compute: false       # Compute     (/mcp/compute)
```

The runtime is deployed when at least one function is on. The runtime process
always serves every endpoint, so an nginx `gateway` sidecar owns port 3010 and
forwards only the enabled functions (plus `/health/*` and `/diagnostics`); the
others return 404 even with a valid token. No change in Eneo is needed. Eneo's
**Admin > Tools** still decides per space and assistant. Upgrading an existing
`enabled: true` release changes nothing: all four stay on.

Enabling it adds `TOOL_RUNTIME_URL` and `FILE_REFERENCE_BASE_URL` to the
configmap and a generated `TOOL_RUNTIME_TOKEN` to the secret, so backend and
worker roll automatically. It also adds a NetworkPolicy: only this release's
backend and worker may call the runtime, and the runtime may only reach this
release's backend and DNS.

- Resources: limit 2 CPU / 2 GiB, request 50m / 128 Mi, matching upstream's
  reference stack. `/tmp` is a 512 Mi memory-backed `emptyDir` counted in that
  limit. Concurrency uses upstream defaults; override in `toolRuntime.env` and
  raise the memory limit with it.
- Scheduled only on nodes with kernel > 6 (NFD label), where Landlock confines
  both files and TCP. `TOOL_RUNTIME_REQUIRE_CONFINEMENT=true` makes the pod
  refuse to start otherwise.
- Verify: the start-up log line shows `"confinement":{"files":true,"tcp":true}`,
  and **Admin > Tools** in Eneo shows the runtime as connected.
- `FILE_REFERENCE_BASE_URL` becomes the in-cluster backend address, which also
  applies to signed file links handed to external MCP servers.

Then turn the Functions on in Eneo under **Admin > Tools > Functions**.

## Crawler worker (Eneo 2.3.0 and later)

Eneo 2.3 moved website crawls to their own queue, `arq:crawler`, which only a
worker started with `WORKER_ROLE=crawler` consumes. Charts before 1.0.204 ran
2.3 without it, so crawls queued and never ran. From 1.0.204 the chart deploys
`<release>-crawler-worker` whenever `appVersion` is 2.3.0 or later (never on
Flow tags, whose images ignore `WORKER_ROLE`), and pins the existing worker to
`WORKER_ROLE=general`.

- `/tmp` is a private `emptyDir` (`crawlerWorker.tmpSizeLimit`, 10 Gi), never
  the `shared-tmp` PVC: on start-up the crawler deletes every orphaned crawl
  directory in `/tmp`.
- `terminationGracePeriodSeconds: 70` and an `arq --check` liveness probe,
  as in upstream's Compose stack.
- Crawl jobs already queued in `arq:crawler` are picked up once it runs.

## Redis password and NetworkPolicies (1.0.204 and later)

Eneo deserializes ARQ jobs from Redis with pickle, so anyone who can write to
Redis can run code in the worker, which holds every secret of the release.

- Redis requires `REDIS_PASSWORD`, generated once in `<release>-secrets` and
  read by every Eneo process through `envFrom` (supported since Eneo 2.2,
  including Flow builds). Redis restarts on the upgrade (`Recreate`); expect a
  few seconds of Redis errors while backend and workers roll.
- `networkPolicy.enabled` (default `true`):
  - Redis accepts connections only from pods of the same release.
  - Postgres accepts connections from the same namespace (the customer's own
    releases, including `copyFrom` clones), from the CNPG operator
    (`networkPolicy.cnpgOperatorNamespace`, `cnpg-system`), and on the metrics
    port 9187 from anywhere.
