use std::collections::BTreeMap;
use std::io::Write;
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use wattch_core::{
    EvidenceClass, RawSampleBatch, RawValue, SamplingMode, SourceDescriptor, SourceKind,
    Temporality, Unit,
};
use wattch_daemon::{
    spawn, DaemonIdentity, PeerPolicy, SampleBackend, ServerConfig, ServerHandle, ServerLimits,
    SocketSource,
};
use wattch_protocol::frame::{write_frame, FrameKind, WireError};
use wattch_protocol::messages::{
    error_codes, read_message, write_message, Event, HelloRequest, Message, RecordEvent,
    StartCapture, StopCapture,
};
use wattch_protocol::PROTOCOL_VERSION;

struct CountingBackend {
    descriptors: Vec<SourceDescriptor>,
    tick: u64,
}

fn descriptor(id: u32, path: &str) -> SourceDescriptor {
    SourceDescriptor {
        local_source_id: id,
        source_uid: format!("test://node-test/{path}"),
        node_id: "node-test".to_string(),
        backend: "counting".to_string(),
        kind: SourceKind::CpuPackageEnergy,
        unit: Unit::Joule,
        temporality: Temporality::Cumulative,
        evidence_class: EvidenceClass::RawHardwareCounter,
        source_path: path.to_string(),
        parent_source_uid: None,
        clock_domain: "monotonic".to_string(),
        sampling_mode: SamplingMode::Synthetic,
        nominal_period_ns: Some(1_000_000),
        max_value: None,
        resolution: None,
        labels: BTreeMap::new(),
    }
}

impl CountingBackend {
    fn new() -> Self {
        Self {
            descriptors: vec![
                descriptor(1, "cpu/package/0/energy"),
                descriptor(2, "cpu/package/1/energy"),
            ],
            tick: 0,
        }
    }
}

impl SampleBackend for CountingBackend {
    fn descriptors(&self) -> &[SourceDescriptor] {
        &self.descriptors
    }

    fn sample(&mut self) -> Vec<(u32, RawValue)> {
        self.tick += 1;
        vec![
            (1, RawValue::F64(100.0 + self.tick as f64)),
            (2, RawValue::F64(200.0 + self.tick as f64)),
        ]
    }
}

fn start_server(name: &str) -> (ServerHandle, PathBuf) {
    start_server_with_limits(name, ServerLimits::default())
}

fn start_server_with_limits(name: &str, limits: ServerLimits) -> (ServerHandle, PathBuf) {
    start_server_with_backend(name, limits, || Box::new(CountingBackend::new()))
}

fn start_server_with_backend<F>(
    name: &str,
    limits: ServerLimits,
    factory: F,
) -> (ServerHandle, PathBuf)
where
    F: Fn() -> Box<dyn SampleBackend> + Send + Sync + 'static,
{
    let socket_path = std::env::temp_dir().join(format!(
        "wattch-daemon-test-{name}-{}.sock",
        std::process::id()
    ));
    let _ = std::fs::remove_file(&socket_path);
    let handle = spawn(
        ServerConfig {
            socket: SocketSource::Bind(socket_path.clone()),
            identity: DaemonIdentity {
                daemon_name: "wattch-daemon-test".to_string(),
                daemon_version: "0.0.0".to_string(),
                node_id: "node-test".to_string(),
            },
            peer_policy: PeerPolicy::with_grants(&[], &[]),
            limits,
        },
        factory,
    )
    .expect("server should start");
    (handle, socket_path)
}

#[test]
fn rejects_amplifying_capture_requests_without_killing_session() {
    let (handle, socket_path) = start_server("bounded-requests");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);

    let invalid = [
        StartCapture {
            run_id: String::new(),
            interval_ms: 10,
            source_ids: vec![],
            event_reads: false,
            cgroup_path: None,
        },
        StartCapture {
            run_id: "x".repeat(257),
            interval_ms: 10,
            source_ids: vec![],
            event_reads: false,
            cgroup_path: None,
        },
        StartCapture {
            run_id: "too-fast".to_string(),
            interval_ms: 1,
            source_ids: vec![],
            event_reads: false,
            cgroup_path: None,
        },
        StartCapture {
            run_id: "duplicates".to_string(),
            interval_ms: 10,
            source_ids: vec![1, 1],
            event_reads: false,
            cgroup_path: None,
        },
    ];
    for request in invalid {
        write_message(&mut stream, &Message::StartCapture(request)).unwrap();
        match read_message(&mut stream).unwrap() {
            Message::Error(error) => assert_eq!(error.code, error_codes::INVALID_REQUEST),
            other => panic!("expected INVALID_REQUEST, got {other:?}"),
        }
    }

    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "valid-after-errors".to_string(),
            interval_ms: 10,
            source_ids: vec![1],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    assert!(matches!(
        read_message(&mut stream).unwrap(),
        Message::StartCaptureAck(_)
    ));
    write_message(
        &mut stream,
        &Message::StopCapture(StopCapture {
            run_id: "valid-after-errors".to_string(),
        }),
    )
    .unwrap();
    loop {
        if matches!(
            read_message(&mut stream).unwrap(),
            Message::StopCaptureAck(_)
        ) {
            break;
        }
    }
    handle.shutdown();
}

#[test]
fn handshake_and_idle_reads_have_deadlines() {
    let limits = ServerLimits {
        hello_timeout: Duration::from_millis(40),
        session_idle_timeout: Duration::from_millis(40),
        ..Default::default()
    };
    let (handle, socket_path) = start_server_with_limits("read-deadlines", limits);

    let mut silent = UnixStream::connect(&socket_path).unwrap();
    silent
        .set_read_timeout(Some(Duration::from_secs(1)))
        .unwrap();
    match read_message(&mut silent).unwrap() {
        Message::Error(error) => assert_eq!(error.code, error_codes::TIMEOUT),
        other => panic!("expected handshake TIMEOUT, got {other:?}"),
    }

    let mut trickle = UnixStream::connect(&socket_path).unwrap();
    trickle
        .set_read_timeout(Some(Duration::from_secs(1)))
        .unwrap();
    trickle.write_all(b"W").unwrap();
    std::thread::sleep(Duration::from_millis(60));
    match read_message(&mut trickle).unwrap() {
        Message::Error(error) => assert_eq!(error.code, error_codes::TIMEOUT),
        other => panic!("expected partial-frame TIMEOUT, got {other:?}"),
    }

    let mut idle = UnixStream::connect(&socket_path).unwrap();
    idle.set_read_timeout(Some(Duration::from_secs(1))).unwrap();
    hello(&mut idle);
    match read_message(&mut idle).unwrap() {
        Message::Error(error) => assert_eq!(error.code, error_codes::TIMEOUT),
        other => panic!("expected idle TIMEOUT, got {other:?}"),
    }
    handle.shutdown();
}

#[test]
fn global_connection_limit_rejects_excess_sessions() {
    let limits = ServerLimits {
        max_connections: 1,
        max_connections_per_uid: 1,
        ..Default::default()
    };
    let (handle, socket_path) = start_server_with_limits("connection-limit", limits);
    let mut first = UnixStream::connect(&socket_path).unwrap();
    hello(&mut first);

    let mut second = UnixStream::connect(&socket_path).unwrap();
    second
        .set_read_timeout(Some(Duration::from_secs(1)))
        .unwrap();
    match read_message(&mut second).unwrap() {
        Message::Error(error) => assert_eq!(error.code, error_codes::RESOURCE_EXHAUSTED),
        other => panic!("expected RESOURCE_EXHAUSTED, got {other:?}"),
    }
    drop(first);
    handle.shutdown();
}

