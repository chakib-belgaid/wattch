# powerd Event-Time Counter Read Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a client asks for it, `wattch-powerd` reads its sources at the moment it stamps an event and ties that raw sample batch to the event, so window edges need no interpolation.

**Architecture:** An opt-in flag on `StartCapture`. The capture's producer thread stays the only owner of the backend and of the sequence counters; the reader thread hands it a read request over a channel when an event arrives, and the producer answers with the batch number and the two daemon-clock stamps that bracket the backend call. The event then carries that reference. Nothing is derived in the daemon.

**Tech Stack:** Rust (`wattch-protocol`, `wattch-daemon`, serde), Python 3 (`pywattch` client, pytest), `wattch-testd` for end-to-end tests.

**Spec:** `docs/superpowers/specs/2026-12-02-impact-estimator-daemon-design.md`, part 1 of its build order. This plan is the first of five; parts 2 to 6 get their own plans.

## Global Constraints

- **Base.** Written against `feat/linux-perf-rapl-backend` at `0dfbf506`. `main` is at protocol `0.1.0` and has no events (the impact study was reverted there in `dcc8830d`), so this work cannot start from `main`. Cut `feat/powerd-event-read` from `feat/linux-perf-rapl-backend`, in a worktree, and leave that checkout's untracked files alone. **Confirm the base with the user before the first commit.**
- The daemon stays dumb (`AGENTS.md`): it reads, timestamps and streams raw values. No power, no deltas, no interpretation of the event.
- The change is additive and opt-in. With `event_reads` off, every frame is byte-identical to `0.2.0`.
- `PROTOCOL_VERSION` becomes `"0.2.1"`. The frame header's wire minor stays `2`. Compatibility stays "same major.minor".
- At least `ServerLimits.min_interval_ms` (default `10`) separates the starts of any two backend reads of one capture, periodic or event. An event closer than that to the previous read of the capture is still stamped, batched and acknowledged, without a read.
- The event read does not wait for the counter to tick. It records when the backend call started and ended.
- Field names are fixed: `event_reads` (request and ack), `read` (on `Event`), `batch_sequence_no`, `read_start_ns`, `read_end_ns`.
- Checks before each commit: `cargo test --workspace`, then `just lint`. Python: `just test-python`.

## Review Focus

1. **A burst of events faster than the minimum interval.** Every event is stamped and acknowledged in order; only the first gets a read; no error frame. (Task 2, step 5)
2. **The producer dies while the reader waits for a read.** The reader must not block: the capture ends as it does today for a producer panic. (Task 2, step 6)
3. **Frames written by `0.2.0`.** JSON without the new fields decodes; an event without a read serialises exactly as before. (Task 1, steps 1 and 2)
4. **A slow backend read.** The event still arrives, `read_end_ns - read_start_ns` shows the delay, and `StopCapture` is still acknowledged. (Task 2, step 4)
5. **A daemon that does not grant event reads.** The client reports `event_reads` false and events with `read` empty, and raises nothing. (Task 3, step 3)

---

### Task 1: Wire types and protocol text

**Files:**
- Modify: `crates/wattch-protocol/src/messages.rs` (`StartCapture`, `StartCaptureAck`, `Event`, new `EventRead`, tests module)
- Modify: `crates/wattch-protocol/src/lib.rs` (`PROTOCOL_VERSION`)
- Modify, to compile only (add `event_reads: false` / `read: None`): `crates/wattch-cli/src/client.rs`, `crates/wattch-cli/tests/capture.rs`, `crates/wattch-daemon/src/server.rs`, `crates/wattch-daemon/tests/session.rs`, `crates/wattch-testd/tests/serve.rs`
- Modify: `docs/protocol-v0.md` (sections "Wire format (v0.2)", "Compatibility", "Raw stream integrity")
- Modify: `proto/wattch/v0/wattch.proto` (`EventRead`, `Event.read`, `StartCapture.event_reads`, `StartCaptureAck.event_reads`; added during execution)

**Interfaces:**
- Produces:

```rust
pub struct StartCapture {
    pub run_id: String,
    pub interval_ms: u64,
    #[serde(default)]
    pub source_ids: Vec<u32>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub event_reads: bool,
}

pub struct StartCaptureAck {
    pub run_id: String,
    pub accepted_source_ids: Vec<u32>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub event_reads: bool,
}

/// Reference from an event to the raw batch read for it.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EventRead {
    pub batch_sequence_no: u64,
    pub read_start_ns: u64,
    pub read_end_ns: u64,
}

pub struct Event {
    // existing fields unchanged
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub read: Option<EventRead>,
}
```

