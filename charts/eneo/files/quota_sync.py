"""Keep the Eneo tenant storage quota in step with the Postgres volume.

Eneo enforces ``tenants.quota_limit`` before it publishes a crawled page
(``ensure_quota_capacity``), while the disk is only grown by the platform's
volume resizer. Since Eneo 2.2 the crawler stopped at the quota long before
the disk filled, and nothing connected the two numbers.

This job closes that gap for the tenants of a deployment: it reads each
tenant's quota and retained bytes, compares the quota with the room the
volume can back, and raises the quota when the quota is the binding
constraint. It never lowers a quota and never touches a tenant whose quota is
not the reason its crawls fail.

The physical/logical ratio matters. The quota counts logical bytes (page
text plus chunk text plus embedding bytes) while the volume holds physical
bytes (TOAST, indexes, dead tuples). On a real deployment the measured ratio
was about 1.9, so a quota equal to the volume size would let the database
fill the disk before the quota stops the crawler. The quota is therefore
capped at a fraction of the volume.

Safety rules:
- Read-only against Postgres; the only write is the sysadmin tenant update.
- The quota only ever grows, in whole GiB steps, and never past the cap.
- A failed tenant update is logged and the run continues with the next tenant.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import urllib.error
import urllib.request

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("quota-sync")

GIB = 1024**3

# The share of the Postgres volume the logical quota may occupy. The rest is
# headroom for TOAST, indexes, MVCC garbage and the WAL, so the database
# cannot fill the volume before the quota stops the crawler.
#
# The platform's volume resizer grows the volume at 70% usage, which is
# reached before the quota at 80% of the volume, so the disk grows first and
# the quota follows it.
DEFAULT_QUOTA_FRACTION = 0.8

# Floor: never set a quota below this, even on a tiny volume.
MIN_QUOTA_BYTES = 5 * GIB

# A tenant that is well below its quota is not blocked by the quota, so its
# quota is left alone. The margin is the share of the quota that must remain
# free for the next publication to land: the crawler checks the quota per
# publication, so a quota equal to the usage stops the crawl.
AT_QUOTA_MARGIN = 0.05

# Physical bytes per logical byte used when the database holds too little data
# to measure the ratio. Measured on a real deployment it was about 1.9.
DEFAULT_PHYSICAL_RATIO = 1.9


def get_settings() -> dict:
    """Read the settings this job needs, with operator overrides."""
    return {
        "api_url": os.environ.get("ENEO_URL", "http://localhost:8000").rstrip("/"),
        "api_prefix": os.environ.get("API_PREFIX", "/api/v1"),
        "super_api_key": os.environ.get("ENEO_SUPER_API_KEY", ""),
        "postgres_host": os.environ.get("POSTGRES_HOST", ""),
        "postgres_port": os.environ.get("POSTGRES_PORT", "5432"),
        "postgres_user": os.environ.get("POSTGRES_USER", ""),
        "postgres_password": os.environ.get("POSTGRES_PASSWORD", ""),
        "postgres_db": os.environ.get("POSTGRES_DB", ""),
        # The volume size, as a Kubernetes quantity ("300Gi"). The chart
        # renders it from postgres.storage.size, the same value the platform's
        # volume resizer grows, so the quota follows the disk.
        "volume_size": os.environ.get("POSTGRES_VOLUME_SIZE", ""),
        "quota_fraction": float(
            os.environ.get("QUOTA_VOLUME_FRACTION", DEFAULT_QUOTA_FRACTION)
        ),
        "step_gib": int(os.environ.get("QUOTA_STEP_GIB", "10")),
        "dry_run": os.environ.get("QUOTA_SYNC_DRY_RUN", "false").lower()
        in ("true", "1", "yes"),
    }


def parse_quantity_bytes(value: str) -> int:
    """Parse a Kubernetes quantity such as "300Gi" into bytes.

    The chart only ever renders the sizes the platform's volume resizer
    writes, which are whole binary multiples ("50Gi", "300Gi"). Anything
    else is refused rather than guessed at, because a wrong bound would let
    the quota grow past the disk.
    """
    text = value.strip()
    units = {
        "Ki": 1024,
        "Mi": 1024**2,
        "Gi": 1024**3,
        "Ti": 1024**4,
        "Pi": 1024**5,
    }
    for suffix, factor in units.items():
        if text.endswith(suffix):
            number = text[: -len(suffix)]
            if not number.isdigit():
                break
            return int(number) * factor
    if text.isdigit():
        return int(text)
    raise RuntimeError(f"Cannot parse the volume size {value!r}")


def connect(settings: dict):
    """Open a read-only Postgres connection."""
    import psycopg2

    return psycopg2.connect(
        host=settings["postgres_host"],
        port=settings["postgres_port"],
        dbname=settings["postgres_db"],
        user=settings["postgres_user"],
        password=settings["postgres_password"],
        connect_timeout=10,
    )


def read_database_facts(conn) -> tuple[list[dict], float | None]:
    """Return every tenant with its quota and retained bytes, and the ratio.

    The retained bytes are summed per tenant in a subquery, so the blob rows
    are not fanned out over every user of the tenant. A join from tenants to
    users to blobs multiplies the sum by the user count. This mirrors Eneo's
    own retained_size_of_tenant_stmt, which counts every version of a
    document, not only the active one.

    The second value is the measured physical bytes per logical byte in this
    database. The quota counts logical bytes while the volume holds physical
    bytes; the difference is TOAST, indexes and dead tuples, and it is not a
    constant. It grows with the number of replaced versions and with how well
    autovacuum keeps up, so it is measured instead of assumed.

    Returns None for the ratio when the database is too small for it to mean
    anything, in which case the caller keeps the conservative default.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT t.id::text,
                   t.name,
                   t.quota_limit,
                   COALESCE(
                       (SELECT SUM(ib.size)
                          FROM info_blobs ib
                          JOIN users u ON u.id = ib.user_id
                         WHERE u.tenant_id = t.id),
                       0
                   ) AS retained_bytes
              FROM tenants t
             ORDER BY t.name
            """
        )
        tenants = [
            {
                "id": row[0],
                "name": row[1],
                "quota_limit": int(row[2]),
                "retained_bytes": int(row[3]),
            }
            for row in cur.fetchall()
        ]
        cur.execute(
            """
            SELECT pg_database_size(current_database()),
                   COALESCE((SELECT SUM(size) FROM info_blobs), 0)
            """
        )
        physical, logical = cur.fetchone()

    physical = int(physical or 0)
    logical = int(logical or 0)
    # Below this the ratio is dominated by fixed catalog overhead.
    ratio = None if logical < 1 * GIB else physical / logical
    return tenants, ratio


def api_request(settings: dict, method: str, path: str, body: dict | None = None):
    """Call the Eneo sysadmin API with the deployment super API key."""
    url = f"{settings['api_url']}{settings['api_prefix']}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "X-API-Key": settings["super_api_key"],
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = response.read()
    return json.loads(payload) if payload else None


def target_quota_bytes(settings: dict, physical_ratio: float, volume_bytes: int) -> int:
    """The largest logical quota the volume can back, in whole GiB.

    The volume holds physical bytes, of which only ``quota_fraction`` may be
    used by the database. The quota counts logical bytes, so the logical
    budget is the physical budget divided by the measured ratio.
    """
    if volume_bytes <= 0:
        raise RuntimeError(
            "POSTGRES_VOLUME_BYTES is not set; the job cannot bound the quota"
        )
    physical_budget = int(volume_bytes * settings["quota_fraction"])
    logical_budget = int(physical_budget / physical_ratio)
    logical_budget -= logical_budget % GIB
    return max(logical_budget, MIN_QUOTA_BYTES)


def plan_quota(settings: dict, tenant: dict, cap_bytes: int) -> int | None:
    """The quota this tenant should get, or None when it must not change.

    The quota grows only when it is what stops the crawler. The crawler is
    blocked when the tenant's retained bytes plus the next publication exceed
    the quota. A tenant that is well below its quota is not blocked, so its
    quota is left alone: a manual quota chosen for a reason we cannot see is
    never overwritten.
    """
    quota = tenant["quota_limit"]
    used = tenant["retained_bytes"]

    if quota >= cap_bytes:
        # Already at the volume-derived bound; the disk must grow instead.
        return None

    if used < quota * (1 - AT_QUOTA_MARGIN):
        # Not blocked by the quota: leave it alone.
        return None

    # Blocked. Only raise it when the volume can back a larger quota.
    if cap_bytes - quota < GIB:
        return None

    step = settings["step_gib"] * GIB
    target = min(quota + step, cap_bytes)
    target -= target % GIB
    if target <= quota:
        return None

    # Do not shrink below what the tenant already holds.
    if target < used:
        target = used + GIB - (used % GIB)
        target = min(target, cap_bytes)
        if target <= quota:
            return None

    return target


def main() -> int:
    settings = get_settings()
    if not settings["super_api_key"]:
        logger.error("ENEO_SUPER_API_KEY is not set")
        return 1

    conn = connect(settings)
    try:
        conn.set_session(readonly=True, autocommit=True)
        tenants, physical_ratio = read_database_facts(conn)
    finally:
        conn.close()

    if physical_ratio is None:
        physical_ratio = DEFAULT_PHYSICAL_RATIO
        logger.info(
            "Too little data to measure the physical ratio; using the default %.2f",
            DEFAULT_PHYSICAL_RATIO,
        )
    else:
        logger.info("Measured physical/logical ratio: %.2f", physical_ratio)

    cap_bytes = target_quota_bytes(
        settings, physical_ratio, parse_quantity_bytes(settings["volume_size"])
    )
    logger.info(
        "Volume %s bytes, quota cap %d bytes (%.0f%% of the volume)",
        settings["volume_size"],
        cap_bytes,
        cap_bytes / max(parse_quantity_bytes(settings["volume_size"]), 1) * 100,
    )

    if not tenants:
        logger.info("No tenants found; nothing to do")
        return 0

    changed = 0
    for tenant in tenants:
        target = plan_quota(settings, tenant, cap_bytes)
        logger.info(
            "Tenant %s (%s): quota %d, retained %d, target %s",
            tenant["name"],
            tenant["id"],
            tenant["quota_limit"],
            tenant["retained_bytes"],
            target if target is not None else "unchanged",
        )
        if target is None:
            continue

        if settings["dry_run"]:
            logger.info(
                "DRY RUN: would raise quota of %s from %d to %d",
                tenant["name"],
                tenant["quota_limit"],
                target,
            )
            continue

        try:
            api_request(
                settings,
                "POST",
                f"/sysadmin/tenants/{tenant['id']}/",
                {"quota_limit": target},
            )
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as error:
            logger.error(
                "Failed to raise the quota of %s: %s", tenant["name"], error
            )
            continue

        changed += 1
        logger.info(
            "Raised quota of %s from %d to %d",
            tenant["name"],
            tenant["quota_limit"],
            target,
        )

    logger.info("Done, %d tenant(s) changed", changed)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        logger.exception("Quota sync failed")
        sys.exit(1)