#[test]
fn active_capture_limit_and_max_duration_are_enforced() {
    let limits = ServerLimits {
        max_active_captures: 1,
        max_active_captures_per_uid: 1,
        max_capture_duration: Duration::from_millis(80),
        ..Default::default()
    };
    let (handle, socket_path) = start_server_with_limits("capture-limit", limits);
    let mut first = UnixStream::connect(&socket_path).unwrap();
    let mut second = UnixStream::connect(&socket_path).unwrap();
    hello(&mut first);
    hello(&mut second);

    let start = |run_id: &str| {
        Message::StartCapture(StartCapture {
            run_id: run_id.to_string(),
            interval_ms: 10,
            source_ids: vec![],
            event_reads: false,
            cgroup_path: None,
        })
    };
    write_message(&mut first, &start("held-capture")).unwrap();
    assert!(matches!(
        read_message(&mut first).unwrap(),
        Message::StartCaptureAck(_)
    ));

    write_message(&mut second, &start("rejected-capture")).unwrap();
    match read_message(&mut second).unwrap() {
        Message::Error(error) => assert_eq!(error.code, error_codes::RESOURCE_EXHAUSTED),
        other => panic!("expected RESOURCE_EXHAUSTED, got {other:?}"),
    }

    first
        .set_read_timeout(Some(Duration::from_secs(1)))
        .unwrap();
    loop {
        match read_message(&mut first).unwrap() {
            Message::RawSampleBatch(_) => {}
            Message::Error(error) => {
                assert_eq!(error.code, error_codes::TIMEOUT);
                break;
            }
            other => panic!("expected batch or TIMEOUT, got {other:?}"),
        }
    }
    handle.shutdown();
}

fn hello(stream: &mut UnixStream) -> Message {
    write_message(
        stream,
        &Message::HelloRequest(HelloRequest {
            client_name: "session-test".to_string(),
            client_version: "0.0.0".to_string(),
            protocol_version: PROTOCOL_VERSION.to_string(),
        }),
    )
    .unwrap();
    read_message(stream).unwrap()
}

#[test]
fn hello_exposes_descriptors() {
    let (handle, socket_path) = start_server("hello");
    let mut stream = UnixStream::connect(&socket_path).unwrap();

    match hello(&mut stream) {
        Message::HelloResponse(response) => {
            assert_eq!(response.node_id, "node-test");
            assert_eq!(response.protocol_version, PROTOCOL_VERSION);
            assert_eq!(response.sources.len(), 2);
            assert_eq!(response.sources[0].local_source_id, 1);
        }
        other => panic!("expected HelloResponse, got {other:?}"),
    }

    handle.shutdown();
}

#[test]
fn daemon_clock_identity_is_shared_across_connections_and_changes_on_restart() {
    let (handle, socket_path) = start_server("clock-identity");
    let mut first = UnixStream::connect(&socket_path).unwrap();
    let mut second = UnixStream::connect(&socket_path).unwrap();

    let first_clock = match hello(&mut first) {
        Message::HelloResponse(response) => response.clock_instance_id,
        other => panic!("expected HelloResponse, got {other:?}"),
    };
    let second_clock = match hello(&mut second) {
        Message::HelloResponse(response) => response.clock_instance_id,
        other => panic!("expected HelloResponse, got {other:?}"),
    };
    assert!(!first_clock.is_empty());
    assert_eq!(second_clock, first_clock);
    drop(first);
    drop(second);
    handle.shutdown();

    let (restarted, _) = start_server("clock-identity");
    let mut stream = UnixStream::connect(restarted.socket_path()).unwrap();
    let restarted_clock = match hello(&mut stream) {
        Message::HelloResponse(response) => response.clock_instance_id,
        other => panic!("expected HelloResponse, got {other:?}"),
    };
    assert_ne!(restarted_clock, first_clock);
    drop(stream);
    restarted.shutdown();
}

#[test]
fn sample_timestamps_share_the_daemon_epoch_across_connections() {
    let (handle, socket_path) = start_server("shared-clock-epoch");

    let mut first = UnixStream::connect(&socket_path).unwrap();
    hello(&mut first);
    // A connection-relative clock would include this delay only in the first
    // capture and reset close to zero for the second connection.
    std::thread::sleep(Duration::from_millis(50));
    let first_timestamp = capture_one_timestamp(&mut first, "first-clock-run");
    drop(first);

    let mut second = UnixStream::connect(&socket_path).unwrap();
    hello(&mut second);
    let second_timestamp = capture_one_timestamp(&mut second, "second-clock-run");
    assert!(
        second_timestamp > first_timestamp,
        "later connections must continue the daemon clock: {second_timestamp} <= {first_timestamp}"
    );

    drop(second);
    handle.shutdown();
}

fn capture_one_timestamp(stream: &mut UnixStream, run_id: &str) -> u64 {
    write_message(
        stream,
        &Message::StartCapture(StartCapture {
            run_id: run_id.to_string(),
            interval_ms: 10,
            source_ids: vec![1],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    assert!(matches!(
        read_message(stream).unwrap(),
        Message::StartCaptureAck(_)
    ));
    let timestamp = loop {
        if let Message::RawSampleBatch(batch) = read_message(stream).unwrap() {
            break batch.samples[0].monotonic_ns;
        }
    };
    write_message(
        stream,
        &Message::StopCapture(StopCapture {
            run_id: run_id.to_string(),
        }),
    )
    .unwrap();
    loop {
        if matches!(read_message(stream).unwrap(), Message::StopCaptureAck(_)) {
            break;
        }
    }
    timestamp
}

struct CaptureLifecycleBackend {
    descriptors: Vec<SourceDescriptor>,
    events: Arc<Mutex<Vec<&'static str>>>,
    samples: Arc<AtomicUsize>,
}

impl SampleBackend for CaptureLifecycleBackend {
    fn descriptors(&self) -> &[SourceDescriptor] {
        &self.descriptors
    }

    fn begin_capture(&mut self) {
        self.events
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .push("begin");
    }

    fn sample(&mut self) -> Vec<(u32, RawValue)> {
        self.events
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .push("sample");
        let value = self.samples.fetch_add(1, Ordering::SeqCst) as f64;
        vec![(1, RawValue::F64(value))]
    }
}

#[test]
fn accepted_capture_calls_begin_once_before_sampling() {
    let events = Arc::new(Mutex::new(Vec::new()));
    let samples = Arc::new(AtomicUsize::new(0));
    let socket_path = std::env::temp_dir().join(format!(
        "wattch-daemon-test-capture-begin-{}.sock",
        std::process::id()
    ));
    let _ = std::fs::remove_file(&socket_path);

    let factory_events = Arc::clone(&events);
    let factory_samples = Arc::clone(&samples);
    let handle = spawn(
        ServerConfig {
            socket: SocketSource::Bind(socket_path.clone()),
            identity: DaemonIdentity {
                daemon_name: "wattch-daemon-test".to_string(),
                daemon_version: "0.0.0".to_string(),
                node_id: "node-test".to_string(),
            },
            peer_policy: PeerPolicy::with_grants(&[], &[]),
            limits: Default::default(),
        },
        move || {
            Box::new(CaptureLifecycleBackend {
                descriptors: vec![descriptor(1, "cpu/package/0/energy")],
                events: Arc::clone(&factory_events),
                samples: Arc::clone(&factory_samples),
            })
        },
    )
    .expect("server should start");

    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);

    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "invalid-before-capture".to_string(),
            interval_ms: 1,
            source_ids: vec![1],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    assert!(matches!(
        read_message(&mut stream).unwrap(),
        Message::Error(_)
    ));

    capture_one_timestamp(&mut stream, "capture-one");
    capture_one_timestamp(&mut stream, "capture-two");

    let events = events
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    let starts: Vec<usize> = events
        .iter()
        .enumerate()
        .filter_map(|(index, event)| (*event == "begin").then_some(index))
        .collect();
    assert_eq!(starts.len(), 2, "only accepted StartCapture calls prepare");
    assert_eq!(starts[0], 0, "capture preparation precedes every sample");
    assert!(events[starts[0] + 1..starts[1]].contains(&"sample"));
    assert!(events[starts[1] + 1..].contains(&"sample"));

    drop(events);
    drop(stream);
    handle.shutdown();
}

#[test]
fn capture_streams_monotonic_batches_then_acks_stop() {
    let (handle, socket_path) = start_server("capture");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);

    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "run-test".to_string(),
            interval_ms: 10,
            source_ids: vec![],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();

    match read_message(&mut stream).unwrap() {
        Message::StartCaptureAck(ack) => {
            assert_eq!(ack.run_id, "run-test");
            assert_eq!(ack.accepted_source_ids, vec![1, 2]);
        }
        other => panic!("expected StartCaptureAck, got {other:?}"),
    }

    let mut batches = Vec::new();
    let deadline = Instant::now() + Duration::from_secs(5);
    while batches.len() < 3 {
        assert!(Instant::now() < deadline, "timed out waiting for batches");
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(batch) => batches.push(batch),
            other => panic!("expected RawSampleBatch, got {other:?}"),
        }
    }

    write_message(
        &mut stream,
        &Message::StopCapture(StopCapture {
            run_id: "run-test".to_string(),
        }),
    )
    .unwrap();

    let ack = loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(batch) => batches.push(batch),
            Message::StopCaptureAck(ack) => break ack,
            other => panic!("expected batch or StopCaptureAck, got {other:?}"),
        }
    };

    assert_eq!(ack.run_id, "run-test");
    assert_eq!(ack.batches_sent, batches.len() as u64);
    assert_eq!(
        ack.samples_sent,
        batches.iter().map(|b| b.samples.len() as u64).sum::<u64>()
    );

    // Batch sequence and per-source sequence numbers must be monotonic.
    for (i, batch) in batches.iter().enumerate() {
        assert_eq!(batch.batch_sequence_no, i as u64);
        assert_eq!(batch.run_id, "run-test");
        for sample in &batch.samples {
            assert_eq!(sample.sequence_no, i as u64);
        }
    }

    // A second capture on the same connection works and keeps sequences rising.
    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "run-test-2".to_string(),
            interval_ms: 10,
            source_ids: vec![1],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::StartCaptureAck(ack) => assert_eq!(ack.accepted_source_ids, vec![1]),
        other => panic!("expected StartCaptureAck, got {other:?}"),
    }
    let next_batch = match read_message(&mut stream).unwrap() {
        Message::RawSampleBatch(batch) => batch,
        other => panic!("expected RawSampleBatch, got {other:?}"),
    };
    assert_eq!(next_batch.batch_sequence_no, batches.len() as u64);
    assert_eq!(next_batch.samples.len(), 1);
    assert!(next_batch.samples[0].sequence_no >= batches.len() as u64);

    handle.shutdown();
}