- [ ] **Step 1: Write the failing tests** in the `tests` module of `messages.rs`:

```rust
#[test]
fn event_read_fields_default_when_absent() {
    let start: StartCapture =
        serde_json::from_str(r#"{"run_id":"r","interval_ms":10}"#).unwrap();
    assert!(!start.event_reads);
    let ack: StartCaptureAck =
        serde_json::from_str(r#"{"run_id":"r","accepted_source_ids":[1]}"#).unwrap();
    assert!(!ack.event_reads);
    let event: Event = serde_json::from_str(
        r#"{"event_id":"e","run_id":"r","node_id":"n","monotonic_ns":42,"kind":"K","labels":{}}"#,
    )
    .unwrap();
    assert_eq!(event.read, None);
}

#[test]
fn json_shape_is_unchanged_when_event_reads_are_off() {
    let start = StartCapture { run_id: "r".into(), interval_ms: 10, source_ids: vec![1], event_reads: false };
    assert_eq!(
        serde_json::to_string(&start).unwrap(),
        r#"{"run_id":"r","interval_ms":10,"source_ids":[1]}"#
    );
    let event = Event {
        event_id: "e".into(), run_id: "r".into(), node_id: "n".into(),
        monotonic_ns: 42, kind: "K".into(), labels: BTreeMap::new(), read: None,
    };
    assert!(!serde_json::to_string(&event).unwrap().contains("read"));
}

#[test]
fn event_read_round_trips() {
    let read = EventRead { batch_sequence_no: 7, read_start_ns: 100, read_end_ns: 130 };
    let json = serde_json::to_string(&read).unwrap();
    assert_eq!(json, r#"{"batch_sequence_no":7,"read_start_ns":100,"read_end_ns":130}"#);
    assert_eq!(serde_json::from_str::<EventRead>(&json).unwrap(), read);
}
```

- [ ] **Step 2: Run them to see them fail**

Run: `cargo test -p wattch-protocol event_read`
Expected: compile error, `EventRead` and the new fields do not exist.

- [ ] **Step 3: Add the types** exactly as in Interfaces, set `PROTOCOL_VERSION` to `"0.2.1"`, and extend `round_trips_every_message_kind` with an `Event` that has `read: Some(..)`.

- [ ] **Step 4: Make the workspace compile.** Add `event_reads: false` to every `StartCapture { .. }` and `StartCaptureAck { .. }` literal and `read: None` to every `Event { .. }` literal in the files listed above. No behaviour changes in this task: the daemon still ignores the flag.

- [ ] **Step 5: Run the checks**

Run: `cargo test --workspace && just lint`
Expected: PASS, including the three new tests and the existing `raw_sample_json_shape_remains_unchanged`.

- [ ] **Step 6: Document the wire change in `docs/protocol-v0.md`.** State, in the three sections named above: the `event_reads` request and its echo in the ack; the `read` reference and what its three fields mean; that the read batch is written before the event's `EventBatch` but other raw batches may come between them; that `Event.monotonic_ns` is still the receipt stamp and `monotonic_ns <= read_start_ns <= read_end_ns`; that a granted capture can still return an event without `read` (rate limit, or the producer has ended); that a sample's own `monotonic_ns` remains the authority for when a value was acquired, and for an independently updating backend it can lie before `read_start_ns`; and that `0.2.1` is frame-compatible with `0.2.0`.

- [ ] **Step 7: Commit**

```bash
git add crates docs/protocol-v0.md
git commit -m "feat(protocol): add opt-in event reads to the wire types (0.2.1)"
```

---

### Task 2: The daemon reads at each event

**Files:**
- Modify: `crates/wattch-daemon/src/server.rs` (`run_capture`, the `StartCapture` arm that calls it)
- Modify: `crates/wattch-daemon/tests/session.rs`
- Modify: `docs/powerd.md` (limits table)

**Interfaces:**
- Consumes: `StartCapture.event_reads`, `StartCaptureAck.event_reads`, `Event.read`, `EventRead` from Task 1.
- Produces: `run_capture` gains two trailing parameters, `event_reads: bool` and `min_event_read_interval: Duration`. Internal to `server.rs`:

```rust
struct EventReadRequest {
    reply: std::sync::mpsc::Sender<Option<EventRead>>,
}
```

Behaviour the tests pin:

