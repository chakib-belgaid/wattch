package wattch

import (
	"context"
	"errors"
	"fmt"
	"math"
	"net"
	"slices"
	"sort"
	"strings"
	"sync"
	"time"
)

const (
	// Version is the gowattch client version sent in the HelloRequest.
	Version = "0.6.2"
	// DefaultClientName is the client name sent in the HelloRequest when
	// none is configured.
	DefaultClientName = "gowattch"
	// DefaultControlTimeout bounds a control exchange (Dial, StartCapture,
	// RecordEvent) whose context has no deadline.
	DefaultControlTimeout = 5 * time.Second
	// DefaultStopGrace bounds StopCapture, including the drain of in-flight
	// batches, when its context has no deadline.
	DefaultStopGrace = 5 * time.Second

	maxRunIDBytes     = 256
	captureBatchSlack = 64
)

// Dialer connects to a Wattch daemon. The zero value is ready to use.
type Dialer struct {
	// ClientName is sent in the HelloRequest. Empty means
	// DefaultClientName.
	ClientName string
}

// Dial connects to the daemon at socketPath with a zero [Dialer].
//
// An empty socketPath auto-detects the socket (see
// [DefaultSocketCandidates]); a connection failure then lists every probed
// path. ctx bounds the connect and the Hello handshake; without a deadline
// they are bounded by DefaultControlTimeout.
func Dial(ctx context.Context, socketPath string) (*Client, error) {
	var d Dialer
	return d.Dial(ctx, socketPath)
}

// Dial connects to the daemon at socketPath, performs the Hello handshake
// and validates the response: compatible protocol version (same
// major.minor), non-empty node and clock identity, complete source
// descriptors with unique ids and uids, all on the daemon's node.
//
// An empty socketPath auto-detects the socket (see
// [DefaultSocketCandidates]). ctx bounds the connect and the handshake;
// without a deadline they are bounded by DefaultControlTimeout.
func (d *Dialer) Dial(ctx context.Context, socketPath string) (*Client, error) {
	var candidates []string
	if socketPath == "" {
		candidates = DefaultSocketCandidates()
		socketPath = firstExisting(candidates, pathExists)
	}
	clientName := d.ClientName
	if clientName == "" {
		clientName = DefaultClientName
	}

	dialCtx, cancel := withFallbackTimeout(ctx, DefaultControlTimeout)
	defer cancel()
	var netDialer net.Dialer
	conn, err := netDialer.DialContext(dialCtx, "unix", socketPath)
	if err != nil {
		msg := "failed to connect to wattch daemon at " + socketPath
		if candidates != nil {
			msg += " (auto-detected; tried " + strings.Join(candidates, ", ") + ")"
		}
		return nil, &ConnectionError{Msg: msg, Err: err}
	}
	return newClient(dialCtx, conn, socketPath, clientName)
}

// Client is one connection to a Wattch daemon.
//
// A Client runs at most one capture at a time. During a capture a single
// reader goroutine owns the socket: it validates every frame against the
// protocol invariants, dispatches raw and event batches to the
// [CaptureOptions] callbacks, and hands acknowledgements to the waiting
// RecordEvent or StopCapture call. The reader ends with StopCapture or
// Close.
//
// The client fails closed: once the capture stream is invalid or the
// socket fails, the connection is closed and later calls return a
// [*ConnectionError]. A [*DaemonError] answering StartCapture (for example
// an interval the daemon's policy rejects) keeps the session usable.
//
// Methods are safe for concurrent use; control requests are serialized.
type Client struct {
	conn       net.Conn
	socketPath string
	hello      HelloResponse

	controlMu sync.Mutex // serializes control requests

	mu           sync.Mutex // guards the fields below
	closed       bool
	active       *capture
	eventWaiters map[string]chan *RecordEventAck
}

func newClient(ctx context.Context, conn net.Conn, socketPath, clientName string) (*Client, error) {
	c := &Client{
		conn:         conn,
		socketPath:   socketPath,
		eventWaiters: map[string]chan *RecordEventAck{},
	}
	payload, err := encodeHelloRequest(clientName, Version)
	if err != nil {
		_ = c.shutdown()
		return nil, &ProtocolError{Msg: "encode HelloRequest", Err: err}
	}
	msg, err := c.exchange(ctx, DefaultControlTimeout, frameHelloRequest, payload, frameHelloResponse)
	if err != nil {
		_ = c.shutdown()
		return nil, err
	}
	hello, ok := msg.(*HelloResponse)
	if !ok {
		_ = c.shutdown()
		return nil, protocolErrorf("unexpected %T, expected HelloResponse", msg)
	}
	c.hello = *hello
	if err := validateHello(&c.hello); err != nil {
		_ = c.shutdown()
		return nil, err
	}
	return c, nil
}