#[test]
fn record_events_are_daemon_stamped_batched_then_acknowledged() {
    const EVENT_COUNT: usize = 24;

    let (handle, socket_path) = start_server("record-events");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);

    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "event-run".to_string(),
            interval_ms: 10,
            source_ids: vec![1],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    assert!(matches!(
        read_message(&mut stream).unwrap(),
        Message::StartCaptureAck(_)
    ));

    for index in 0..EVENT_COUNT {
        write_message(
            &mut stream,
            &Message::RecordEvent(RecordEvent {
                run_id: "event-run".to_string(),
                event_id: format!("event-{index}"),
                kind: "TARGET_PROGRESS".to_string(),
                labels: BTreeMap::from([("index".to_string(), index.to_string())]),
            }),
        )
        .unwrap();
    }

    let mut raw_batches = Vec::new();
    let mut events_seen = 0;
    while events_seen < EVENT_COUNT {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(batch) => raw_batches.push(batch),
            Message::EventBatch(batch) => {
                assert_eq!(batch.run_id, "event-run");
                assert_eq!(batch.node_id, "node-test");
                assert_eq!(batch.batch_sequence_no, events_seen as u64);
                assert_eq!(batch.events.len(), 1);
                let event = &batch.events[0];
                assert_eq!(event.event_id, format!("event-{events_seen}"));
                assert_eq!(event.run_id, batch.run_id);
                assert_eq!(event.node_id, batch.node_id);
                assert_eq!(event.kind, "TARGET_PROGRESS");
                assert_eq!(event.labels.get("index"), Some(&events_seen.to_string()));

                // The pair is written under one lock: no raw batch can be
                // interleaved, and the acknowledgement proves this exact
                // authoritative event has already been emitted.
                match read_message(&mut stream).unwrap() {
                    Message::RecordEventAck(ack) => assert_eq!(ack.event, *event),
                    other => panic!("expected RecordEventAck after EventBatch, got {other:?}"),
                }
                events_seen += 1;
            }
            other => panic!("expected raw/event frame, got {other:?}"),
        }
    }

    write_message(
        &mut stream,
        &Message::StopCapture(StopCapture {
            run_id: "event-run".to_string(),
        }),
    )
    .unwrap();
    let stop_ack = loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(batch) => raw_batches.push(batch),
            Message::StopCaptureAck(ack) => break ack,
            other => panic!("expected raw batch or StopCaptureAck, got {other:?}"),
        }
    };
    assert_eq!(stop_ack.batches_sent, raw_batches.len() as u64);
    assert_eq!(
        stop_ack.samples_sent,
        raw_batches
            .iter()
            .map(|batch| batch.samples.len() as u64)
            .sum::<u64>()
    );
    for (expected, batch) in raw_batches.iter().enumerate() {
        assert_eq!(batch.batch_sequence_no, expected as u64);
    }

    // Event batches keep a sequence namespace separate from raw samples and
    // continue monotonically across captures on the same connection.
    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "event-run-2".to_string(),
            interval_ms: 10,
            source_ids: vec![1],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    assert!(matches!(
        read_message(&mut stream).unwrap(),
        Message::StartCaptureAck(_)
    ));
    write_message(
        &mut stream,
        &Message::RecordEvent(RecordEvent {
            run_id: "event-run-2".to_string(),
            event_id: "event-0".to_string(),
            kind: "TARGET_EXIT".to_string(),
            labels: BTreeMap::new(),
        }),
    )
    .unwrap();
    loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(_) => {}
            Message::EventBatch(batch) => {
                assert_eq!(batch.batch_sequence_no, EVENT_COUNT as u64);
                assert!(matches!(
                    read_message(&mut stream).unwrap(),
                    Message::RecordEventAck(_)
                ));
                break;
            }
            other => panic!("expected raw/event frame, got {other:?}"),
        }
    }

    drop(stream);
    handle.shutdown();
}

/// Extra wait on top of a minimum read spacing, so an event sent after it is
/// clearly past the spacing.
const SPACING_MARGIN: Duration = Duration::from_millis(20);

/// The default daemon's minimum spacing between any two reads of a capture.
fn default_read_spacing() -> Duration {
    Duration::from_millis(ServerLimits::default().min_interval_ms)
}

/// Read a capture's opening raw batch, then wait a little past
/// `read_spacing`. An event closer than the minimum spacing to the
/// capture's previous read, the opening read included, is stamped without a
/// read, so tests that expect a read wait here before sending the event.
fn read_opening_batch_then_wait(stream: &mut UnixStream, read_spacing: Duration) -> RawSampleBatch {
    let batch = match read_message(stream).unwrap() {
        Message::RawSampleBatch(batch) => batch,
        other => panic!("expected the opening RawSampleBatch, got {other:?}"),
    };
    std::thread::sleep(read_spacing + SPACING_MARGIN);
    batch
}

#[test]
fn event_read_emits_a_bracketed_batch_tied_to_the_event() {
    let (handle, socket_path) = start_server("event-read");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);
    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "read-run".to_string(),
            interval_ms: 200,
            source_ids: vec![1],
            event_reads: true,
            cgroup_path: None,
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::StartCaptureAck(ack) => assert!(ack.event_reads),
        other => panic!("expected StartCaptureAck, got {other:?}"),
    }
    let mut batches = vec![read_opening_batch_then_wait(
        &mut stream,
        default_read_spacing(),
    )];
    write_message(
        &mut stream,
        &Message::RecordEvent(RecordEvent {
            run_id: "read-run".to_string(),
            event_id: "spawn".to_string(),
            kind: "TARGET_SPAWN".to_string(),
            labels: BTreeMap::new(),
        }),
    )
    .unwrap();

    let event = loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(batch) => batches.push(batch),
            Message::EventBatch(batch) => break batch.events[0].clone(),
            other => panic!("unexpected {other:?}"),
        }
    };
    let read = event
        .read
        .clone()
        .expect("granted capture must tie a read to the first event");
    assert!(event.monotonic_ns <= read.read_start_ns);
    assert!(read.read_start_ns <= read.read_end_ns);
    let batch = batches
        .iter()
        .find(|b| b.batch_sequence_no == read.batch_sequence_no)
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

