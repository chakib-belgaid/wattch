package wattch

import (
	"context"
	"errors"
	"fmt"
	"maps"
	"slices"
	"sync"
	"time"
)

const (
	// DefaultMeterInterval is the Meter's default periodic sampling
	// interval.
	DefaultMeterInterval = 10 * time.Millisecond
	// DefaultFirstSampleTimeout bounds how long Meter.Start waits for the
	// capture's first raw batch.
	DefaultFirstSampleTimeout = 5 * time.Second

	stopMarkerTag = "__stop__"
)

// Meter measures the energy of tagged code phases through a Wattch daemon.
//
// Start opens a connection and a capture, Record closes the current phase
// and opens the next, Stop closes the last phase and the connection, and
// Trace returns one [EnergySample] per phase.
//
// The meter snapshots the most recent daemon sample at each marker, so in
// periodic mode (the default, every 10 ms) phase boundaries are quantized
// to the sampling interval; Stop waits for one sample taken after it was
// called so short phases are not reported as zero. With WithInterval(0)
// the meter runs in milestone-only mode: the daemon reads its counters
// only at Start, at each Record (a MILESTONE event with an event read) and
// at Stop, with no periodic wake-ups in between.
//
// Cumulative energy counters become wrap-corrected joule deltas (Energy);
// legacy point-in-time INSTANT power sources in WATT or MILLIWATT are
// integrated with the trapezoidal rule as samples stream in, in constant
// memory, and reported separately (EstimatedEnergy). INTERVAL_AVERAGE
// sources need offline boundary-aware analysis and are not summed here.
//
// A Meter can be reused after Stop. Its methods are safe for concurrent
// use.
type Meter struct {
	cfg config

	opMu sync.Mutex // serializes Start, Record, Stop and Trace

	client        *Client
	run           *capture
	runID         string
	milestoneOnly bool
	milestoneSeq  int
	sources       map[uint32]SourceDescriptor
	sourceOrder   []uint32
	trace         *EnergyTrace
	stopAck       *StopCaptureAck

	mu                  sync.Mutex // guards the state fed by the capture callback
	firstBatch          chan struct{}
	sampleSignal        chan struct{}
	gotFirstBatch       bool
	latest              map[uint32]float64
	latestWraps         map[uint32]uint64
	discontinuityCounts map[uint32]int
	latestDiscontinuous map[uint32]bool
	latestNs            uint64
	instantLast         map[uint32]PowerPoint
	instantJoules       map[uint32]float64
	markers             []marker
}

type marker struct {
	tag                 string
	wall                time.Time
	cumulative          map[uint32]float64
	instantJoules       map[uint32]float64
	wrapCounts          map[uint32]uint64
	discontinuityCounts map[uint32]int
	wrapDiscontinuous   map[uint32]bool
}

// NewMeter returns a stopped meter. It honours WithSocketPath,
// WithInterval, WithSourceIDs, WithFirstSampleTimeout and WithClientName;
// WithTag and WithHandler only apply to Measure, MeasureValue and Wrap.
func NewMeter(opts ...Option) *Meter {
	return &Meter{cfg: newConfig(opts)}
}

// Start connects to the daemon, starts a capture, waits for its first raw
// batch and opens the first phase, named tag.
func (m *Meter) Start(ctx context.Context, tag string) error {
	m.opMu.Lock()
	defer m.opMu.Unlock()
	if m.client != nil {
		return wattchErrorf("meter already started")
	}
	if m.cfg.firstSampleTimeout <= 0 {
		return wattchErrorf("first sample timeout must be positive, got %s", m.cfg.firstSampleTimeout)
	}
	m.trace = nil
	m.stopAck = nil
	m.milestoneOnly = m.cfg.interval == 0
	m.milestoneSeq = 0
	m.runID = fmt.Sprintf("gowattch-meter-%d", time.Now().UnixNano())

	dialer := Dialer{ClientName: m.cfg.clientName}
	client, err := dialer.Dial(ctx, m.cfg.socketPath)
	if err != nil {
		return err
	}
	m.sources = map[uint32]SourceDescriptor{}
	m.sourceOrder = nil
	instantJoules := map[uint32]float64{}
	for _, source := range client.Sources() {
		m.sources[source.LocalSourceID] = source
		m.sourceOrder = append(m.sourceOrder, source.LocalSourceID)
		if isInstantPower(source) {
			instantJoules[source.LocalSourceID] = 0
		}
	}
	m.mu.Lock()
	m.firstBatch = make(chan struct{})
	m.sampleSignal = make(chan struct{})
	m.gotFirstBatch = false
	m.latest = map[uint32]float64{}
	m.latestWraps = map[uint32]uint64{}
	m.discontinuityCounts = map[uint32]int{}
	m.latestDiscontinuous = map[uint32]bool{}
	m.latestNs = 0
	m.instantLast = map[uint32]PowerPoint{}
	m.instantJoules = instantJoules
	m.markers = nil
	firstBatch := m.firstBatch
	m.mu.Unlock()

	if _, err := client.StartCapture(ctx, m.runID, CaptureOptions{
		Interval:   m.cfg.interval,
		SourceIDs:  m.cfg.sourceIDs,
		EventReads: m.milestoneOnly,
		OnRawBatch: m.ingest,
	}); err != nil {
		_ = client.Close()
		return err
	}
	m.client = client
	m.run = client.activeCapture()
	if m.run == nil {
		m.closeClient()
		return errClientClosed()
	}

	// Keep the capture: closeClient clears m.run, and its failure is read after.
	run := m.run
	timer := time.NewTimer(m.cfg.firstSampleTimeout)
	defer timer.Stop()
	select {
	case <-firstBatch:
	case <-run.done:
		m.closeClient()
		return wattchErrorf("capture reader failed: %w", run.failure("the first raw batch"))
	case <-timer.C:
		stopErr := m.stopLocked(context.WithoutCancel(ctx))
		return errors.Join(wattchErrorf("no samples from daemon within %s", m.cfg.firstSampleTimeout), stopErr)
	case <-ctx.Done():
		m.closeClient()
		return wattchErrorf("waiting for the first raw batch: %w", ctx.Err())
	}
	m.mark(tag)
	return nil
}

