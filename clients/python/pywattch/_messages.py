"""Typed protocol v0 messages (JSON payloads), mirroring messages.rs."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping

from ._frames import FrameKind
from .errors import WattchProtocolError

PROTOCOL_VERSION = "0.4.0"


@dataclass(frozen=True)
class SourceDescriptor:
    local_source_id: int
    source_uid: str
    node_id: str
    backend: str
    kind: str
    unit: str
    temporality: str
    evidence_class: str
    source_path: str
    clock_domain: str
    sampling_mode: str
    parent_source_uid: str | None = None
    nominal_period_ns: int | None = None
    max_value: float | None = None
    resolution: float | None = None
    labels: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SourceDescriptor":
        try:
            return cls(
                local_source_id=data["local_source_id"],
                source_uid=data["source_uid"],
                node_id=data["node_id"],
                backend=data["backend"],
                kind=data["kind"],
                unit=data["unit"],
                temporality=data["temporality"],
                evidence_class=data["evidence_class"],
                source_path=data["source_path"],
                clock_domain=data["clock_domain"],
                sampling_mode=data["sampling_mode"],
                parent_source_uid=data.get("parent_source_uid"),
                nominal_period_ns=data.get("nominal_period_ns"),
                max_value=data.get("max_value"),
                resolution=data.get("resolution"),
                labels=dict(data.get("labels") or {}),
            )
        except KeyError as exc:
            raise WattchProtocolError(f"source descriptor missing field {exc}") from exc

    def to_dict(self) -> dict[str, Any]:
        return {
            "local_source_id": self.local_source_id,
            "source_uid": self.source_uid,
            "node_id": self.node_id,
            "backend": self.backend,
            "kind": self.kind,
            "unit": self.unit,
            "temporality": self.temporality,
            "evidence_class": self.evidence_class,
            "source_path": self.source_path,
            "parent_source_uid": self.parent_source_uid,
            "clock_domain": self.clock_domain,
            "sampling_mode": self.sampling_mode,
            "nominal_period_ns": self.nominal_period_ns,
            "max_value": self.max_value,
            "resolution": self.resolution,
            "labels": self.labels,
        }


@dataclass(frozen=True)
class RawSample:
    source_id: int
    sequence_no: int
    monotonic_ns: int
    value: float | int | bytes
    wrap_count: int | None = None
    wrap_discontinuous: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RawSample":
        raw_value = data["value"]
        value_type = raw_value.get("type")
        if value_type == "f64":
            value: float | int | bytes = float(raw_value["value"])
        elif value_type == "i64":
            value = int(raw_value["value"])
        elif value_type == "bytes":
            value = bytes(raw_value["value"])
        else:
            raise WattchProtocolError(f"unknown raw value type {value_type!r}")
        raw_wrap_count = data.get("wrap_count")
        if raw_wrap_count is not None:
            if isinstance(raw_wrap_count, bool) or not isinstance(raw_wrap_count, int):
                raise WattchProtocolError(
                    f"wrap_count must be an integer, got {raw_wrap_count!r}"
                )
        raw_discontinuous = data.get("wrap_discontinuous", False)
        if not isinstance(raw_discontinuous, bool):
            raise WattchProtocolError(
                f"wrap_discontinuous must be a bool, got {raw_discontinuous!r}"
            )
        return cls(
            source_id=data["source_id"],
            sequence_no=data["sequence_no"],
            monotonic_ns=data["monotonic_ns"],
            value=value,
            wrap_count=raw_wrap_count,
            wrap_discontinuous=raw_discontinuous,
        )

    def to_dict(self) -> dict[str, Any]:
        if isinstance(self.value, bool):
            raise WattchProtocolError("boolean raw values are not part of the protocol")
        if isinstance(self.value, int):
            value = {"type": "i64", "value": self.value}
        elif isinstance(self.value, float):
            value = {"type": "f64", "value": self.value}
        else:
            value = {"type": "bytes", "value": list(self.value)}
        result: dict[str, Any] = {
            "source_id": self.source_id,
            "sequence_no": self.sequence_no,
            "monotonic_ns": self.monotonic_ns,
            "value": value,
        }
        if self.wrap_count is not None:
            result["wrap_count"] = self.wrap_count
        if self.wrap_discontinuous:
            result["wrap_discontinuous"] = True
        return result

    @property
    def numeric_value(self) -> float:
        if isinstance(self.value, bytes):
            raise WattchProtocolError("bytes sample has no numeric value")
        return float(self.value)


@dataclass(frozen=True)
class RawSampleBatch:
    run_id: str
    node_id: str
    batch_sequence_no: int
    samples: tuple[RawSample, ...]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RawSampleBatch":
        return cls(
            run_id=data["run_id"],
            node_id=data["node_id"],
            batch_sequence_no=data["batch_sequence_no"],
            samples=tuple(RawSample.from_dict(s) for s in data["samples"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "node_id": self.node_id,
            "batch_sequence_no": self.batch_sequence_no,
            "samples": [s.to_dict() for s in self.samples],
        }


@dataclass(frozen=True)
class EventRead:
    """The raw batch the daemon read at an event, and the bracket around it."""

    batch_sequence_no: int
    read_start_ns: int
    read_end_ns: int

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EventRead":
        return cls(
            batch_sequence_no=data["batch_sequence_no"],
            read_start_ns=data["read_start_ns"],
            read_end_ns=data["read_end_ns"],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_sequence_no": self.batch_sequence_no,
            "read_start_ns": self.read_start_ns,
            "read_end_ns": self.read_end_ns,
        }


@dataclass(frozen=True)
class Event:
    event_id: str
    run_id: str
    node_id: str
    monotonic_ns: int
    kind: str
    labels: dict[str, str] = field(default_factory=dict)
    read: EventRead | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Event":
        return cls(
            event_id=data["event_id"],
            run_id=data["run_id"],
            node_id=data["node_id"],
            monotonic_ns=data["monotonic_ns"],
            kind=data["kind"],
            labels=dict(data.get("labels") or {}),
            # An absent key and a JSON null both mean "no read", as in Rust.
            read=(
                EventRead.from_dict(data["read"])
                if data.get("read") is not None
                else None
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "event_id": self.event_id,
            "run_id": self.run_id,
            "node_id": self.node_id,
            "monotonic_ns": self.monotonic_ns,
            "kind": self.kind,
            "labels": dict(self.labels),
        }
        if self.read is not None:
            data["read"] = self.read.to_dict()
        return data


@dataclass(frozen=True)
class EventBatch:
    run_id: str
    node_id: str
    batch_sequence_no: int
    events: tuple[Event, ...]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EventBatch":
        return cls(
            run_id=data["run_id"],
            node_id=data["node_id"],
            batch_sequence_no=data["batch_sequence_no"],
            events=tuple(Event.from_dict(event) for event in data["events"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "node_id": self.node_id,
            "batch_sequence_no": self.batch_sequence_no,
            "events": [event.to_dict() for event in self.events],
        }


@dataclass(frozen=True)
class RecordEvent:
    run_id: str
    event_id: str
    kind: str
    labels: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "event_id": self.event_id,
            "kind": self.kind,
            "labels": dict(self.labels),
        }


@dataclass(frozen=True)
class RecordEventAck:
    event: Event

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RecordEventAck":
        return cls(event=Event.from_dict(data["event"]))

    def to_dict(self) -> dict[str, Any]:
        return {"event": self.event.to_dict()}


@dataclass(frozen=True)
class HelloResponse:
    daemon_name: str
    daemon_version: str
    protocol_version: str
    node_id: str
    sources: tuple[SourceDescriptor, ...]
    # Empty only when decoding a legacy v0.1 response/artifact.
    clock_instance_id: str = ""


@dataclass(frozen=True)
class StartCaptureAck:
    run_id: str
    accepted_source_ids: tuple[int, ...]
    event_reads: bool = False
    dynamic_sources: tuple[SourceDescriptor, ...] = ()


@dataclass(frozen=True)
class StopCaptureAck:
    run_id: str
    batches_sent: int
    samples_sent: int


@dataclass(frozen=True)
class ErrorMessage:
    code: int
    message: str


def encode_hello_request(client_name: str, client_version: str) -> bytes:
    return json.dumps(
        {
            "client_name": client_name,
            "client_version": client_version,
            "protocol_version": PROTOCOL_VERSION,
        }
    ).encode()


def encode_start_capture(
    run_id: str,
    interval_ms: int,
    source_ids: list[int],
    event_reads: bool = False,
    cgroup_path: str | None = None,
) -> bytes:
    request: dict[str, Any] = {
        "run_id": run_id,
        "interval_ms": interval_ms,
        "source_ids": source_ids,
    }
    if event_reads:
        request["event_reads"] = True
    if cgroup_path is not None:
        request["cgroup_path"] = cgroup_path
    return json.dumps(request).encode()


def encode_stop_capture(run_id: str) -> bytes:
    return json.dumps({"run_id": run_id}).encode()


def encode_record_event(
    run_id: str,
    event_id: str,
    kind: str,
    labels: Mapping[str, str] | None = None,
) -> bytes:
    return json.dumps(
        RecordEvent(run_id, event_id, kind, dict(labels or {})).to_dict(),
        separators=(",", ":"),
        sort_keys=True,
    ).encode()


def _optional_bool(data: dict[str, Any], key: str) -> bool:
    """An optional protocol bool: an absent key means False, and only a JSON
    bool is accepted. The TypeError becomes the decoder's protocol error."""
    value = data.get(key, False)
    if not isinstance(value, bool):
        raise TypeError(f"{key} must be a bool, got {value!r}")
    return value