const SLOW_READ: Duration = Duration::from_millis(30);

/// A backend whose every read takes at least [`SLOW_READ`].
struct SlowBackend {
    descriptors: Vec<SourceDescriptor>,
    tick: u64,
}

impl SampleBackend for SlowBackend {
    fn descriptors(&self) -> &[SourceDescriptor] {
        &self.descriptors
    }

    fn sample(&mut self) -> Vec<(u32, RawValue)> {
        std::thread::sleep(SLOW_READ);
        self.tick += 1;
        vec![(1, RawValue::F64(self.tick as f64))]
    }
}

#[test]
fn event_read_reports_a_slow_backend_and_stop_still_acks() {
    let (handle, socket_path) =
        start_server_with_backend("slow-event-read", ServerLimits::default(), || {
            Box::new(SlowBackend {
                descriptors: vec![descriptor(1, "cpu/package/0/energy")],
                tick: 0,
            })
        });
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);
    // A 10 ms interval against 30 ms reads keeps the producer inside a
    // backend read most of the time, so StopCapture usually lands in one.
    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "slow-run".to_string(),
            interval_ms: 10,
            source_ids: vec![1],
            event_reads: true,
            cgroup_path: None,
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::StartCaptureAck(ack) => assert!(ack.event_reads),
        other => panic!("expected StartCaptureAck, got {other:?}"),
    }
    write_message(
        &mut stream,
        &Message::RecordEvent(RecordEvent {
            run_id: "slow-run".to_string(),
            event_id: "spawn".to_string(),
            kind: "TARGET_SPAWN".to_string(),
            labels: BTreeMap::new(),
        }),
    )
    .unwrap();

    let mut raw_batches = Vec::new();
    let event = loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(batch) => raw_batches.push(batch),
            Message::EventBatch(batch) => break batch.events[0].clone(),
            other => panic!("unexpected {other:?}"),
        }
    };
    let read = event
        .read
        .clone()
        .expect("granted capture must tie a read to the first event");
    assert!(
        read.read_end_ns - read.read_start_ns >= SLOW_READ.as_nanos() as u64,
        "the read bracket must include the backend's delay: {read:?}"
    );
    match read_message(&mut stream).unwrap() {
        Message::RecordEventAck(ack) => assert_eq!(ack.event, event),
        other => panic!("expected RecordEventAck, got {other:?}"),
    }

    write_message(
        &mut stream,
        &Message::StopCapture(StopCapture {
            run_id: "slow-run".to_string(),
        }),
    )
    .unwrap();
    let stop_ack = loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(batch) => raw_batches.push(batch),
            Message::StopCaptureAck(ack) => break ack,
            other => panic!("expected raw batch or StopCaptureAck, got {other:?}"),
        }
    };
    // The event-read batch shares the raw counters and counts in the ack.
    assert_eq!(stop_ack.batches_sent, raw_batches.len() as u64);
    assert_eq!(
        stop_ack.samples_sent,
        raw_batches
            .iter()
            .map(|batch| batch.samples.len() as u64)
            .sum::<u64>()
    );
    for (expected, batch) in raw_batches.iter().enumerate() {
        assert_eq!(batch.batch_sequence_no, expected as u64);
    }
    handle.shutdown();
}

#[test]
fn event_reads_closer_than_the_minimum_interval_are_skipped() {
    let read_spacing = Duration::from_millis(200);
    let limits = ServerLimits {
        min_interval_ms: read_spacing.as_millis() as u64,
        ..Default::default()
    };
    let (handle, socket_path) = start_server_with_limits("event-read-spacing", limits);
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);
    // A long interval leaves the opening read as the capture's only periodic
    // read, so after the wait below every read is an event read.
    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "burst-run".to_string(),
            interval_ms: 60_000,
            source_ids: vec![1],
            event_reads: true,
            cgroup_path: None,
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::StartCaptureAck(ack) => assert!(ack.event_reads),
        other => panic!("expected StartCaptureAck, got {other:?}"),
    }
    read_opening_batch_then_wait(&mut stream, read_spacing);
    for index in 0..3 {
        write_message(
            &mut stream,
            &Message::RecordEvent(RecordEvent {
                run_id: "burst-run".to_string(),
                event_id: format!("burst-{index}"),
                kind: "TARGET_PROGRESS".to_string(),
                labels: BTreeMap::new(),
            }),
        )
        .unwrap();
    }

    let mut events = Vec::new();
    while events.len() < 3 {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(_) => {}
            Message::EventBatch(batch) => {
                let event = batch.events[0].clone();
                assert_eq!(event.event_id, format!("burst-{}", events.len()));
                match read_message(&mut stream).unwrap() {
                    Message::RecordEventAck(ack) => assert_eq!(ack.event, event),
                    other => panic!("expected RecordEventAck after EventBatch, got {other:?}"),
                }
                events.push(event);
            }
            // An Error frame lands here too: a skipped read is not an error.
            other => panic!("expected raw/event frame, got {other:?}"),
        }
    }
    assert!(events[0].read.is_some(), "the first event is read");
    assert!(events[1].read.is_none(), "a closer event is not read");
    assert!(events[2].read.is_none(), "a closer event is not read");

    // Past the spacing from the first event's read, the next event is read
    // again, from a later raw batch.
    std::thread::sleep(read_spacing + SPACING_MARGIN);
    write_message(
        &mut stream,
        &Message::RecordEvent(RecordEvent {
            run_id: "burst-run".to_string(),
            event_id: "after-spacing".to_string(),
            kind: "TARGET_PROGRESS".to_string(),
            labels: BTreeMap::new(),
        }),
    )
    .unwrap();
    let later = loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(_) => {}
            Message::EventBatch(batch) => break batch.events[0].clone(),
            other => panic!("expected raw/event frame, got {other:?}"),
        }
    };
    match read_message(&mut stream).unwrap() {
        Message::RecordEventAck(ack) => assert_eq!(ack.event, later),
        other => panic!("expected RecordEventAck after EventBatch, got {other:?}"),
    }
    let first_read = events[0].read.as_ref().unwrap();
    let later_read = later
        .read
        .as_ref()
        .expect("an event past the minimum spacing is read again");
    assert!(later_read.batch_sequence_no > first_read.batch_sequence_no);
    handle.shutdown();
}

#[test]
fn event_and_periodic_reads_keep_the_minimum_spacing() {
    let read_spacing = Duration::from_millis(150);
    let limits = ServerLimits {
        min_interval_ms: read_spacing.as_millis() as u64,
        ..Default::default()
    };
    let (handle, socket_path) = start_server_with_limits("read-spacing-periodic", limits);
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);
    // Periodic reads every 300 ms. The second event lands between the
    // spacing after the opening read and the next periodic read, so less
    // than the spacing is left before that periodic read is due.
    let interval = Duration::from_millis(300);
    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "spacing-run".to_string(),
            interval_ms: interval.as_millis() as u64,
            source_ids: vec![1],
            event_reads: true,
            cgroup_path: None,
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::StartCaptureAck(ack) => assert!(ack.event_reads),
        other => panic!("expected StartCaptureAck, got {other:?}"),
    }
    match read_message(&mut stream).unwrap() {
        Message::RawSampleBatch(_) => {}
        other => panic!("expected the opening RawSampleBatch, got {other:?}"),
    }

    // Right after the opening periodic read: stamped without a read.
    let early = record_event_skipping_raw_batches(&mut stream, "spacing-run", "early");
    assert!(
        early.read.is_none(),
        "an event within the spacing of a periodic read is not read"
    );

    // Past the spacing from the opening read, well before the next periodic
    // read is due: read.
    std::thread::sleep(read_spacing + read_spacing / 3);
    let late = record_event_skipping_raw_batches(&mut stream, "spacing-run", "late");
    let read = late
        .read
        .clone()
        .expect("an event past the spacing from the opening read is read");

    // The next periodic read starts at least the spacing after the event
    // read, even though the interval alone would have it sooner.
    let next = loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(batch) if batch.batch_sequence_no > read.batch_sequence_no => {
                break batch
            }
            Message::RawSampleBatch(_) => {}
            other => panic!("expected RawSampleBatch, got {other:?}"),
        }
    };
    // The default backend stamps a reading after its read returns, so the
    // stamp bounds the periodic read's start from above.
    let gap_ns = next.samples[0]
        .monotonic_ns
        .saturating_sub(read.read_start_ns);
    assert!(
        gap_ns >= read_spacing.as_nanos() as u64,
        "periodic reading {gap_ns} ns after the event read started; spacing is {read_spacing:?}"
    );
    handle.shutdown();
}

