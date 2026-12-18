"""Small, deterministic metadata lifetimes and adjacent delivery placements."""

import json
import math
from dataclasses import asdict, dataclass
from typing import Any, Literal

from sieve_tool.config import MetadataSubject, metadata_subjects
from sieve_tool.plans import DeliveryOverlap, FaultPlan
from sieve_tool.workloads.sequences import MetadataHistory, MetadataStep

CHANNELS: tuple[Literal["labels", "annotations"], ...] = ("labels", "annotations")
HISTORIES: tuple[Literal["remove-readd", "restore-value"], ...] = (
    "remove-readd",
    "restore-value",
)
SUBJECT_NAME = "sieve-metadata-subject"


def workload_names() -> list[str]:
    """Workloads a profile with a metadata subject provides."""
    return [
        "bounded-sequences",
        *(
            f"metadata-{channel}-{schedule}"
            for channel in CHANNELS
            for schedule in ("settled", "overlap")
        ),
        *(
            f"metadata-{channel}-{history}-at-{hold}-overlap"
            for hold in (2, 1)
            for history in HISTORIES
            for channel in CHANNELS
        ),
    ]


def subject_key(subject: MetadataSubject) -> str:
    return f"{subject['resource']}/default/{SUBJECT_NAME}"


def phase(step: int, operation: str) -> str:
    return f"metadata-{step}-{operation}"


@dataclass(frozen=True)
class MetadataCase:
    operator: str
    channel: Literal["labels", "annotations"]
    history_name: Literal["remove-readd", "restore-value"]
    hold_after_step: int

    def __post_init__(self) -> None:
        if (
            self.operator not in metadata_subjects()
            or self.channel not in CHANNELS
            or self.history_name not in HISTORIES
            or type(self.hold_after_step) is not int
            or self.hold_after_step not in (1, 2)
        ):
            raise ValueError(
                "metadata case requires a supported operator/history/channel and adjacent placement 1 or 2"
            )

    @property
    def release_after_step(self) -> int:
        return self.hold_after_step + 1

    @property
    def history(self) -> MetadataHistory:
        steps = (
            (
                MetadataStep("add", "one"),
                MetadataStep("remove", None),
                MetadataStep("add", "two"),
            )
            if self.history_name == "remove-readd"
            else (
                MetadataStep("add", "one"),
                MetadataStep("change", "two"),
                MetadataStep("change", "one"),
            )
        )
        return MetadataHistory(self.channel, steps)

    @property
    def workload(self) -> str:
        return f"metadata-{self.channel}-{self.history_name}-at-{self.hold_after_step}-overlap"

    @property
    def case_id(self) -> str:
        return f"{self.operator}/{self.workload}"

    def metadata_plan(self) -> dict[str, object]:
        return {
            "schema_version": 2,
            "operator": self.operator,
            "case_id": self.case_id,
            "workload": self.workload,
            "history_name": self.history_name,
            "generated": [
                asdict(c.history)
                for c in explore(operators=(self.operator,))
                if c.hold_after_step == 2
            ],
            "selected": asdict(self.history),
            "schedule": "overlap",
            "workers": 10,
            "placement": {
                "hold_after_step": self.hold_after_step,
                "release_after_step": self.release_after_step,
            },
            "monitors": ["latest_state", "metadata_cleanup", "history_equivalence"],
            "repair_timeout": 180,
            "settle_seconds": 15,
        }

    @property
    def subject(self) -> MetadataSubject:
        return metadata_subjects()[self.operator]

    @property
    def hold_phase(self) -> str:
        step = self.hold_after_step
        return phase(step, self.history.steps[step - 1].operation)

    @property
    def release_phase(self) -> str:
        step = self.release_after_step
        return phase(step, self.history.steps[step - 1].operation)

    def plan(self, mode: Literal["observe", "hold"]) -> FaultPlan:
        key = subject_key(self.subject)
        return FaultPlan(
            workload=self.workload,
            actions=[],
            coverage_resources=[key],
            delivery_overlap=DeliveryOverlap(
                mode=mode,
                resource_key=key,
                reconciler=self.subject["reconciler"],
                hold_phase=self.hold_phase,
                release_phase=self.release_phase,
                timeout_seconds=20,
            ),
        )


def explore(
    *, operators: tuple[str, ...] | None = None, max_cases: int = 16
) -> list[MetadataCase]:
    """Enumerate cases for the given profiles, or every profile with a subject."""
    supported = metadata_subjects()
    if operators is None:
        operators = tuple(supported)
    if type(max_cases) is not int or not 1 <= max_cases <= 16:
        raise ValueError("metadata exploration limit requires 1–16 cases")
    if (
        not operators
        or len(set(operators)) != len(operators)
        or any(op not in supported for op in operators)
    ):
        raise ValueError("select unique supported operators")
    return [
        MetadataCase(operator, channel, history, hold)
        for hold in (2, 1)
        for history in HISTORIES
        for channel in CHANNELS
        for operator in operators
    ][:max_cases]


def case_for_workload(operator: str, workload: str) -> MetadataCase:
    for case in explore(operators=(operator,)):
        if case.workload == workload:
            return case
    raise ValueError("unknown metadata history/placement workload")


def validate_case_plan(value: dict[str, Any]) -> MetadataCase:
    case = case_for_workload(value["operator"], value["workload"])
    expected = case.metadata_plan()
    timed = ("repair_timeout", "settle_seconds")
    if set(value) != set(expected) or json.dumps(
        {k: value[k] for k in value if k not in timed}, sort_keys=True
    ) != json.dumps(
        {k: expected[k] for k in expected if k not in timed}, sort_keys=True
    ):
        raise ValueError(
            "metadata case history/placement does not match its frozen workload"
        )
    for key in timed:
        number = value[key]
        if (
            isinstance(number, bool)
            or not isinstance(number, (int, float))
            or not math.isfinite(number)
            or number < 0
            or key == "repair_timeout"
            and number == 0
        ):
            raise ValueError("invalid metadata case duration")
    return case