// SocketPath returns the socket path the client connected to.
func (c *Client) SocketPath() string { return c.socketPath }

// Hello returns the daemon's handshake response.
func (c *Client) Hello() HelloResponse {
	hello := c.hello
	hello.Sources = slices.Clone(c.hello.Sources)
	return hello
}

// NodeID returns the daemon's node id.
func (c *Client) NodeID() string { return c.hello.NodeID }

// ProtocolVersion returns the daemon's protocol version.
func (c *Client) ProtocolVersion() string { return c.hello.ProtocolVersion }

// ClockInstanceID returns the daemon's monotonic clock epoch identity.
func (c *Client) ClockInstanceID() string { return c.hello.ClockInstanceID }

// Sources returns the static sources advertised in the HelloResponse
// followed by the dynamic sources of the active capture, if any.
func (c *Client) Sources() []SourceDescriptor {
	sources := slices.Clone(c.hello.Sources)
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.active != nil {
		sources = append(sources, c.active.dynamicSources...)
	}
	return sources
}

// SourceByID returns the source with the given local id among
// [Client.Sources].
func (c *Client) SourceByID(id uint32) (SourceDescriptor, bool) {
	for _, source := range c.Sources() {
		if source.LocalSourceID == id {
			return source, true
		}
	}
	return SourceDescriptor{}, false
}

// CaptureOptions configures [Client.StartCapture].
type CaptureOptions struct {
	// Interval between periodic daemon reads. It must be a whole number of
	// milliseconds. Zero selects milestone-only mode: the daemon reads its
	// sources only at start, at each event and at stop, and event reads are
	// requested automatically. The default daemon policy rejects non-zero
	// intervals below 10 ms.
	Interval time.Duration
	// SourceIDs selects the static sources to capture; empty means all.
	SourceIDs []uint32
	// EventReads asks the daemon to read its sources at each event and tie
	// that batch to the event. Check StartCaptureAck.EventReads: a daemon
	// may decline, which is not an error.
	EventReads bool
	// CgroupPath optionally asks for per-capture cgroup telemetry (protocol
	// 0.4); empty means none.
	CgroupPath string
	// OnRawBatch receives every validated raw batch, in order, on the
	// reader goroutine. A non-nil error ends the capture and closes the
	// connection.
	OnRawBatch func(RawSampleBatch) error
	// OnEventBatch receives every validated event batch, in order, on the
	// reader goroutine. A non-nil error ends the capture and closes the
	// connection.
	OnEventBatch func(EventBatch) error
}