/// Send one event and return it as daemon-stamped, checking that its
/// acknowledgement follows; raw batches before it are skipped.
fn record_event_skipping_raw_batches(
    stream: &mut UnixStream,
    run_id: &str,
    event_id: &str,
) -> Event {
    write_message(
        stream,
        &Message::RecordEvent(RecordEvent {
            run_id: run_id.to_string(),
            event_id: event_id.to_string(),
            kind: "TARGET_PROGRESS".to_string(),
            labels: BTreeMap::new(),
        }),
    )
    .unwrap();
    let event = loop {
        match read_message(stream).unwrap() {
            Message::RawSampleBatch(_) => {}
            Message::EventBatch(batch) => break batch.events[0].clone(),
            other => panic!("expected raw/event frame, got {other:?}"),
        }
    };
    match read_message(stream).unwrap() {
        Message::RecordEventAck(ack) => assert_eq!(ack.event, event),
        other => panic!("expected RecordEventAck after EventBatch, got {other:?}"),
    }
    event
}

#[test]
fn event_reads_are_off_unless_requested() {
    let (handle, socket_path) = start_server("event-reads-off");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);
    // A long interval leaves the capture's opening read as its only
    // periodic batch, so an event read would show as a second batch.
    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "plain-run".to_string(),
            interval_ms: 60_000,
            source_ids: vec![1],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::StartCaptureAck(ack) => assert!(!ack.event_reads),
        other => panic!("expected StartCaptureAck, got {other:?}"),
    }
    // The producer checks for a stop before its first read, so wait for the
    // opening batch: a stop sent before it would leave no batch to count.
    match read_message(&mut stream).unwrap() {
        Message::RawSampleBatch(_) => {}
        other => panic!("expected the opening RawSampleBatch, got {other:?}"),
    }
    let mut raw_batches = 1;
    write_message(
        &mut stream,
        &Message::RecordEvent(RecordEvent {
            run_id: "plain-run".to_string(),
            event_id: "spawn".to_string(),
            kind: "TARGET_SPAWN".to_string(),
            labels: BTreeMap::new(),
        }),
    )
    .unwrap();

    let event = loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(_) => raw_batches += 1,
            Message::EventBatch(batch) => break batch.events[0].clone(),
            other => panic!("unexpected {other:?}"),
        }
    };
    assert!(event.read.is_none());
    match read_message(&mut stream).unwrap() {
        Message::RecordEventAck(ack) => assert_eq!(ack.event, event),
        other => panic!("expected RecordEventAck, got {other:?}"),
    }

    write_message(
        &mut stream,
        &Message::StopCapture(StopCapture {
            run_id: "plain-run".to_string(),
        }),
    )
    .unwrap();
    let stop_ack = loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(_) => raw_batches += 1,
            Message::StopCaptureAck(ack) => break ack,
            other => panic!("expected raw batch or StopCaptureAck, got {other:?}"),
        }
    };
    assert_eq!(raw_batches, 1, "no read is made for the event");
    assert_eq!(stop_ack.batches_sent, 1);
    handle.shutdown();
}

#[test]
fn record_event_outside_capture_is_rejected_without_killing_session() {
    let (handle, socket_path) = start_server("event-outside-capture");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);

    write_message(
        &mut stream,
        &Message::RecordEvent(RecordEvent {
            run_id: "not-active".to_string(),
            event_id: "target-spawn".to_string(),
            kind: "TARGET_SPAWN".to_string(),
            labels: BTreeMap::new(),
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::Error(error) => assert_eq!(error.code, error_codes::NO_ACTIVE_CAPTURE),
        other => panic!("expected NO_ACTIVE_CAPTURE, got {other:?}"),
    }

    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "usable-after-event-error".to_string(),
            interval_ms: 10,
            source_ids: vec![1],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    assert!(matches!(
        read_message(&mut stream).unwrap(),
        Message::StartCaptureAck(_)
    ));

    drop(stream);
    handle.shutdown();
}

#[test]
fn malformed_and_duplicate_events_are_rejected_without_stopping_capture() {
    let (handle, socket_path) = start_server("invalid-events");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);

    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "event-validation".to_string(),
            interval_ms: 10,
            source_ids: vec![1],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    assert!(matches!(
        read_message(&mut stream).unwrap(),
        Message::StartCaptureAck(_)
    ));

    let event = |event_id: &str| {
        Message::RecordEvent(RecordEvent {
            run_id: "event-validation".to_string(),
            event_id: event_id.to_string(),
            kind: "TARGET_EXEC".to_string(),
            labels: BTreeMap::new(),
        })
    };
    write_message(&mut stream, &event("")).unwrap();
    loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(_) => {}
            Message::Error(error) => {
                assert_eq!(error.code, error_codes::INVALID_REQUEST);
                break;
            }
            other => panic!("expected raw batch or INVALID_REQUEST, got {other:?}"),
        }
    }

    write_message(&mut stream, &event("target-exec")).unwrap();
    loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(_) => {}
            Message::EventBatch(_) => {
                assert!(matches!(
                    read_message(&mut stream).unwrap(),
                    Message::RecordEventAck(_)
                ));
                break;
            }
            other => panic!("expected raw/event frame, got {other:?}"),
        }
    }

    write_message(&mut stream, &event("target-exec")).unwrap();
    loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(_) => {}
            Message::Error(error) => {
                assert_eq!(error.code, error_codes::INVALID_REQUEST);
                assert!(error.message.contains("unique"));
                break;
            }
            other => panic!("expected raw batch or duplicate error, got {other:?}"),
        }
    }

    // The capture remains usable after both request errors.
    write_message(&mut stream, &event("target-exit")).unwrap();
    loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(_) => {}
            Message::EventBatch(_) => {
                assert!(matches!(
                    read_message(&mut stream).unwrap(),
                    Message::RecordEventAck(_)
                ));
                break;
            }
            other => panic!("expected raw/event frame, got {other:?}"),
        }
    }

    drop(stream);
    handle.shutdown();
}

#[test]
fn record_event_cannot_inject_a_marker_into_another_run() {
    let (handle, socket_path) = start_server("event-run-mismatch");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(1)))
        .unwrap();
    hello(&mut stream);

    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "active-run".to_string(),
            interval_ms: 10,
            source_ids: vec![1],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    assert!(matches!(
        read_message(&mut stream).unwrap(),
        Message::StartCaptureAck(_)
    ));
    write_message(
        &mut stream,
        &Message::RecordEvent(RecordEvent {
            run_id: "other-run".to_string(),
            event_id: "target-exec".to_string(),
            kind: "TARGET_EXEC".to_string(),
            labels: BTreeMap::new(),
        }),
    )
    .unwrap();

    loop {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(_) => {}
            Message::Error(error) => {
                assert_eq!(error.code, error_codes::PROTOCOL_VIOLATION);
                assert!(error.message.contains("does not match"));
                break;
            }
            other => panic!("expected raw batch or protocol error, got {other:?}"),
        }
    }
    assert!(matches!(
        read_message(&mut stream),
        Err(WireError::ConnectionClosed)
    ));

    handle.shutdown();
}

