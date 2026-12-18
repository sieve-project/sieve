"""Deny chosen operator API writes with a ValidatingAdmissionPolicy.

The policy matches only requests from the operator's user, so the harness can
still write the same objects. Every denial carries a unique message marker,
which lets the oracle find the error in operator logs, events and status.
"""

import math
import re
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

POLICY_PREFIX = "sieve-write-denial-"
MARKER = "sieve write denial"
PROBE_ANNOTATION = "sieve.dev/write-denial-probe"
METRIC = "apiserver_validating_admission_policy_check_total"

type Operation = Literal["CREATE", "UPDATE", "DELETE"]
type CaseKind = Literal["create-at-start", "update", "delete", "status"]

# Every value interpolated into CEL is restricted to these shapes, so a case
# cannot change the meaning of the generated expressions.
DNS_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
DNS_NAME = rf"{DNS_LABEL}(\.{DNS_LABEL})*"
OBJECT_NAME = r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?"
USERNAME = r"system:serviceaccount:" + DNS_LABEL + ":" + DNS_NAME

KIND_OPERATION: dict[str, Operation] = {
    "create-at-start": "CREATE",
    "update": "UPDATE",
    "delete": "DELETE",
    "status": "UPDATE",
}


class Model(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, populate_by_name=True
    )


class DenialRule(Model):
    """One kind of object the operator may not write while the denial holds."""

    group: Annotated[str, Field(pattern=rf"^({DNS_NAME})?$")] = ""
    version: Annotated[str, Field(pattern=r"^v[0-9]+((alpha|beta)[0-9]+)?$")]
    resource: Annotated[str, Field(pattern=rf"^{DNS_LABEL}$")]
    subresource: Literal["", "status"] = ""
    namespace: Annotated[str, Field(pattern=rf"^{DNS_LABEL}$")] | None = None
    # An exact name, or a prefix followed by "*".
    name: Annotated[str, Field(pattern=rf"^{OBJECT_NAME}\*?$|^[a-z0-9][a-z0-9.-]*\*$")]
    operations: Annotated[list[Operation], Field(min_length=1, max_length=3)]

    @field_validator("operations")
    @classmethod
    def unique(cls, values: list[Operation]) -> list[Operation]:
        if len(set(values)) != len(values):
            raise ValueError("operations must be unique")
        return values

    def matches_name(self, name: str) -> bool:
        if self.name.endswith("*"):
            return name.startswith(self.name[:-1])
        return name == self.name

    def kubectl_resource(self) -> str:
        return (
            self.resource
            if not self.group
            else f"{self.resource}.{self.version}.{self.group}"
        )


class ProbeWrite(Model):
    """The write the harness makes, as the operator, to prove the denial."""

    operation: Operation
    rule: Annotated[int, Field(ge=0)] = 0
    name: Annotated[str, Field(pattern=rf"^{OBJECT_NAME}$")]
    # Only for CREATE: a complete object the API would otherwise accept.
    manifest: dict[str, Any] | None = None


class DenialCase(Model):
    case_id: Annotated[str, Field(pattern=r"^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$")]
    kind: CaseKind
    rules: Annotated[list[DenialRule], Field(min_length=1, max_length=8)]
    probe: ProbeWrite
    # Other service accounts denied the same writes, such as the garbage
    # collector when the operator relies on owner references for deletion.
    extra_users: Annotated[
        list[Annotated[str, Field(pattern=rf"^{USERNAME}$")]], Field(max_length=4)
    ] = []
    # The parent must not report ready while one of these writes is denied.
    required: bool = False
    deny_seconds: float = Field(default=120, gt=0, le=3600)
    # The status reason the API server returns: Invalid (422) is the admission
    # policy default; Forbidden (403) matches webhook policy engines and quota.
    reason: Literal["Invalid", "Forbidden"] = "Invalid"
    description: str = ""

    @field_validator("deny_seconds")
    @classmethod
    def finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("deny_seconds must be finite")
        return value

    @field_validator("extra_users")
    @classmethod
    def distinct_users(cls, values: list[str]) -> list[str]:
        if len(set(values)) != len(values):
            raise ValueError("extra_users must be unique")
        return values

    @model_validator(mode="after")
    def consistent(self) -> Self:
        expected = KIND_OPERATION[self.kind]
        for rule in self.rules:
            # A rule may also deny other operations on the same target, such as
            # the re-creation that follows a failed update.
            if expected not in rule.operations:
                raise ValueError(f"{self.kind} cases must deny {expected}")
            if (rule.subresource == "status") != (self.kind == "status"):
                raise ValueError("only status cases deny the status subresource")
        if self.probe.rule >= len(self.rules):
            raise ValueError("probe.rule does not name a rule")
        rule = self.rules[self.probe.rule]
        if self.probe.operation not in rule.operations:
            raise ValueError("probe operation is not denied by its rule")
        if not rule.matches_name(self.probe.name):
            raise ValueError("probe name is not denied by its rule")
        if (self.probe.operation == "CREATE") != (self.probe.manifest is not None):
            raise ValueError("a CREATE probe needs a manifest; other probes do not")
        if self.probe.manifest is not None:
            metadata = self.probe.manifest.get("metadata", {})
            if metadata.get("name") != self.probe.name or (
                metadata.get("namespace") != rule.namespace
            ):
                raise ValueError("probe manifest name and namespace must match")
        return self

    @property
    def policy_name(self) -> str:
        return POLICY_PREFIX + self.case_id

    @property
    def message(self) -> str:
        return f"{MARKER} {self.case_id}"


