"""Select a CloudNativePG workload by name."""

from sieve_tool.workloads.registry import WRITE_DENIAL, dispatch, lazy

ROUTES = {
    **WRITE_DENIAL,
    "failover-quorum-update": lazy("quorum:main"),
    "rolling-config-update": lazy("rolling:main"),
    "default-metrics-lease*": lazy("metrics_lease:main"),
    "ca-secret-bootstrap": lazy("bootstrap:main"),
    "pooler-replacement*": lazy("replacement:main"),
}


def main(argv: list[str] | None = None) -> int:
    return dispatch(ROUTES, lazy("pooler_finalizer:main"), argv)


if __name__ == "__main__":
    raise SystemExit(main())