#[test]
fn unknown_source_id_is_rejected_without_killing_session() {
    let (handle, socket_path) = start_server("unknown-source");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);

    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "run-bad".to_string(),
            interval_ms: 10,
            source_ids: vec![99],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();

    match read_message(&mut stream).unwrap() {
        Message::Error(err) => assert_eq!(err.code, error_codes::UNKNOWN_SOURCE_ID),
        other => panic!("expected Error, got {other:?}"),
    }

    // Session is still usable.
    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "run-good".to_string(),
            interval_ms: 10,
            source_ids: vec![1],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    assert!(matches!(
        read_message(&mut stream).unwrap(),
        Message::StartCaptureAck(_)
    ));

    handle.shutdown();
}

#[test]
fn stop_without_capture_returns_error() {
    let (handle, socket_path) = start_server("stop-idle");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);

    write_message(
        &mut stream,
        &Message::StopCapture(StopCapture {
            run_id: "none".to_string(),
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::Error(err) => assert_eq!(err.code, error_codes::NO_ACTIVE_CAPTURE),
        other => panic!("expected Error, got {other:?}"),
    }

    handle.shutdown();
}

#[test]
fn non_hello_first_message_is_rejected() {
    let (handle, socket_path) = start_server("bad-first");
    let mut stream = UnixStream::connect(&socket_path).unwrap();

    write_message(
        &mut stream,
        &Message::StopCapture(StopCapture {
            run_id: "x".to_string(),
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::Error(err) => assert_eq!(err.code, error_codes::PROTOCOL_VIOLATION),
        other => panic!("expected Error, got {other:?}"),
    }

    handle.shutdown();
}

#[test]
fn malformed_payload_is_rejected() {
    let (handle, socket_path) = start_server("bad-payload");
    let mut stream = UnixStream::connect(&socket_path).unwrap();

    write_frame(&mut stream, FrameKind::HelloRequest, 0, b"not-json").unwrap();
    match read_message(&mut stream).unwrap() {
        Message::Error(err) => assert_eq!(err.code, error_codes::PROTOCOL_VIOLATION),
        other => panic!("expected Error, got {other:?}"),
    }

    handle.shutdown();
}

/// A backend that samples cleanly `panic_after` times, then panics on the
/// next `sample()` call (simulating a producer that dies mid-capture), first
/// flipping `panicked` so tests can wait for the panic to have actually
/// happened before racing it against a `StopCapture`.
struct FlakyBackend {
    descriptors: Vec<SourceDescriptor>,
    calls: u32,
    panic_after: u32,
    panicked: Arc<AtomicBool>,
}

impl SampleBackend for FlakyBackend {
    fn descriptors(&self) -> &[SourceDescriptor] {
        &self.descriptors
    }

    fn sample(&mut self) -> Vec<(u32, RawValue)> {
        self.calls += 1;
        if self.calls > self.panic_after {
            self.panicked.store(true, Ordering::SeqCst);
            panic!("simulated backend failure after {} calls", self.panic_after);
        }
        vec![
            (1, RawValue::F64(100.0 + self.calls as f64)),
            (2, RawValue::F64(200.0 + self.calls as f64)),
        ]
    }
}

#[test]
fn producer_panic_closes_capture_instead_of_leaving_reader_blocked() {
    let panicked = Arc::new(AtomicBool::new(false));
    let panic_after: u32 = 3;

    let socket_path = std::env::temp_dir().join(format!(
        "wattch-daemon-test-panic-counts-{}.sock",
        std::process::id()
    ));
    let _ = std::fs::remove_file(&socket_path);

    let factory_panicked = Arc::clone(&panicked);
    let handle = spawn(
        ServerConfig {
            socket: SocketSource::Bind(socket_path.clone()),
            identity: DaemonIdentity {
                daemon_name: "wattch-daemon-test".to_string(),
                daemon_version: "0.0.0".to_string(),
                node_id: "node-test".to_string(),
            },
            peer_policy: PeerPolicy::with_grants(&[], &[]),
            limits: Default::default(),
        },
        move || {
            Box::new(FlakyBackend {
                descriptors: vec![
                    descriptor(1, "cpu/package/0/energy"),
                    descriptor(2, "cpu/package/1/energy"),
                ],
                calls: 0,
                panic_after,
                panicked: Arc::clone(&factory_panicked),
            })
        },
    )
    .expect("server should start");

    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);

    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "run-panic".to_string(),
            interval_ms: 10,
            source_ids: vec![],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    assert!(matches!(
        read_message(&mut stream).unwrap(),
        Message::StartCaptureAck(_)
    ));

    let mut batches = Vec::new();
    let deadline = Instant::now() + Duration::from_secs(5);
    while batches.len() < panic_after as usize {
        assert!(Instant::now() < deadline, "timed out waiting for batches");
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(batch) => batches.push(batch),
            other => panic!("expected RawSampleBatch, got {other:?}"),
        }
    }

    // Wait until the producer has actually panicked on its next sample().
    let deadline = Instant::now() + Duration::from_secs(5);
    while !panicked.load(Ordering::SeqCst) {
        assert!(Instant::now() < deadline, "producer never panicked");
        std::thread::sleep(Duration::from_millis(5));
    }

    assert!(
        matches!(read_message(&mut stream), Err(WireError::ConnectionClosed)),
        "a failed producer must tear down the session without waiting for StopCapture"
    );
    assert_eq!(batches.len(), panic_after as usize);

    handle.shutdown();
}

#[test]
fn producer_panic_during_event_read_does_not_block_the_reader() {
    let panicked = Arc::new(AtomicBool::new(false));
    let factory_panicked = Arc::clone(&panicked);
    // One capture slot: the next connection can only take it once the
    // panicked capture's reader has returned.
    let limits = ServerLimits {
        max_active_captures: 1,
        max_active_captures_per_uid: 1,
        ..Default::default()
    };
    // The capture's opening periodic read is the one clean read. The long
    // interval leaves the event read as the next backend call, which panics
    // while the reader waits for its answer.
    let (handle, socket_path) = start_server_with_backend("panic-event-read", limits, move || {
        Box::new(FlakyBackend {
            descriptors: vec![
                descriptor(1, "cpu/package/0/energy"),
                descriptor(2, "cpu/package/1/energy"),
            ],
            calls: 0,
            panic_after: 1,
            panicked: Arc::clone(&factory_panicked),
        })
    });
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);
    // The 2 s read timeout turns a session that stays open into a test
    // failure instead of a hang.
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();

    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "run-panic-read".to_string(),
            interval_ms: 60_000,
            source_ids: vec![],
            event_reads: true,
            cgroup_path: None,
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::StartCaptureAck(ack) => assert!(ack.event_reads),
        other => panic!("expected StartCaptureAck, got {other:?}"),
    }
    read_opening_batch_then_wait(&mut stream, default_read_spacing());

    write_message(
        &mut stream,
        &Message::RecordEvent(RecordEvent {
            run_id: "run-panic-read".to_string(),
            event_id: "spawn".to_string(),
            kind: "TARGET_SPAWN".to_string(),
            labels: BTreeMap::new(),
        }),
    )
    .unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    while !panicked.load(Ordering::SeqCst) {
        assert!(Instant::now() < deadline, "producer never panicked");
        std::thread::sleep(Duration::from_millis(5));
    }

    // The event may still go out, without a read, before the session closes.
    let closed_by = Instant::now() + Duration::from_secs(2);
    loop {
        match read_message(&mut stream) {
            Err(WireError::ConnectionClosed) => break,
            Ok(Message::EventBatch(batch)) => assert!(batch.events[0].read.is_none()),
            Ok(Message::RecordEventAck(ack)) => assert!(ack.event.read.is_none()),
            other => panic!("a failed producer must close the session, got {other:?}"),
        }
        assert!(Instant::now() < closed_by, "session still open after 2 s");
    }

    // The producer's teardown closes the socket even if the reader is stuck,
    // so the close alone proves little. The capture slot is freed only when
    // the reader returns: taking it again proves the reader was not left
    // waiting for an answer that never comes.
    let mut next = UnixStream::connect(&socket_path).unwrap();
    next.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
    hello(&mut next);
    let released_by = Instant::now() + Duration::from_secs(2);
    loop {
        write_message(
            &mut next,
            &Message::StartCapture(StartCapture {
                run_id: "after-panic".to_string(),
                interval_ms: 60_000,
                source_ids: vec![1],
                event_reads: false,
                cgroup_path: None,
            }),
        )
        .unwrap();
        match read_message(&mut next).unwrap() {
            Message::StartCaptureAck(_) => break,
            Message::Error(error) if error.code == error_codes::RESOURCE_EXHAUSTED => {
                assert!(
                    Instant::now() < released_by,
                    "capture slot still held 2 s after the producer panicked"
                );
                std::thread::sleep(Duration::from_millis(10));
            }
            other => panic!("expected StartCaptureAck, got {other:?}"),
        }
    }

    drop(next);
    handle.shutdown();
}