// StartCapture starts a capture under runID and starts the reader
// goroutine that dispatches its batches.
//
// ctx bounds the StartCapture exchange only, not the capture; without a
// deadline it is bounded by DefaultControlTimeout. Callbacks run on the
// reader goroutine: they must not block for long and must not call
// RecordEvent, StopCapture or Close.
func (c *Client) StartCapture(ctx context.Context, runID string, opts CaptureOptions) (*StartCaptureAck, error) {
	if err := validateRunID(runID); err != nil {
		return nil, err
	}
	intervalMs, err := intervalMillis(opts.Interval)
	if err != nil {
		return nil, err
	}
	requested := slices.Clone(opts.SourceIDs)
	requestedSet := make(map[uint32]struct{}, len(requested))
	for _, id := range requested {
		requestedSet[id] = struct{}{}
	}
	if len(requestedSet) != len(requested) {
		return nil, protocolErrorf("source_ids must not contain duplicates")
	}
	advertised := make(map[uint32]struct{}, len(c.hello.Sources))
	for _, source := range c.hello.Sources {
		advertised[source.LocalSourceID] = struct{}{}
	}
	expected := requestedSet
	if len(requested) == 0 {
		expected = advertised
	}
	var unknown []uint32
	for id := range expected {
		if _, ok := advertised[id]; !ok {
			unknown = append(unknown, id)
		}
	}
	if len(unknown) > 0 {
		slices.Sort(unknown)
		return nil, protocolErrorf("unknown source ids requested: %v", unknown)
	}
	var cgroupPath *string
	if opts.CgroupPath != "" {
		path := opts.CgroupPath
		cgroupPath = &path
	}
	eventReads := opts.EventReads || intervalMs == 0
	payload, err := encodeStartCapture(runID, intervalMs, requested, eventReads, cgroupPath)
	if err != nil {
		return nil, &ProtocolError{Msg: "encode StartCapture", Err: err}
	}

	c.controlMu.Lock()
	defer c.controlMu.Unlock()
	c.mu.Lock()
	closed, active := c.closed, c.active
	c.mu.Unlock()
	if closed {
		return nil, errClientClosed()
	}
	if active != nil {
		return nil, protocolErrorf("a capture is already active on this connection")
	}

	msg, err := c.exchange(ctx, DefaultControlTimeout, frameStartCapture, payload, frameStartCaptureAck)
	if err != nil {
		var daemonErr *DaemonError
		if !errors.As(err, &daemonErr) {
			_ = c.shutdown()
		}
		return nil, err
	}
	ack, ok := msg.(*StartCaptureAck)
	if !ok {
		_ = c.shutdown()
		return nil, protocolErrorf("unexpected %T, expected StartCaptureAck", msg)
	}
	accepted, err := validateStartAck(ack, runID, expected, advertised)
	if err != nil {
		// The daemon may consider the capture started: fail closed.
		_ = c.shutdown()
		return nil, err
	}

	readTimeout := time.Duration(0)
	if intervalMs > 0 {
		readTimeout = DefaultControlTimeout
		if periodic := 3 * opts.Interval; periodic > readTimeout {
			readTimeout = periodic
		}
	}
	run := &capture{
		runID:          runID,
		nodeID:         c.hello.NodeID,
		readTimeout:    readTimeout,
		accepted:       accepted,
		dynamicSources: slices.Clone(ack.DynamicSources),
		onRawBatch:     opts.OnRawBatch,
		onEventBatch:   opts.OnEventBatch,
		positions:      map[uint32]samplePosition{},
		eventsByID:     map[string]Event{},
		done:           make(chan struct{}),
	}
	c.mu.Lock()
	c.active = run
	c.mu.Unlock()
	go c.readLoop(run)
	return ack, nil
}

// RecordEvent asks the daemon to stamp one event in its monotonic clock
// during the active capture runID, and waits for the acknowledgement.
//
// The daemon emits the authoritative EventBatch (dispatched to
// OnEventBatch) before the acknowledgement; with event reads granted, the
// raw batch read for the event is dispatched to OnRawBatch before that.
// ctx bounds the wait; without a deadline it is bounded by
// DefaultControlTimeout.
func (c *Client) RecordEvent(ctx context.Context, runID, eventID, kind string, labels map[string]string) (*RecordEventAck, error) {
	if err := validateRecordEvent(runID, eventID, kind, labels); err != nil {
		return nil, err
	}
	normalized := make(map[string]string, len(labels))
	for key, value := range labels {
		normalized[key] = value
	}
	payload, err := encodeRecordEvent(runID, eventID, kind, normalized)
	if err != nil {
		return nil, &ProtocolError{Msg: "encode RecordEvent", Err: err}
	}

	c.controlMu.Lock()
	defer c.controlMu.Unlock()
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		return nil, errClientClosed()
	}
	run := c.active
	if run == nil || run.runID != runID {
		c.mu.Unlock()
		return nil, protocolErrorf("cannot record event for run %q; active run is %q", runID, activeRunID(run))
	}
	ackCh := make(chan *RecordEventAck, 1)
	c.eventWaiters[eventID] = ackCh
	c.mu.Unlock()
	defer func() {
		c.mu.Lock()
		delete(c.eventWaiters, eventID)
		c.mu.Unlock()
	}()

	ctx, cancel := withFallbackTimeout(ctx, DefaultControlTimeout)
	defer cancel()
	if err := c.writeDuringCapture(ctx, run, frameRecordEvent, payload); err != nil {
		return nil, err
	}
	what := fmt.Sprintf("event %q", eventID)
	var ack *RecordEventAck
	select {
	case ack = <-ackCh:
	case <-run.done:
		select {
		case ack = <-ackCh:
		default:
			return nil, run.failure(what)
		}
	case <-ctx.Done():
		select {
		case ack = <-ackCh: // arrived together with the deadline
		default:
			return nil, waitInterrupted(what, ctx.Err())
		}
	}
	if err := validateRequestedEvent(ack.Event, runID, eventID, kind, normalized); err != nil {
		return nil, err
	}
	return ack, nil
}