def matches(
    case: DenialCase,
    *,
    username: str,
    operator_username: str,
    operation: str,
    group: str,
    resource: str,
    subresource: str,
    namespace: str | None,
    name: str,
) -> bool:
    """Python form of the generated match conditions, used by tests and docs."""
    if username != operator_username and username not in case.extra_users:
        return False
    return any(
        operation in rule.operations
        and group == rule.group
        and resource == rule.resource
        and subresource == rule.subresource
        and (namespace or None) == rule.namespace
        and rule.matches_name(name)
        for rule in case.rules
    )


def _rule_expression(rule: DenialRule) -> str:
    # request.name is set for CREATE, UPDATE and DELETE. request.subResource is
    # absent on main-resource requests, and reading it unguarded is an
    # evaluation error, which failurePolicy Fail turns into an unmarked denial.
    if rule.name.endswith("*"):
        name_test = f"request.name.startsWith('{rule.name[:-1]}')"
    else:
        name_test = f"request.name == '{rule.name}'"
    parts = [
        f"request.resource.group == '{rule.group}'",
        f"request.resource.resource == '{rule.resource}'",
        "(has(request.subResource) ? request.subResource : '')"
        f" == '{rule.subresource}'",
        f"request.namespace == '{rule.namespace or ''}'",
        name_test,
    ]
    return "(" + " && ".join(parts) + ")"


def policy_manifests(
    case: DenialCase, operator_username: str, action: Literal["Deny", "Audit"]
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not re.fullmatch(USERNAME, operator_username):
        raise ValueError("operator user must be a service account user name")
    users = [operator_username, *case.extra_users]
    if len(users) == 1:
        user_test = f"request.userInfo.username == '{operator_username}'"
    else:
        user_test = (
            "request.userInfo.username in ["
            + ", ".join(f"'{user}'" for user in users)
            + "]"
        )
    resource_rules = [
        {
            "apiGroups": [rule.group],
            "apiVersions": [rule.version],
            "operations": list(rule.operations),
            "resources": [
                rule.resource + ("/" + rule.subresource if rule.subresource else "")
            ],
            "scope": "Namespaced" if rule.namespace else "Cluster",
        }
        for rule in case.rules
    ]
    policy = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicy",
        "metadata": {"name": case.policy_name},
        "spec": {
            "failurePolicy": "Fail",
            "matchConstraints": {"resourceRules": resource_rules},
            "matchConditions": [
                {
                    "name": "operator",
                    "expression": user_test,
                },
                {
                    "name": "target",
                    "expression": " || ".join(
                        _rule_expression(rule) for rule in case.rules
                    ),
                },
            ],
            "validations": [
                {"expression": "false", "message": case.message, "reason": case.reason}
            ],
        },
    }
    binding = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicyBinding",
        "metadata": {"name": case.policy_name},
        "spec": {"policyName": case.policy_name, "validationActions": [action]},
    }
    return policy, binding


_SAMPLE = re.compile(rf"^{METRIC}\{{(?P<labels>[^}}]*)\}}\s+(?P<value>\S+)$")
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


def denial_count(metrics: str, policy: str) -> int:
    """Sum the API server's denied checks for one policy, dry runs included."""
    total = 0.0
    for line in metrics.splitlines():
        sample = _SAMPLE.match(line.strip())
        if sample is None:
            continue
        labels = dict(_LABEL.findall(sample["labels"]))
        if labels.get("policy") == policy and labels.get("enforcement_action") == (
            "deny"
        ):
            total += float(sample["value"])
    return int(total)


def denied(output: str, case: DenialCase) -> bool:
    return f"denied request: {case.message}" in output