#[test]
fn incompatible_protocol_version_is_rejected() {
    let (handle, socket_path) = start_server("bad-version");
    let mut stream = UnixStream::connect(&socket_path).unwrap();

    write_message(
        &mut stream,
        &Message::HelloRequest(HelloRequest {
            client_name: "old-client".to_string(),
            client_version: "0.0.1".to_string(),
            protocol_version: "9.9.9".to_string(),
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::Error(err) => assert_eq!(err.code, error_codes::UNSUPPORTED_VERSION),
        other => panic!("expected Error, got {other:?}"),
    }

    handle.shutdown();
}

/// SocketSource::Activated covers the systemd-socket-activation serving
/// path on every platform: the test plays the role of systemd by binding
/// the listener itself. The server must serve sessions on it and must NOT
/// unlink the socket file on shutdown — the activator owns its lifecycle.
#[test]
fn activated_listener_serves_and_socket_survives_shutdown() {
    let socket_path = std::env::temp_dir().join(format!(
        "wattch-daemon-test-activated-{}.sock",
        std::process::id()
    ));
    let _ = std::fs::remove_file(&socket_path);
    let listener = std::os::unix::net::UnixListener::bind(&socket_path).unwrap();

    let handle = spawn(
        ServerConfig {
            socket: SocketSource::Activated(listener),
            identity: DaemonIdentity {
                daemon_name: "wattch-daemon-test".to_string(),
                daemon_version: "0.0.0".to_string(),
                node_id: "node-test".to_string(),
            },
            peer_policy: PeerPolicy::with_grants(&[], &[]),
            limits: Default::default(),
        },
        || Box::new(CountingBackend::new()),
    )
    .expect("server should serve a pre-bound listener");
    assert_eq!(handle.socket_path(), socket_path.as_path());

    let mut stream = UnixStream::connect(&socket_path).unwrap();
    match hello(&mut stream) {
        Message::HelloResponse(response) => assert_eq!(response.node_id, "node-test"),
        other => panic!("expected HelloResponse, got {other:?}"),
    }
    drop(stream);

    handle.shutdown();
    assert!(
        socket_path.exists(),
        "activated sockets belong to the activator; shutdown must not unlink"
    );
    let _ = std::fs::remove_file(&socket_path);
}

/// Enabled on platforms with kernel peer credentials (Linux and macOS).
#[cfg(any(target_os = "linux", target_os = "macos"))]
#[test]
fn deny_all_policy_rejects_with_access_denied() {
    let socket_path = std::env::temp_dir().join(format!(
        "wattch-daemon-test-deny-all-{}.sock",
        std::process::id()
    ));
    let _ = std::fs::remove_file(&socket_path);

    let handle = spawn(
        ServerConfig {
            socket: SocketSource::Bind(socket_path.clone()),
            identity: DaemonIdentity {
                daemon_name: "wattch-daemon-test".to_string(),
                daemon_version: "0.0.0".to_string(),
                node_id: "node-test".to_string(),
            },
            // Built literally (fields are public) — with_grants() would
            // always re-admit our own euid.
            peer_policy: PeerPolicy {
                allowed_uids: vec![],
                allowed_gids: vec![],
            },
            limits: Default::default(),
        },
        || Box::new(CountingBackend::new()),
    )
    .expect("server should start");

    let mut stream = UnixStream::connect(&socket_path).unwrap();
    match read_message(&mut stream) {
        Ok(Message::Error(err)) => {
            assert_eq!(err.code, error_codes::ACCESS_DENIED);
            assert_eq!(err.message, "access denied");
        }
        other => panic!("expected ACCESS_DENIED Error frame, got {other:?}"),
    }
    // After the error frame the daemon closes the connection.
    assert!(
        read_message(&mut stream).is_err(),
        "connection must be closed after rejection"
    );

    // Shutdown still works under deny-all: the wake-up connect only needs
    // the accept() to fire; rejection happens after accept.
    handle.shutdown();
}

#[test]
fn stop_capture_wakes_long_interval_producer_immediately() {
    let (handle, socket_path) = start_server("long-interval-stop");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);

    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "long-interval".to_string(),
            interval_ms: 60_000,
            source_ids: vec![],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    assert!(matches!(
        read_message(&mut stream).unwrap(),
        Message::StartCaptureAck(_)
    ));
    // Consume the opening batch so the producer enters its 60 s wait.
    assert!(matches!(
        read_message(&mut stream).unwrap(),
        Message::RawSampleBatch(_)
    ));

    let stop_started = Instant::now();
    write_message(
        &mut stream,
        &Message::StopCapture(StopCapture {
            run_id: "long-interval".to_string(),
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::StopCaptureAck(ack) => {
            assert_eq!(ack.run_id, "long-interval");
            assert_eq!(ack.batches_sent, 1);
        }
        other => panic!("expected StopCaptureAck, got {other:?}"),
    }
    assert!(
        stop_started.elapsed() < Duration::from_millis(250),
        "StopCapture took {:?} on a 60 s interval capture",
        stop_started.elapsed()
    );
    handle.shutdown();
}

#[test]
fn milestone_only_mode_emits_start_milestone_and_stop_without_periodic_ticks() {
    let (handle, socket_path) = start_server("milestone-only");
    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);

    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "milestone-run".to_string(),
            interval_ms: 0,
            source_ids: vec![1],
            event_reads: false,
            cgroup_path: None,
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::StartCaptureAck(ack) => {
            assert_eq!(ack.run_id, "milestone-run");
            assert!(
                ack.event_reads,
                "milestone-only mode must enable event_reads automatically"
            );
        }
        other => panic!("expected StartCaptureAck, got {other:?}"),
    }

    // Opening START batch arrives immediately.
    let opening = match read_message(&mut stream).unwrap() {
        Message::RawSampleBatch(batch) => batch,
        other => panic!("expected opening RawSampleBatch, got {other:?}"),
    };
    assert_eq!(opening.batch_sequence_no, 0);

    // Wait longer than min_interval_ms; no periodic batch may arrive.
    std::thread::sleep(default_read_spacing() + SPACING_MARGIN);

    write_message(
        &mut stream,
        &Message::RecordEvent(RecordEvent {
            run_id: "milestone-run".to_string(),
            event_id: "mid".to_string(),
            kind: "MILESTONE".to_string(),
            labels: BTreeMap::new(),
        }),
    )
    .unwrap();
    let milestone_batch = match read_message(&mut stream).unwrap() {
        Message::RawSampleBatch(batch) => batch,
        other => panic!("expected milestone RawSampleBatch, got {other:?}"),
    };
    assert_eq!(milestone_batch.batch_sequence_no, 1);
    let event_batch = match read_message(&mut stream).unwrap() {
        Message::EventBatch(batch) => batch,
        other => panic!("expected EventBatch, got {other:?}"),
    };
    assert_eq!(
        event_batch.events[0]
            .read
            .as_ref()
            .unwrap()
            .batch_sequence_no,
        1
    );
    assert!(matches!(
        read_message(&mut stream).unwrap(),
        Message::RecordEventAck(_)
    ));

    // Closing STOP batch arrives right before StopCaptureAck.
    write_message(
        &mut stream,
        &Message::StopCapture(StopCapture {
            run_id: "milestone-run".to_string(),
        }),
    )
    .unwrap();
    let closing = match read_message(&mut stream).unwrap() {
        Message::RawSampleBatch(batch) => batch,
        other => panic!("expected closing RawSampleBatch on StopCapture, got {other:?}"),
    };
    assert_eq!(closing.batch_sequence_no, 2);
    match read_message(&mut stream).unwrap() {
        Message::StopCaptureAck(ack) => {
            assert_eq!(ack.batches_sent, 3);
            assert_eq!(ack.samples_sent, 3);
        }
        other => panic!("expected StopCaptureAck, got {other:?}"),
    }
    handle.shutdown();
}

#[test]
fn milestone_only_mode_rejects_interval_average_sources() {
    struct IntervalBackend {
        descriptors: Vec<SourceDescriptor>,
    }
    impl SampleBackend for IntervalBackend {
        fn descriptors(&self) -> &[SourceDescriptor] {
            &self.descriptors
        }
        fn sample(&mut self) -> Vec<(u32, RawValue)> {
            vec![]
        }
    }

    let socket_path = std::env::temp_dir().join(format!(
        "wattch-daemon-test-milestone-interval-{}.sock",
        std::process::id()
    ));
    let _ = std::fs::remove_file(&socket_path);
    let mut avg_labels = BTreeMap::new();
    avg_labels.insert(
        wattch_core::INTERVAL_DURATION_SOURCE_UID_LABEL.to_string(),
        "test://node/dur".to_string(),
    );
    avg_labels.insert(
        wattch_core::INTERVAL_ANCHOR_LABEL.to_string(),
        wattch_core::INTERVAL_ENDS_AT_DAEMON_RECEIPT_TIMESTAMP.to_string(),
    );
    let descriptors = vec![
        SourceDescriptor {
            local_source_id: 1,
            source_uid: "test://node/dur".to_string(),
            node_id: "node-test".to_string(),
            backend: "test".to_string(),
            kind: SourceKind::SampleIntervalDuration,
            unit: Unit::Nanosecond,
            temporality: Temporality::Delta,
            evidence_class: EvidenceClass::ToolDerivedEstimate,
            source_path: "test/dur".to_string(),
            parent_source_uid: None,
            clock_domain: "monotonic".to_string(),
            sampling_mode: SamplingMode::Periodic,
            nominal_period_ns: Some(1_000_000_000),
            max_value: None,
            resolution: None,
            labels: BTreeMap::new(),
        },
        SourceDescriptor {
            local_source_id: 2,
            source_uid: "test://node/cpu_power".to_string(),
            node_id: "node-test".to_string(),
            backend: "test".to_string(),
            kind: SourceKind::CpuPower,
            unit: Unit::Milliwatt,
            temporality: Temporality::IntervalAverage,
            evidence_class: EvidenceClass::ToolDerivedEstimate,
            source_path: "test/cpu_power".to_string(),
            parent_source_uid: None,
            clock_domain: "monotonic".to_string(),
            sampling_mode: SamplingMode::Periodic,
            nominal_period_ns: Some(1_000_000_000),
            max_value: None,
            resolution: None,
            labels: avg_labels,
        },
    ];
    let handle = spawn(
        ServerConfig {
            socket: SocketSource::Bind(socket_path.clone()),
            identity: DaemonIdentity {
                daemon_name: "wattch-daemon-test".to_string(),
                daemon_version: "0.3.0".to_string(),
                node_id: "node-test".to_string(),
            },
            peer_policy: PeerPolicy::with_grants(&[], &[]),
            limits: Default::default(),
        },
        move || {
            Box::new(IntervalBackend {
                descriptors: descriptors.clone(),
            })
        },
    )
    .unwrap();

    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);
    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "bad-milestone".to_string(),
            interval_ms: 0,
            source_ids: vec![],
            event_reads: true,
            cgroup_path: None,
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::Error(err) => {
            assert_eq!(err.code, error_codes::INVALID_REQUEST);
            assert!(err.message.contains("INTERVAL_AVERAGE"));
        }
        other => panic!("expected INVALID_REQUEST for INTERVAL_AVERAGE, got {other:?}"),
    }
    handle.shutdown();
}

