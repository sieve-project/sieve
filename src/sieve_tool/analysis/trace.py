"""Pair observations and retain the analyzer's established interval semantics."""

from copy import deepcopy
from dataclasses import dataclass, field

from sieve_tool.events import (
    ControllerHear,
    ControllerNonK8sWrite,
    ControllerRead,
    ControllerWrite,
    OperationID,
    ReconcileBegin,
    ReconcileEnd,
    ReconcilerEvent,
)
from sieve_tool.trace import Marker, Trace, TraceRecord


@dataclass
class AnalyzedTrace:
    hears: list[ControllerHear]
    reconciles: list[ReconcilerEvent]


@dataclass
class _InstanceIntervals:
    checkpoint: ReconcileBegin | None = None
    previous: ReconcileBegin | None = None
    trivial: bool = True
    active: set[str] = field(default_factory=set)


Key = tuple[str, str | None]


def assemble_trace(
    trace: Trace, *, compress_trivial: bool, loosen_boundary: bool
) -> AnalyzedTrace:
    assembler = _Assembler(
        trace.line_count,
        compress_trivial=compress_trivial,
        loosen_boundary=loosen_boundary,
    )
    for record in trace.records:
        assembler.feed(record)
    return assembler.result()


class _Assembler:
    """Pair start and end markers and assign each reconcile its interval."""

    def __init__(
        self, line_count: int, *, compress_trivial: bool, loosen_boundary: bool
    ) -> None:
        self.line_count = line_count
        self.compress_trivial = compress_trivial
        self.loosen_boundary = loosen_boundary
        self.heard: dict[int, ControllerHear] = {}
        self.finished_hears: set[int] = set()
        self.write_starts: dict[int, int] = {}
        self.finished_writes: set[int] = set()
        self.api_starts: dict[int, int] = {}
        self.finished_apis: set[int] = set()
        self.reads: set[str] = set()
        self.read_types: set[str] = set()
        self.previous: dict[Key, ReconcileBegin | None] = {}
        self.current: dict[Key, ReconcileBegin] = {}
        self.trivial: dict[Key, bool] = {}
        self.ongoing: set[Key] = set()
        self.invocation_reads: dict[Key, set[str]] = {}
        self.invocation_types: dict[Key, set[str]] = {}
        self.finished_invocations: set[Key] = set()
        self.instance_intervals: dict[Key, _InstanceIntervals] = {}
        self.by_position: dict[int, ReconcilerEvent] = {}

    def result(self) -> AnalyzedTrace:
        return AnalyzedTrace(
            list(self.heard.values()),
            [event for _, event in sorted(self.by_position.items())],
        )

    def feed(self, record: TraceRecord) -> None:
        position = record.position
        event = deepcopy(record.event)
        if (
            isinstance(event, (ControllerRead, ControllerWrite, ControllerNonK8sWrite))
            and event.invocation_id is not None
            and (event.reconcile_fun, event.invocation_id) not in self.current
        ):
            raise record.error("observation has no active invocation")
        match record.marker:
            case Marker.BEFORE_HEAR:
                assert isinstance(event, ControllerHear)
                if event.id in self.heard:
                    raise record.error(f"duplicate receipt start {event.id}")
                event.start_timestamp = position
                event.end_timestamp = self.line_count
                self.heard[event.id] = event
            case Marker.AFTER_HEAR:
                assert isinstance(event, OperationID)
                if event.id not in self.heard or event.id in self.finished_hears:
                    raise record.error(f"unmatched or duplicate receipt end {event.id}")
                self.finished_hears.add(event.id)
                self.heard[event.id].end_timestamp = position
            case Marker.BEFORE_WRITE:
                assert isinstance(event, OperationID)
                if event.id in self.write_starts:
                    raise record.error(f"duplicate write start {event.id}")
                self.write_starts[event.id] = position
            case Marker.AFTER_WRITE:
                assert isinstance(event, ControllerWrite)
                self._write(record, event)
            case Marker.BEFORE_API:
                assert isinstance(event, OperationID)
                if event.id in self.api_starts:
                    raise record.error(f"duplicate annotated call start {event.id}")
                self.api_starts[event.id] = position
            case Marker.AFTER_API:
                assert isinstance(event, ControllerNonK8sWrite)
                self._api_call(record, event)
            case Marker.CACHE_READ | Marker.REST_READ:
                assert isinstance(event, ControllerRead)
                self._read(record, event)
            case Marker.BEFORE_RECONCILE:
                assert isinstance(event, ReconcileBegin)
                self._begin(record, event)
            case Marker.AFTER_RECONCILE:
                assert isinstance(event, ReconcileEnd)
                self._end(record, event)

    def _write(self, record: TraceRecord, event: ControllerWrite) -> None:
        position = record.position
        if event.id not in self.write_starts or event.id in self.finished_writes:
            raise record.error(f"unmatched or duplicate write end {event.id}")
        self.finished_writes.add(event.id)
        key = (event.reconcile_fun, event.invocation_id)
        if event.invocation_id is not None:
            begin = self.current[key]
            self.instance_intervals[
                (event.reconcile_fun, begin.instance_id)
            ].trivial = False
        for trivial_key in self.trivial:
            self.trivial[trivial_key] = False
        if key not in self.current and not self.loosen_boundary:
            return
        event.read_keys = (
            self.invocation_reads[key]
            if event.invocation_id is not None
            else self.reads
        ).copy()
        event.read_types = (
            self.invocation_types[key]
            if event.invocation_id is not None
            else self.read_types
        ).copy()
        event.start_timestamp = self.write_starts[event.id]
        event.end_timestamp = position
        if key in self.current:
            prev = self.previous[key]
            event.set_range(prev.end_timestamp if prev is not None else -1, position)
            event.reconcile_id = self.current[key].reconcile_id
        self.by_position[event.start_timestamp] = event

    def _api_call(self, record: TraceRecord, event: ControllerNonK8sWrite) -> None:
        position = record.position
        if event.id not in self.api_starts or event.id in self.finished_apis:
            raise record.error(f"unmatched or duplicate annotated call end {event.id}")
        self.finished_apis.add(event.id)
        for trivial_key in self.trivial:
            self.trivial[trivial_key] = False
        key = (event.reconcile_fun, event.invocation_id)
        if key not in self.current and not self.loosen_boundary:
            return
        event.start_timestamp = self.api_starts[event.id]
        event.end_timestamp = position
        if key in self.current:
            begin = self.current[key]
            if (
                event.invocation_id is not None
                and event.start_timestamp < begin.end_timestamp
            ):
                raise record.error("annotated call starts before its invocation")
            prev = self.previous[key]
            event.range_start_timestamp = prev.end_timestamp if prev else -1
            event.range_end_timestamp = position
            event.reconcile_id = begin.reconcile_id
            if event.invocation_id is not None:
                self.instance_intervals[
                    (event.reconcile_fun, begin.instance_id)
                ].trivial = False
        self.by_position[event.start_timestamp] = event

    def _read(self, record: TraceRecord, event: ControllerRead) -> None:
        key = (event.reconcile_fun, event.invocation_id)
        if key not in self.current:
            return
        event.end_timestamp = record.position
        event.reconcile_id = self.current[key].reconcile_id
        self.by_position[record.position] = event
        if record.marker != Marker.CACHE_READ:
            return
        if event.etype == "Get":
            (
                self.invocation_reads[key]
                if event.invocation_id is not None
                else self.reads
            ).update(event.key_set)
        else:
            (
                self.invocation_types[key]
                if event.invocation_id is not None
                else self.read_types
            ).add(event.rtype)

    def _begin(self, record: TraceRecord, event: ReconcileBegin) -> None:
        fun = (event.reconcile_fun, event.invocation_id)
        if event.invocation_id is not None and fun in self.finished_invocations:
            raise record.error("duplicate invocation identity")
        if fun in self.ongoing:
            raise record.error(f"overlapping workers for {fun} are not supported")
        self.ongoing.add(fun)
        if event.invocation_id is not None:
            self.invocation_reads[fun] = set()
            self.invocation_types[fun] = set()
        event.end_timestamp = record.position
        self.by_position[record.position] = event
        if event.invocation_id is not None:
            intervals = self.instance_intervals.setdefault(
                (event.reconcile_fun, event.instance_id), _InstanceIntervals()
            )
            if not intervals.active:
                if intervals.checkpoint is None:
                    intervals.checkpoint = event
                elif not self.compress_trivial or not intervals.trivial:
                    intervals.previous = intervals.checkpoint
                    intervals.checkpoint = event
                intervals.trivial = True
            intervals.active.add(event.invocation_id)
            self.previous[fun] = intervals.previous
            self.current[fun] = event
        elif fun not in self.current:
            self.previous[fun] = None
            self.current[fun] = event
        elif not self.compress_trivial or not self.trivial[fun]:
            self.previous[fun] = self.current[fun]
            self.current[fun] = event
        self.trivial[fun] = True

    def _end(self, record: TraceRecord, event: ReconcileEnd) -> None:
        key = (event.reconcile_fun, event.invocation_id)
        if key not in self.ongoing:
            raise record.error(f"reconcile end without an active {event.reconcile_fun}")
        self.ongoing.remove(key)
        if event.invocation_id is not None:
            if self.current[key].instance_id != event.instance_id:
                raise record.error(
                    "invocation ended under a different controller instance"
                )
            self.finished_invocations.add(key)
            self.instance_intervals[
                (event.reconcile_fun, event.instance_id)
            ].active.remove(event.invocation_id)
            del (
                self.current[key],
                self.previous[key],
                self.trivial[key],
                self.invocation_reads[key],
                self.invocation_types[key],
            )
        event.end_timestamp = record.position
        self.by_position[record.position] = event
        if not self.ongoing:
            self.reads = set()
            self.read_types = set()