// StopCapture stops the capture runID and waits for the daemon's
// StopCaptureAck. In-flight batches are drained to the callbacks before
// the ack; the ack's counts must match the batches the client observed.
// The reader goroutine has ended when StopCapture returns (unless a
// callback blocks past DefaultControlTimeout; the reader then ends when it
// returns).
//
// ctx bounds the stop; without a deadline it is bounded by
// DefaultStopGrace. If the daemon does not acknowledge in time, the
// connection is closed.
func (c *Client) StopCapture(ctx context.Context, runID string) (*StopCaptureAck, error) {
	payload, err := encodeStopCapture(runID)
	if err != nil {
		return nil, &ProtocolError{Msg: "encode StopCapture", Err: err}
	}

	c.controlMu.Lock()
	defer c.controlMu.Unlock()
	c.mu.Lock()
	run := c.active
	c.mu.Unlock()
	if run == nil || run.runID != runID {
		return nil, protocolErrorf("cannot stop run %q; active run is %q", runID, activeRunID(run))
	}
	select {
	case <-run.done:
		// The reader already ended: it failed, or the daemon sent its
		// StopCaptureAck unprompted.
		c.clearCapture(run)
		if run.err != nil {
			return nil, run.err
		}
		return run.stopAck, nil
	default:
	}

	ctx, cancel := withFallbackTimeout(ctx, DefaultStopGrace)
	defer cancel()
	if err := c.writeDuringCapture(ctx, run, frameStopCapture, payload); err != nil {
		waitReader(run)
		c.clearCapture(run)
		return nil, err
	}
	select {
	case <-run.done:
	case <-ctx.Done():
		select {
		case <-run.done: // ended together with the deadline
		default:
			_ = c.shutdown()
			waitReader(run)
			c.clearCapture(run)
			return nil, waitInterrupted("StopCapture", ctx.Err())
		}
	}
	c.clearCapture(run)
	if run.err != nil {
		return nil, run.err
	}
	return run.stopAck, nil
}

// Capture runs one periodic capture for roughly duration and returns every
// raw batch, in order. interval must be positive (and at least 10 ms for
// the default daemon policy). Empty sourceIDs captures every source.
//
// The capture stops early if the daemon sends far more batches than
// duration/interval predicts, and fails if it keeps going past a hard
// limit. ctx bounds the whole call; if it ends early the capture is still
// stopped cleanly before Capture returns the context's error.
func (c *Client) Capture(ctx context.Context, duration, interval time.Duration, sourceIDs ...uint32) ([]RawSampleBatch, error) {
	if duration < 0 {
		return nil, wattchErrorf("duration must be non-negative, got %s", duration)
	}
	if interval <= 0 {
		return nil, wattchErrorf("interval must be positive, got %s", interval)
	}
	runID := fmt.Sprintf("gowattch-%d", time.Now().UnixNano())
	expectedBatches := int(math.Max(1, math.Ceil(float64(duration)/float64(interval))))
	softLimit := expectedBatches + captureBatchSlack
	hardLimit := softLimit + captureBatchSlack

	// batches is written by the reader goroutine and read here only after
	// StopCapture has waited for that goroutine to end.
	var batches []RawSampleBatch
	limitReached := make(chan struct{})
	onRawBatch := func(batch RawSampleBatch) error {
		if len(batches) >= hardLimit {
			return protocolErrorf("daemon exceeded capture batch limit %d", hardLimit)
		}
		batches = append(batches, batch)
		if len(batches) == softLimit {
			close(limitReached)
		}
		return nil
	}
	if _, err := c.StartCapture(ctx, runID, CaptureOptions{
		Interval:   interval,
		SourceIDs:  sourceIDs,
		OnRawBatch: onRawBatch,
	}); err != nil {
		return nil, err
	}
	run := c.activeCapture()
	if run == nil {
		return nil, errClientClosed()
	}

	timer := time.NewTimer(duration)
	defer timer.Stop()
	var interrupted error
	select {
	case <-timer.C:
	case <-limitReached:
	case <-run.done: // the reader failed; StopCapture reports why
	case <-ctx.Done():
		interrupted = ctx.Err()
	}
	stopCtx := ctx
	if interrupted != nil {
		stopCtx = context.WithoutCancel(ctx)
	}
	if _, err := c.StopCapture(stopCtx, runID); err != nil {
		return nil, err
	}
	if interrupted != nil {
		return nil, wattchErrorf("capture interrupted: %w", interrupted)
	}
	return batches, nil
}