#[test]
fn start_capture_with_cgroup_path_returns_dynamic_sources_and_rejects_traversal() {
    struct CgroupStubBackend {
        descriptors: Vec<SourceDescriptor>,
        active: bool,
    }

    impl SampleBackend for CgroupStubBackend {
        fn descriptors(&self) -> &[SourceDescriptor] {
            &self.descriptors
        }

        fn configure_cgroup(
            &mut self,
            cgroup_path: Option<&str>,
        ) -> Result<Vec<SourceDescriptor>, String> {
            self.active = cgroup_path.is_some();
            if let Some(path) = cgroup_path {
                let mut dyn_desc = descriptor(99, "cgroup/cpu/usage_ns");
                dyn_desc
                    .labels
                    .insert("cgroup_path".to_string(), path.to_string());
                Ok(vec![dyn_desc])
            } else {
                Ok(Vec::new())
            }
        }

        fn end_capture(&mut self) {
            self.active = false;
        }

        fn sample(&mut self) -> Vec<(u32, RawValue)> {
            let mut out = vec![(1, RawValue::F64(10.0))];
            if self.active {
                out.push((99, RawValue::I64(500_000)));
            }
            out
        }
    }

    let (handle, socket_path) =
        start_server_with_backend("cgroup-dynamic", ServerLimits::default(), || {
            Box::new(CgroupStubBackend {
                descriptors: vec![descriptor(1, "cpu/package/0/energy")],
                active: false,
            })
        });

    let mut stream = UnixStream::connect(&socket_path).unwrap();
    hello(&mut stream);

    // Path traversal must be rejected without killing the session.
    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "bad-cg".to_string(),
            interval_ms: 0,
            source_ids: vec![],
            event_reads: true,
            cgroup_path: Some("/foo/../etc".to_string()),
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::Error(err) => assert_eq!(err.code, error_codes::INVALID_REQUEST),
        other => panic!("expected INVALID_REQUEST for traversal, got {other:?}"),
    }

    // Valid cgroup_path returns dynamic_sources in StartCaptureAck and streams samples on milestones.
    write_message(
        &mut stream,
        &Message::StartCapture(StartCapture {
            run_id: "good-cg".to_string(),
            interval_ms: 0,
            source_ids: vec![],
            event_reads: true,
            cgroup_path: Some("/wattch-test.slice/leaf".to_string()),
        }),
    )
    .unwrap();
    match read_message(&mut stream).unwrap() {
        Message::StartCaptureAck(ack) => {
            assert_eq!(ack.run_id, "good-cg");
            assert_eq!(ack.dynamic_sources.len(), 1);
            assert_eq!(ack.dynamic_sources[0].local_source_id, 99);
            assert_eq!(ack.dynamic_sources[0].source_path, "cgroup/cpu/usage_ns");
        }
        other => panic!("expected StartCaptureAck, got {other:?}"),
    }

    write_message(
        &mut stream,
        &Message::RecordEvent(RecordEvent {
            run_id: "good-cg".to_string(),
            event_id: "pre-1".to_string(),
            kind: "PRE_WINDOW_START".to_string(),
            labels: BTreeMap::new(),
        }),
    )
    .unwrap();
    let mut saw_dynamic_sample = false;
    for _ in 0..4 {
        match read_message(&mut stream).unwrap() {
            Message::RawSampleBatch(batch) => {
                if batch.samples.iter().any(|s| s.source_id == 99) {
                    saw_dynamic_sample = true;
                }
            }
            Message::RecordEventAck(_) => break,
            Message::EventBatch(_) => {}
            other => panic!("unexpected frame: {other:?}"),
        }
    }
    assert!(saw_dynamic_sample);

    write_message(
        &mut stream,
        &Message::StopCapture(StopCapture {
            run_id: "good-cg".to_string(),
        }),
    )
    .unwrap();
    loop {
        if matches!(
            read_message(&mut stream).unwrap(),
            Message::StopCaptureAck(_)
        ) {
            break;
        }
    }
    handle.shutdown();
}