- The `StartCapture` arm passes `start.event_reads` and `Duration::from_millis(limits.min_interval_ms)`, and echoes the flag in `StartCaptureAck`.
- The producer's sample-and-write block becomes one helper used by the periodic path and the event path. It takes `read_start_ns = daemon_clock.now_ns()` immediately before `backend.sample_acquired()` and `read_end_ns` immediately after it returns, and returns an `EventRead` with the batch number it wrote.
- The producer's 20 ms sleep slices become `recv_timeout(slice)` on the request channel. A request is served at once: if the last event read is at least `min_event_read_interval` old (or there was none), read, write the batch, reply `Some(read)`; otherwise reply `None`. If the channel is disconnected, sleep the slice as before.
- The reader, on a valid `RecordEvent` with `event_reads` on: take `monotonic_ns` as today, send a request, wait for the reply with `recv()`, and put the answer in `Event.read`. A receive error means the producer has ended: the event is written with `read: None`. With `event_reads` off no request is sent.
- Event-read batches use the same sequence counters as periodic batches and count in `StopCaptureAck`.

- [ ] **Step 1: Write the failing test for the main path** in `session.rs`:

```rust
#[test]
fn event_read_emits_a_bracketed_batch_tied_to_the_event() {
    let (handle, socket_path) = start_server("event-read");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);
    write_message(&mut stream, &Message::StartCapture(StartCapture {
        run_id: "read-run".to_string(), interval_ms: 200, source_ids: vec![1], event_reads: true,
    })).unwrap();
    match read_message(&mut stream).unwrap() {
        Message::StartCaptureAck(ack) => assert!(ack.event_reads),
        other => panic!("expected StartCaptureAck, got {other:?}"),
    }
    write_message(&mut stream, &Message::RecordEvent(RecordEvent {
        run_id: "read-run".to_string(), event_id: "spawn".to_string(),
        kind: "TARGET_SPAWN".to_string(), labels: BTreeMap::new(),
    })).unwrap();

    let mut batches = Vec::new();
    let event = loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(batch) => batches.push(batch),
            Message::EventBatch(batch) => break batch.events[0].clone(),
            other => panic!("unexpected {other:?}"),
        }
    };
    let read = event.read.expect("granted capture must tie a read to the first event");
    assert!(event.monotonic_ns <= read.read_start_ns);
    assert!(read.read_start_ns <= read.read_end_ns);
    let batch = batches.iter().find(|b| b.batch_sequence_no == read.batch_sequence_no)
        .expect("the read batch is written before the event batch");
    assert_eq!(batch.samples.len(), 1);
    assert_eq!(batch.samples[0].source_id, 1);
    let t = batch.samples[0].monotonic_ns;
    assert!(read.read_start_ns <= t && t <= read.read_end_ns);
    match read_message(&mut stream).unwrap() {
        Message::RecordEventAck(ack) => assert_eq!(ack.event, event),
        other => panic!("expected RecordEventAck, got {other:?}"),
    }
    handle.shutdown();
}
```

Use the file's existing shutdown call for `handle` if it is not named `shutdown`.

- [ ] **Step 2: Run it to see it fail**

Run: `cargo test -p wattch-daemon --test session event_read_emits`
Expected: FAIL at `assert!(ack.event_reads)`.

- [ ] **Step 3: Implement** the behaviour listed under Interfaces in `server.rs`.

- [ ] **Step 4: Add `event_read_reports_a_slow_backend_and_stop_still_acks`.** A backend whose `sample()` sleeps 30 ms, served through a `spawn` call like `start_server_with_limits`. Assert `read.read_end_ns - read.read_start_ns >= 30_000_000`, then send `StopCapture` and assert a `StopCaptureAck` whose `batches_sent` equals the number of `RawSampleBatch` frames received on the connection.

- [ ] **Step 5: Add `event_reads_closer_than_the_minimum_interval_are_skipped` and `event_reads_are_off_unless_requested`.** First: limits with `min_interval_ms: 500`, capture `interval_ms: 500`, three `RecordEvent`s sent back to back; assert three `EventBatch` + `RecordEventAck` pairs in order, `read.is_some()` on the first and `read.is_none()` on the other two, and no `Error` frame. Second: `event_reads: false`; assert `!ack.event_reads` and `event.read.is_none()`.

- [ ] **Step 6: Add `producer_panic_during_event_read_does_not_block_the_reader`.** Reuse `FlakyBackend`, the backend the existing panic test drives, and read that test first for how it triggers the panic; request event reads, send a `RecordEvent` once the producer has panicked, and assert the connection closes within 2 s, as `producer_panic_closes_capture_instead_of_leaving_reader_blocked` does today.

- [ ] **Step 7: Run the checks**

Run: `cargo test --workspace && just lint`
Expected: PASS. `record_events_are_daemon_stamped_batched_then_acknowledged` still passes unchanged (it does not request reads).

- [ ] **Step 8: Add one row to the limits table in `docs/powerd.md`:** `minimum event-read spacing    10 milliseconds (the sampling floor)`, and one sentence below it saying closer events are stamped without a read.