// Record closes the current phase and opens the next one, named tag. In
// milestone-only mode it first sends a MILESTONE event (labels
// {"tag": tag}, ids milestone-1, milestone-2, ...) so the daemon reads its
// counters at this instant.
func (m *Meter) Record(ctx context.Context, tag string) error {
	m.opMu.Lock()
	defer m.opMu.Unlock()
	if m.client == nil {
		return wattchErrorf("meter is not running")
	}
	if m.milestoneOnly {
		m.milestoneSeq++
		eventID := fmt.Sprintf("milestone-%d", m.milestoneSeq)
		if _, err := m.client.RecordEvent(ctx, m.runID, eventID, "MILESTONE", map[string]string{"tag": tag}); err != nil {
			return err
		}
	}
	m.mark(tag)
	return nil
}

// Stop closes the last phase, stops the capture and closes the
// connection, which is closed even when Stop fails. Stopping a stopped
// meter does nothing.
func (m *Meter) Stop(ctx context.Context) error {
	m.opMu.Lock()
	defer m.opMu.Unlock()
	return m.stopLocked(ctx)
}

func (m *Meter) stopLocked(ctx context.Context) error {
	if m.client == nil {
		return nil
	}
	if m.milestoneOnly {
		// The daemon reads once more on stop: the closing batch arrives
		// before the ack, so the final marker follows the stop exchange.
		ack, err := m.client.StopCapture(ctx, m.runID)
		m.closeClient()
		if err != nil {
			return err
		}
		m.stopAck = ack
		m.mark(stopMarkerTag)
		return nil
	}
	// Wait for one sample taken after this instant so the final marker
	// covers all work done before Stop. Without this, phases shorter than
	// the sampling interval would report 0 J; with it they may include up
	// to one extra interval of idle energy instead.
	m.waitForFreshSample(ctx)
	m.mark(stopMarkerTag)
	ack, err := m.client.StopCapture(ctx, m.runID)
	m.closeClient()
	if err != nil {
		return err
	}
	m.stopAck = ack
	return nil
}

// Trace returns one sample per phase of the last run. The meter must be
// stopped. The trace is computed once and cached until the next Start.
func (m *Meter) Trace() (*EnergyTrace, error) {
	m.opMu.Lock()
	defer m.opMu.Unlock()
	if m.client != nil {
		return nil, wattchErrorf("stop the meter before reading the trace")
	}
	if m.trace == nil {
		trace, err := m.buildTrace()
		if err != nil {
			return nil, err
		}
		m.trace = trace
	}
	return m.trace, nil
}

// Domains returns the energy domains (cumulative energy source paths) of
// the daemon the meter last started on.
func (m *Meter) Domains() []string {
	m.opMu.Lock()
	defer m.opMu.Unlock()
	sources := make([]SourceDescriptor, 0, len(m.sourceOrder))
	for _, id := range m.sourceOrder {
		sources = append(sources, m.sources[id])
	}
	return DomainsOf(sources)
}

// -- internals ------------------------------------------------------------------

func (m *Meter) closeClient() {
	if m.client != nil {
		_ = m.client.Close()
	}
	m.client = nil
	m.run = nil
}

func (m *Meter) waitForFreshSample(ctx context.Context) {
	m.mu.Lock()
	seen := m.latestNs
	m.mu.Unlock()
	wait := 3 * m.cfg.interval
	if wait < 100*time.Millisecond {
		wait = 100 * time.Millisecond
	}
	timer := time.NewTimer(wait)
	defer timer.Stop()
	for {
		m.mu.Lock()
		fresh, signal := m.latestNs > seen, m.sampleSignal
		m.mu.Unlock()
		if fresh {
			return
		}
		select {
		case <-signal:
		case <-timer.C:
			return
		case <-ctx.Done():
			return
		case <-m.run.done:
			return
		}
	}
}

