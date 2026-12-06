import json

import pytest

from pywattch import WattchProtocolError
from pywattch._frames import FrameKind
from pywattch._messages import (
    Event,
    EventBatch,
    EventRead,
    HelloResponse,
    RawSample,
    RawSampleBatch,
    RecordEventAck,
    decode_payload,
    encode_record_event,
    encode_start_capture,
)


def test_v02_event_messages_match_rust_json_shape():
    encoded = encode_record_event(
        "run-1", "target-spawn", "TARGET_SPAWN", {"program": "p1"}
    )
    assert json.loads(encoded) == {
        "run_id": "run-1",
        "event_id": "target-spawn",
        "kind": "TARGET_SPAWN",
        "labels": {"program": "p1"},
    }

    event_payload = {
        "event_id": "target-spawn",
        "run_id": "run-1",
        "node_id": "node-0",
        "monotonic_ns": 42,
        "kind": "TARGET_SPAWN",
        "labels": {"program": "p1"},
    }
    batch = decode_payload(
        FrameKind.EVENT_BATCH,
        json.dumps(
            {
                "run_id": "run-1",
                "node_id": "node-0",
                "batch_sequence_no": 3,
                "events": [event_payload],
            }
        ).encode(),
    )
    assert batch == EventBatch(
        run_id="run-1",
        node_id="node-0",
        batch_sequence_no=3,
        events=(Event(**event_payload),),
    )

    ack = decode_payload(
        FrameKind.RECORD_EVENT_ACK,
        json.dumps({"event": event_payload}).encode(),
    )
    assert ack == RecordEventAck(event=Event(**event_payload))


def test_legacy_hello_defaults_clock_identity_and_raw_sample_shape_is_unchanged():
    hello = decode_payload(
        FrameKind.HELLO_RESPONSE,
        b'{"daemon_name":"d","daemon_version":"0.1.0",'
        b'"protocol_version":"0.1.0","node_id":"n","sources":[]}',
    )
    assert isinstance(hello, HelloResponse)
    assert hello.clock_instance_id == ""

    raw = RawSampleBatch(
        run_id="legacy",
        node_id="n",
        batch_sequence_no=0,
        samples=(RawSample(7, 9, 99, 12.5),),
    )
    assert raw.to_dict() == {
        "run_id": "legacy",
        "node_id": "n",
        "batch_sequence_no": 0,
        "samples": [
            {
                "source_id": 7,
                "sequence_no": 9,
                "monotonic_ns": 99,
                "value": {"type": "f64", "value": 12.5},
            }
        ],
    }


def test_event_read_shapes_match_rust_json():
    assert json.loads(encode_start_capture("run-1", 10, [1])) == {
        "run_id": "run-1", "interval_ms": 10, "source_ids": [1]}
    assert json.loads(encode_start_capture("run-1", 10, [1], event_reads=True)) == {
        "run_id": "run-1", "interval_ms": 10, "source_ids": [1], "event_reads": True}
    assert json.loads(
        encode_start_capture("run-1", 0, [], event_reads=True, cgroup_path="/wattch.slice/leaf")
    ) == {
        "run_id": "run-1",
        "interval_ms": 0,
        "source_ids": [],
        "event_reads": True,
        "cgroup_path": "/wattch.slice/leaf",
    }
    ack = decode_payload(
        FrameKind.START_CAPTURE_ACK,
        json.dumps(
            {
                "run_id": "run-1",
                "accepted_source_ids": [1, 10],
                "event_reads": True,
                "dynamic_sources": [
                    {
                        "local_source_id": 10,
                        "source_uid": "linux-cgroup://node/cgroup/cpu/usage_ns",
                        "node_id": "node",
                        "backend": "linux-cgroup",
                        "kind": "OTHER",
                        "unit": "NANOSECOND",
                        "temporality": "CUMULATIVE",
                        "evidence_class": "RAW_OS_COUNTER",
                        "source_path": "cgroup/cpu/usage_ns",
                        "clock_domain": "monotonic",
                        "sampling_mode": "POLLING",
                        "labels": {"cgroup_path": "/wattch.slice/leaf"},
                    }
                ],
            }
        ).encode(),
    )
    assert len(ack.dynamic_sources) == 1
    assert ack.dynamic_sources[0].local_source_id == 10
    assert ack.dynamic_sources[0].source_path == "cgroup/cpu/usage_ns"
    payload = {"event_id": "e", "run_id": "run-1", "node_id": "n", "monotonic_ns": 42,
               "kind": "TARGET_SPAWN", "labels": {},
               "read": {"batch_sequence_no": 7, "read_start_ns": 100, "read_end_ns": 130}}
    event = Event.from_dict(payload)
    assert event.read == EventRead(batch_sequence_no=7, read_start_ns=100, read_end_ns=130)
    assert event.to_dict() == payload
    del payload["read"]
    assert Event.from_dict(payload).read is None
    assert "read" not in Event.from_dict(payload).to_dict()
    # Rust's Option<EventRead> also accepts an explicit null as "no read".
    payload["read"] = None
    assert Event.from_dict(payload).read is None
    assert "read" not in Event.from_dict(payload).to_dict()


def test_start_capture_ack_event_reads_defaults_to_false_and_decodes_true():
    base = {"run_id": "run-1", "accepted_source_ids": [1]}
    assert decode_payload(
        FrameKind.START_CAPTURE_ACK, json.dumps(base).encode()
    ).event_reads is False
    assert decode_payload(
        FrameKind.START_CAPTURE_ACK, json.dumps({**base, "event_reads": True}).encode()
    ).event_reads is True


@pytest.mark.parametrize("value", ["false", 1, None])
def test_start_capture_ack_rejects_a_non_bool_event_reads(value):
    payload = {"run_id": "run-1", "accepted_source_ids": [1], "event_reads": value}
    with pytest.raises(WattchProtocolError, match="event_reads must be a bool"):
        decode_payload(FrameKind.START_CAPTURE_ACK, json.dumps(payload).encode())