// Close closes the connection. An active capture ends; Close waits up to
// DefaultControlTimeout for its reader goroutine to exit. Calling Close
// more than once is safe; only the first call can return an error.
func (c *Client) Close() error {
	err := c.shutdown()
	if run := c.activeCapture(); run != nil {
		waitReader(run)
		c.clearCapture(run)
	}
	return err
}

// -- internals ------------------------------------------------------------------

func errClientClosed() error {
	return &ConnectionError{Msg: "connection is closed"}
}

func activeRunID(run *capture) string {
	if run == nil {
		return ""
	}
	return run.runID
}

func (c *Client) activeCapture() *capture {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.active
}

func (c *Client) clearCapture(run *capture) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.active == run {
		c.active = nil
	}
}

// shutdown closes the connection once. Blocked reads and writes return.
func (c *Client) shutdown() error {
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		return nil
	}
	c.closed = true
	c.mu.Unlock()
	if err := c.conn.Close(); err != nil {
		return &ConnectionError{Msg: "close failed", Err: err}
	}
	return nil
}

// waitReader waits for the capture reader to exit, at most
// DefaultControlTimeout (a callback that never returns cannot be waited
// for; the reader then exits when it does). It reports whether the reader
// exited.
func waitReader(run *capture) bool {
	timer := time.NewTimer(DefaultControlTimeout)
	defer timer.Stop()
	select {
	case <-run.done:
		return true
	case <-timer.C:
		return false
	}
}

// exchange writes one request and reads its expected answer, outside a
// capture. A DaemonError answer is returned as such.
func (c *Client) exchange(ctx context.Context, fallback time.Duration, request frameKind, payload []byte, expected frameKind) (any, error) {
	ctx, cancel := withFallbackTimeout(ctx, fallback)
	defer cancel()
	deadline, _ := ctx.Deadline()
	if err := c.conn.SetDeadline(deadline); err != nil {
		return nil, &ConnectionError{Msg: "set socket deadline", Err: err}
	}
	undo := interruptIO(ctx, c.conn.SetDeadline)
	msg, err := c.exchangeFrames(request, payload, expected)
	undo()
	_ = c.conn.SetDeadline(time.Time{})
	if err != nil {
		return nil, withContextCause(ctx, err)
	}
	return msg, nil
}

func (c *Client) exchangeFrames(request frameKind, payload []byte, expected frameKind) (any, error) {
	if err := writeFrame(c.conn, request, payload); err != nil {
		return nil, err
	}
	kind, body, err := readFrame(c.conn)
	if err != nil {
		return nil, err
	}
	msg, err := decodePayload(kind, body)
	if err != nil {
		return nil, err
	}
	if daemonErr, ok := msg.(*errorMessage); ok {
		return nil, &DaemonError{Code: daemonErr.Code, Message: daemonErr.Message}
	}
	if kind != expected {
		return nil, protocolErrorf("unexpected %s, expected %s", kind, expected)
	}
	return msg, nil
}

// writeDuringCapture writes one control frame while the reader goroutine
// owns reads. A failed write may leave a partial frame, so it closes the
// connection.
func (c *Client) writeDuringCapture(ctx context.Context, run *capture, kind frameKind, payload []byte) error {
	deadline, _ := ctx.Deadline()
	if err := c.conn.SetWriteDeadline(deadline); err != nil {
		return c.captureWriteFailed(run, &ConnectionError{Msg: "set socket write deadline", Err: err})
	}
	undo := interruptIO(ctx, c.conn.SetWriteDeadline)
	err := writeFrame(c.conn, kind, payload)
	undo()
	_ = c.conn.SetWriteDeadline(time.Time{})
	if err != nil {
		return c.captureWriteFailed(run, withContextCause(ctx, err))
	}
	return nil
}

func (c *Client) captureWriteFailed(run *capture, err error) error {
	c.mu.Lock()
	closedFirst := c.closed
	c.mu.Unlock()
	// The reader closes the connection before it ends, so a connection that
	// was already closed usually means the reader failed first: its error
	// explains the failed write.
	if closedFirst && waitReader(run) && run.err != nil {
		return run.err
	}
	_ = c.shutdown()
	return err
}

// readLoop is the capture's only socket reader. It ends after the
// StopCaptureAck or on the first failure, which closes the connection.
func (c *Client) readLoop(run *capture) {
	err := c.readCapture(run)
	if err != nil {
		run.err = err
		_ = c.shutdown()
	}
	close(run.done)
}