- [ ] **Step 9: Commit**

```bash
git add crates/wattch-daemon docs/powerd.md
git commit -m "feat(daemon): read sources at each event when the capture asks for it"
```

---

### Task 3: Python client

**Files:**
- Modify: `clients/python/pywattch/_messages.py` (`Event`, `StartCaptureAck`, `encode_start_capture`, `decode_payload`, new `EventRead`)
- Modify: `clients/python/pywattch/client.py` (`WattchClient.start_capture`)
- Modify: `clients/python/pywattch/__init__.py` (export `EventRead`)
- Modify only if the fake daemon cannot already send a `0.2.0`-shaped ack: `clients/python/tests/conftest.py`
- Test: `clients/python/tests/test_messages.py`, `test_client.py`, `test_integration_testd.py`, `test_package_exports.py`

**Interfaces:**
- Consumes: the JSON shapes of Task 1 and the daemon behaviour of Task 2 (through the `wattch-testd` binary).
- Produces:

```python
@dataclass(frozen=True)
class EventRead:
    batch_sequence_no: int
    read_start_ns: int
    read_end_ns: int
    # from_dict(data) / to_dict(), same style as Event

class Event:            # adds
    read: EventRead | None = None       # to_dict() omits "read" when None

class StartCaptureAck:  # adds
    event_reads: bool = False

def encode_start_capture(run_id: str, interval_ms: int, source_ids: list[int],
                         event_reads: bool = False) -> bytes   # key present only when True

WattchClient.start_capture(..., *, on_raw_batch=None, on_event_batch=None,
                           event_reads: bool = False) -> StartCaptureAck
```

`start_capture` never raises because reads were not granted. The caller checks `ack.event_reads`.

- [ ] **Step 1: Write the failing message tests** in `test_messages.py`:

```python
def test_event_read_shapes_match_rust_json():
    assert json.loads(encode_start_capture("run-1", 10, [1])) == {
        "run_id": "run-1", "interval_ms": 10, "source_ids": [1]}
    assert json.loads(encode_start_capture("run-1", 10, [1], event_reads=True)) == {
        "run_id": "run-1", "interval_ms": 10, "source_ids": [1], "event_reads": True}
    payload = {"event_id": "e", "run_id": "run-1", "node_id": "n", "monotonic_ns": 42,
               "kind": "TARGET_SPAWN", "labels": {},
               "read": {"batch_sequence_no": 7, "read_start_ns": 100, "read_end_ns": 130}}
    event = Event.from_dict(payload)
    assert event.read == EventRead(batch_sequence_no=7, read_start_ns=100, read_end_ns=130)
    assert event.to_dict() == payload
    del payload["read"]
    assert Event.from_dict(payload).read is None
    assert "read" not in Event.from_dict(payload).to_dict()
```

- [ ] **Step 2: Run to see it fail**

Run: `clients/python/.venv/bin/python -m pytest clients/python/tests/test_messages.py -k event_read -v`
Expected: FAIL, `EventRead` cannot be imported.

- [ ] **Step 3: Write the failing client tests.** In `test_client.py`, with the fake daemon: `test_start_capture_reports_ungranted_event_reads` (fake daemon answers a `0.2.0`-shaped ack with no `event_reads` key; assert `ack.event_reads is False`, a recorded event has `read is None`, nothing raises). In `test_integration_testd.py`, against the real binary: `test_event_reads_tie_a_batch_to_the_event` (start with `event_reads=True`; assert `ack.event_reads`; record one event; assert `ack_event.read is not None` and that a raw batch with `batch_sequence_no == read.batch_sequence_no` was delivered before the record call returned).

- [ ] **Step 4: Implement** the Interfaces block, and add `EventRead` to `__all__` and to `test_package_exports.py`.

- [ ] **Step 5: Run the checks**

Run: `just test-python`
Expected: PASS, including the existing `test_v02_event_messages_match_rust_json_shape`.

- [ ] **Step 6: Commit**

```bash
git add clients/python
git commit -m "feat(pywattch): request event reads and expose the read reference"
```

---

## Not in this plan

- **A hardware check of the read.** How old the RAPL value is at an event read, and what the read costs, is a measurement. It is planned and pre-registered in wattch-lab's `NOTEBOOK.md` before any data, after this plan lands on the lab image.
- The `wattch capture` CLI flag for event reads. Nothing in the design needs it yet.
- Reading only the power source at an event. The first version reads every selected source in one backend call; the bracket shows what that costs.
- Parts 2 to 6 of the design: the per-cgroup source, the estimator core, the estimator daemon, the launcher, the validation.