// ingest runs on the client's reader goroutine for every raw batch.
func (m *Meter) ingest(batch RawSampleBatch) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	for _, sample := range batch.Samples {
		source, ok := m.sources[sample.SourceID]
		if !ok {
			return wattchErrorf("daemon sent sample for unknown source id %d", sample.SourceID)
		}
		value, err := sample.Value.Float64()
		if err != nil {
			return err
		}
		m.latest[sample.SourceID] = value
		if sample.WrapCount != nil {
			m.latestWraps[sample.SourceID] = *sample.WrapCount
		}
		if sample.WrapDiscontinuous {
			m.latestDiscontinuous[sample.SourceID] = true
			m.discontinuityCounts[sample.SourceID]++
		} else {
			delete(m.latestDiscontinuous, sample.SourceID)
		}
		if sample.MonotonicNs > m.latestNs {
			m.latestNs = sample.MonotonicNs
		}
		if _, integrated := m.instantJoules[sample.SourceID]; integrated {
			scale, _ := powerUnitScale(source.Unit)
			point := PowerPoint{MonotonicNs: sample.MonotonicNs, Watts: value * scale}
			if previous, ok := m.instantLast[sample.SourceID]; ok {
				m.instantJoules[sample.SourceID] += trapezoid(previous, point)
			}
			m.instantLast[sample.SourceID] = point
		}
	}
	close(m.sampleSignal)
	m.sampleSignal = make(chan struct{})
	if !m.gotFirstBatch {
		m.gotFirstBatch = true
		close(m.firstBatch)
	}
	return nil
}

func (m *Meter) mark(tag string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.markers = append(m.markers, marker{
		tag:                 tag,
		wall:                time.Now(),
		cumulative:          maps.Clone(m.latest),
		instantJoules:       maps.Clone(m.instantJoules),
		wrapCounts:          maps.Clone(m.latestWraps),
		discontinuityCounts: maps.Clone(m.discontinuityCounts),
		wrapDiscontinuous:   maps.Clone(m.latestDiscontinuous),
	})
}

func (m *Meter) buildTrace() (*EnergyTrace, error) {
	// Pick top-level domains among the captured sources only: a parent the
	// caller did not request must not hide its captured children. An empty
	// source list captures every source.
	var captured []SourceDescriptor
	for _, id := range m.sourceOrder {
		if len(m.cfg.sourceIDs) == 0 || slices.Contains(m.cfg.sourceIDs, id) {
			captured = append(captured, m.sources[id])
		}
	}
	topLevel := selectTopLevelCumulativeDomains(captured)

	m.mu.Lock()
	markers := m.markers
	integrated := make(map[uint32]bool, len(m.instantJoules))
	for id := range m.instantJoules {
		integrated[id] = true
	}
	m.mu.Unlock()
	samples := []EnergySample{}
	for i := 1; i < len(markers); i++ {
		begin, end := markers[i-1], markers[i]
		energy := map[string]float64{}
		for _, id := range m.sourceOrder {
			source := m.sources[id]
			if source.Temporality != "CUMULATIVE" {
				continue
			}
			scale, ok := energyUnitScale(source.Unit)
			if !ok {
				continue
			}
			startValue, hasStart := begin.cumulative[id]
			endValue, hasEnd := end.cumulative[id]
			if !hasStart || !hasEnd {
				continue
			}
			interval := CounterInterval{
				Start:             startValue,
				End:               endValue,
				WrapDiscontinuous: end.wrapDiscontinuous[id] || end.discontinuityCounts[id] > begin.discontinuityCounts[id],
			}
			if source.MaxValue != nil {
				interval.MaxValue = *source.MaxValue
			}
			if wraps, ok := begin.wrapCounts[id]; ok {
				interval.StartWrapCount = &wraps
			}
			if wraps, ok := end.wrapCounts[id]; ok {
				interval.EndWrapCount = &wraps
			}
			delta, err := CumulativeDelta(interval)
			if err != nil {
				return nil, err
			}
			energy[source.SourcePath] = delta * scale
		}

		estimated := map[string]float64{}
		for _, id := range m.sourceOrder {
			if !integrated[id] {
				continue
			}
			beginJoules := begin.instantJoules[id]
			endJoules, ok := end.instantJoules[id]
			if !ok {
				endJoules = beginJoules
			}
			if endJoules > beginJoules {
				estimated[m.sources[id].SourcePath] = endJoules - beginJoules
			}
		}

		samples = append(samples, EnergySample{
			Tag:             begin.tag,
			Duration:        end.wall.Sub(begin.wall),
			Energy:          energy,
			EstimatedEnergy: estimated,
			TopLevelDomains: slices.Clone(topLevel),
		})
	}
	return &EnergyTrace{Samples: samples}, nil
}