func (c *Client) readCapture(run *capture) error {
	for {
		var deadline time.Time
		if run.readTimeout > 0 {
			deadline = time.Now().Add(run.readTimeout)
		}
		if err := c.conn.SetReadDeadline(deadline); err != nil {
			return &ConnectionError{Msg: "set socket read deadline", Err: err}
		}
		kind, payload, err := readFrame(c.conn)
		if err != nil {
			return err
		}
		msg, err := decodePayload(kind, payload)
		if err != nil {
			return err
		}
		switch m := msg.(type) {
		case *errorMessage:
			return &DaemonError{Code: m.Code, Message: m.Message}
		case *RawSampleBatch:
			if err := run.validateBatch(m); err != nil {
				return err
			}
			if run.onRawBatch != nil {
				if err := run.onRawBatch(*m); err != nil {
					return wattchErrorf("raw batch callback failed: %w", err)
				}
			}
		case *EventBatch:
			if err := run.validateEventBatch(m); err != nil {
				return err
			}
			if run.onEventBatch != nil {
				if err := run.onEventBatch(*m); err != nil {
					return wattchErrorf("event batch callback failed: %w", err)
				}
			}
		case *RecordEventAck:
			if err := run.validateEventAck(m); err != nil {
				return err
			}
			c.deliverEventAck(m)
		case *StopCaptureAck:
			if err := run.validateStopAck(m); err != nil {
				return err
			}
			run.stopAck = m
			_ = c.conn.SetReadDeadline(time.Time{})
			return nil
		default:
			return protocolErrorf("unexpected %s during capture", kind)
		}
	}
}

func (c *Client) deliverEventAck(ack *RecordEventAck) {
	c.mu.Lock()
	waiter, ok := c.eventWaiters[ack.Event.EventID]
	if ok {
		delete(c.eventWaiters, ack.Event.EventID)
	}
	c.mu.Unlock()
	if ok {
		waiter <- ack // buffered; one send per registration
	}
}

// withFallbackTimeout returns a cancellable child of ctx that has a
// deadline: ctx's own, or now+fallback.
func withFallbackTimeout(ctx context.Context, fallback time.Duration) (context.Context, context.CancelFunc) {
	if _, ok := ctx.Deadline(); ok {
		return context.WithCancel(ctx)
	}
	return context.WithTimeout(ctx, fallback)
}

// interruptIO makes ctx's cancellation interrupt blocked I/O by moving the
// deadline into the past. After undo returns, no interruption is pending.
func interruptIO(ctx context.Context, setDeadline func(time.Time) error) (undo func()) {
	fired := make(chan struct{})
	stop := context.AfterFunc(ctx, func() {
		defer close(fired)
		_ = setDeadline(time.Unix(1, 0))
	})
	return func() {
		if !stop() {
			<-fired
		}
	}
}

// withContextCause replaces the cause of a connection error with ctx's
// error when ctx ended, so errors.Is(err, context.DeadlineExceeded) and
// errors.Is(err, context.Canceled) work.
func withContextCause(ctx context.Context, err error) error {
	var connErr *ConnectionError
	if ctxErr := ctx.Err(); ctxErr != nil && errors.As(err, &connErr) {
		return &ConnectionError{Msg: connErr.Msg, Err: ctxErr}
	}
	return err
}

// waitInterrupted reports an acknowledgement wait that ctx ended. A missed
// deadline is a protocol failure of the daemon, as in pywattch.
func waitInterrupted(what string, ctxErr error) error {
	if errors.Is(ctxErr, context.DeadlineExceeded) {
		return &ProtocolError{Msg: "daemon did not acknowledge " + what + " before the deadline", Err: ctxErr}
	}
	return wattchErrorf("waiting for the daemon to acknowledge %s: %w", what, ctxErr)
}

// intervalMillis converts a capture interval to the protocol's interval_ms
// without rounding.
func intervalMillis(interval time.Duration) (uint64, error) {
	if interval < 0 {
		return 0, protocolErrorf("interval must not be negative, got %s", interval)
	}
	if interval%time.Millisecond != 0 {
		return 0, protocolErrorf("interval must be a whole number of milliseconds, got %s", interval)
	}
	return uint64(interval / time.Millisecond), nil
}

func sortedKeys(m map[string]string) []string {
	keys := make([]string, 0, len(m))
	for key := range m {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	return keys
}
