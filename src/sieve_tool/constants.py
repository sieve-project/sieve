"""Names, run modes and value masks shared across the harness."""

import re

NO_ERROR_MESSAGE = ""

POD = "pod"
PVC = "persistentvolumeclaim"
STS = "statefulset"
SECRET = "secret"
SERVICE = "service"

RUNNING = "Running"
TERMINATED = "Terminated"
BOUND = "Bound"

SIEVE_IDX_SKIP = "SIEVE-SKIP"
SIEVE_VALUE_MASK = "SIEVE-NON-NIL"
SIEVE_LEARN_VALUE_MASK = "SIEVE-IGNORE"

EXIST = True
NONEXIST = False

METADATA_FIELDS = [
    "name",
    "generateName",
    "namespace",
    "selfLink",
    "uid",
    "resourceVersion",
    "generation",
    "creationTimestamp",
    "deletionTimestamp",
    "deletionGracePeriodSeconds",
    "labels",
    "annotations",
    "ownerReferences",
    "finalizers",
    "clusterName",
    "managedFields",
]

# Values that differ between runs for reasons unrelated to controller behavior.
MASK_PATTERNS = [
    re.compile(r"^[0-9]+-[0-9]+-[0-9]+T[0-9]+:[0-9]+:[0-9]+Z$"),
    re.compile(
        r"^((25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.){3}"
        r"(25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)$"
    ),
]


def match_mask_regex(val: object) -> bool:
    return isinstance(val, str) and any(p.match(val) for p in MASK_PATTERNS)


class RunMode:
    TEST = "test"
    VANILLA = "vanilla"
    LEARN = "learn"
    ALL = "all"
    NONE = "none"


class FaultPattern:
    STALE_STATE = "stale-state"
    UNOBSERVED_STATE = "unobserved-state"
    INTERMEDIATE_STATE = "intermediate-state"
