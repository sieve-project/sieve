"""Comparison policy, resource classification and alarm text shared by oracles."""

from dataclasses import dataclass

from sieve_tool.config import CommonConfig, ControllerConfig


@dataclass(frozen=True)
class ComparisonPolicy:
    workload: str
    common: CommonConfig
    controller: ControllerConfig


from sieve_tool.events import parse_key

_KIND_NATIVE = {
    ("endpoints", "kubernetes"),
    ("endpointslice", "kubernetes"),
    ("service", "kubernetes"),
    ("serviceaccount", "default"),
}


def kind_native_objects(key: str) -> bool:
    """Objects every kind cluster creates on its own."""
    rtype, _, name = parse_key(key)
    if rtype == "secret":
        return name.startswith("default-token-") and len(name) == 19
    return (rtype, name) in _KIND_NATIVE


def generate_alarm(sub_alarm: str, msg: str) -> str:
    return sub_alarm + " " + msg
