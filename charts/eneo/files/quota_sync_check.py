"""Self-check for the quota sync math.

Run: python3 files/quota_sync_check.py

The assertions use the measured numbers of the Herrljunga deployment, where
the quota bound the crawler while 200 GiB of the volume sat unused:

- volume 300 GiB, physical database 186 GiB, logical content 95.3 GiB
- tenant quota 100 GiB, retained 95.3 GiB -> the crawler was blocked
"""

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "quota_sync", os.path.join(HERE, "quota_sync.py")
)
quota_sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quota_sync)

GIB = 1024**3

SETTINGS = {
    "quota_fraction": 0.8,
    "step_gib": 10,
}


def tenant(quota_gib: float, used_gib: float) -> dict:
    return {
        "id": "t",
        "name": "Herrljunga",
        "quota_limit": int(quota_gib * GIB),
        "retained_bytes": int(used_gib * GIB),
    }


def main() -> int:
    failures = []

    def check(name: str, actual, expected) -> None:
        if actual != expected:
            failures.append(f"{name}: got {actual}, expected {expected}")
        else:
            print(f"OK   {name}")

    # The measured ratio on the real deployment: 186 GiB physical for 95.3
    # GiB logical content.
    ratio = 186 / 95.3

    # A 300 GiB volume with 80% for the database leaves 240 GiB of physical
    # budget, which is 240 / 1.95 = 122 GiB of logical quota, rounded down to
    # whole GiB.
    cap = quota_sync.target_quota_bytes(SETTINGS, ratio, 300 * GIB)
    check("cap for a 300Gi volume", cap, 122 * GIB)

    # The blocked tenant: at its quota, so the quota must grow.
    target = quota_sync.plan_quota(SETTINGS, tenant(100, 95.3), cap)
    check("blocked tenant grows", target, 110 * GIB)

    # A tenant far below its quota keeps it: the quota is not what blocks it.
    target = quota_sync.plan_quota(SETTINGS, tenant(100, 10), cap)
    check("idle tenant is untouched", target, None)

    # A tenant already at the volume-derived bound must not be raised past
    # it, because the disk has to grow instead.
    target = quota_sync.plan_quota(SETTINGS, tenant(123, 123), cap)
    check("tenant at the cap is untouched", target, None)

    # The quota never shrinks below what the tenant already holds.
    target = quota_sync.plan_quota(SETTINGS, tenant(100, 118), cap)
    check("quota stays above the usage", target is None or target >= 118 * GIB, True)

    # A tenant at the quota on a small volume keeps its quota: the disk is
    # the constraint, not the quota.
    small_cap = quota_sync.target_quota_bytes(SETTINGS, ratio, 120 * GIB)
    target = quota_sync.plan_quota(SETTINGS, tenant(100, 95.3), small_cap)
    check("tenant on a small volume is untouched", target, None)

    # The measured ratio is used, not a constant: a well-kept database needs a
    # larger logical quota for the same volume.
    tight = quota_sync.target_quota_bytes(SETTINGS, 1.1, 300 * GIB)
    check("a tighter database gets a larger quota", tight, 218 * GIB)

    # The volume size arrives as a Kubernetes quantity.
    check("300Gi parses", quota_sync.parse_quantity_bytes("300Gi"), 300 * GIB)
    check("50Gi parses", quota_sync.parse_quantity_bytes("50Gi"), 50 * GIB)
    check("plain bytes parse", quota_sync.parse_quantity_bytes("1000000"), 1000000)
    try:
        quota_sync.parse_quantity_bytes("300GB")
    except RuntimeError:
        print("OK   an unknown unit is refused")
    else:
        failures.append("an unknown unit was accepted")

    if failures:
        print()
        for failure in failures:
            print(f"FAIL {failure}")
        return 1
    print("\nAll quota sync checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())