def decode_payload(kind: FrameKind, payload: bytes) -> Any:
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise WattchProtocolError(f"invalid JSON payload for {kind.name}: {exc}") from exc

    try:
        if kind == FrameKind.HELLO_RESPONSE:
            return HelloResponse(
                daemon_name=data["daemon_name"],
                daemon_version=data["daemon_version"],
                protocol_version=data["protocol_version"],
                node_id=data["node_id"],
                sources=tuple(SourceDescriptor.from_dict(s) for s in data["sources"]),
                clock_instance_id=data.get("clock_instance_id", ""),
            )
        if kind == FrameKind.START_CAPTURE_ACK:
            raw_dynamic = data.get("dynamic_sources")
            if raw_dynamic is None:
                dynamic_sources: tuple[SourceDescriptor, ...] = ()
            elif isinstance(raw_dynamic, list):
                dynamic_sources = tuple(
                    SourceDescriptor.from_dict(s) for s in raw_dynamic
                )
            else:
                raise TypeError(
                    f"dynamic_sources must be a list, got {raw_dynamic!r}"
                )
            return StartCaptureAck(
                run_id=data["run_id"],
                accepted_source_ids=tuple(data["accepted_source_ids"]),
                event_reads=_optional_bool(data, "event_reads"),
                dynamic_sources=dynamic_sources,
            )
        if kind == FrameKind.STOP_CAPTURE_ACK:
            return StopCaptureAck(
                run_id=data["run_id"],
                batches_sent=data["batches_sent"],
                samples_sent=data["samples_sent"],
            )
        if kind == FrameKind.RECORD_EVENT:
            return RecordEvent(
                run_id=data["run_id"],
                event_id=data["event_id"],
                kind=data["kind"],
                labels=dict(data.get("labels") or {}),
            )
        if kind == FrameKind.RECORD_EVENT_ACK:
            return RecordEventAck.from_dict(data)
        if kind == FrameKind.RAW_SAMPLE_BATCH:
            return RawSampleBatch.from_dict(data)
        if kind == FrameKind.EVENT_BATCH:
            return EventBatch.from_dict(data)
        if kind == FrameKind.ERROR:
            return ErrorMessage(code=data["code"], message=data["message"])
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as exc:
        raise WattchProtocolError(f"malformed {kind.name} payload: {exc}") from exc

    raise WattchProtocolError(f"unexpected frame kind {kind.name} for a client")
