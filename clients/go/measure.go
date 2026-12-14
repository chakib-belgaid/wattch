package wattch

import (
	"context"
	"errors"
	"reflect"
	"runtime"
	"slices"
	"strings"
	"time"
)

// Option configures a [Meter] and the [Measure], [MeasureValue] and [Wrap]
// helpers.
type Option func(*config)

type config struct {
	socketPath         string
	interval           time.Duration
	sourceIDs          []uint32
	firstSampleTimeout time.Duration
	tag                string
	tagSet             bool
	handler            Handler
	clientName         string
}

func newConfig(opts []Option) config {
	cfg := config{
		interval:           DefaultMeterInterval,
		firstSampleTimeout: DefaultFirstSampleTimeout,
		clientName:         DefaultClientName,
	}
	for _, opt := range opts {
		if opt != nil {
			opt(&cfg)
		}
	}
	return cfg
}

// WithSocketPath sets the daemon socket path. Without it (or with an empty
// path) the socket is auto-detected; see [DefaultSocketCandidates].
func WithSocketPath(path string) Option {
	return func(c *config) { c.socketPath = path }
}

// WithInterval sets the periodic sampling interval (default 10 ms). It must
// be a whole number of milliseconds. Zero selects milestone-only mode:
// the daemon reads its counters only at start, at each Record and at stop.
func WithInterval(interval time.Duration) Option {
	return func(c *config) { c.interval = interval }
}

// WithSourceIDs restricts the capture to these static source ids. Without
// it, or with no ids, every source is captured.
func WithSourceIDs(ids ...uint32) Option {
	ids = slices.Clone(ids)
	return func(c *config) { c.sourceIDs = ids }
}

// WithFirstSampleTimeout bounds how long starting a meter waits for the
// capture's first raw batch (default 5 s). It must be positive.
func WithFirstSampleTimeout(timeout time.Duration) Option {
	return func(c *config) { c.firstSampleTimeout = timeout }
}

// WithTag names the first phase. The default is "start" for Measure and
// MeasureValue, and the wrapped function's name for Wrap. NewMeter ignores
// it: Meter.Start takes the tag.
func WithTag(tag string) Option {
	return func(c *config) {
		c.tag = tag
		c.tagSet = true
	}
}

// WithHandler sets the handler that receives each trace. Measure and
// MeasureValue have no default handler (they return the trace); Wrap
// defaults to a [PrintHandler] on os.Stdout. NewMeter ignores it.
func WithHandler(handler Handler) Option {
	return func(c *config) { c.handler = handler }
}

// WithClientName sets the client name sent in the HelloRequest (default
// "gowattch").
func WithClientName(name string) Option {
	return func(c *config) { c.clientName = name }
}

// Scope is handed to a measured function so it can split its work into
// tagged phases. It is the equivalent of pywattch's EnergyContext.
type Scope struct {
	meter *Meter
}

// Record closes the current phase and opens the next one, named tag.
func (s *Scope) Record(ctx context.Context, tag string) error {
	if s == nil || s.meter == nil {
		return wattchErrorf("scope is not attached to a meter")
	}
	return s.meter.Record(ctx, tag)
}

// Measure runs fn under a fresh [Meter] and returns the energy trace of its
// phases. fn may call s.Record to start a new phase. The first phase is
// tagged "start" unless WithTag is given.
//
// fn's error is returned as is. The meter is always stopped and its
// connection closed, also when fn fails or panics; after a panic the
// handler is not called and the panic continues once the meter is closed.
// When fn fails the trace of the work done is still returned and handed to
// the handler; if the meter or the handler fails too, the result is
// errors.Join(fnErr, meterErr). Cleanup is not cut short by ctx's
// cancellation: it uses the default stop deadline.
func Measure(ctx context.Context, fn func(ctx context.Context, s *Scope) error, opts ...Option) (*EnergyTrace, error) {
	if fn == nil {
		return nil, wattchErrorf("Measure: nil function")
	}
	_, trace, err := MeasureValue(ctx, func(ctx context.Context, s *Scope) (struct{}, error) {
		return struct{}{}, fn(ctx, s)
	}, opts...)
	return trace, err
}

// MeasureValue is [Measure] for a function that returns a value, which is
// returned alongside the trace.
func MeasureValue[T any](ctx context.Context, fn func(ctx context.Context, s *Scope) (T, error), opts ...Option) (T, *EnergyTrace, error) {
	if fn == nil {
		var zero T
		return zero, nil, wattchErrorf("MeasureValue: nil function")
	}
	cfg := newConfig(opts)
	tag := "start"
	if cfg.tagSet {
		tag = cfg.tag
	}
	return measureCall(ctx, cfg, tag, cfg.handler, fn)
}

// Wrap returns a function that measures each call of fn and passes its
// trace to the handler: a [PrintHandler] on os.Stdout unless WithHandler
// is given, as with pywattch's measure_energy decorator. The phase is
// tagged with fn's name unless WithTag is given.
//
// The wrapped function returns fn's value and error; the meter and handler
// errors are joined to it as in [Measure].
func Wrap[T any](fn func(ctx context.Context) (T, error), opts ...Option) func(ctx context.Context) (T, error) {
	cfg := newConfig(opts)
	tag := functionName(fn)
	if cfg.tagSet {
		tag = cfg.tag
	}
	handler := cfg.handler
	if handler == nil {
		handler = PrintHandler{}
	}
	return func(ctx context.Context) (T, error) {
		if fn == nil {
			var zero T
			return zero, wattchErrorf("Wrap: nil function")
		}
		value, _, err := measureCall(ctx, cfg, tag, handler, func(ctx context.Context, _ *Scope) (T, error) {
			return fn(ctx)
		})
		return value, err
	}
}

func measureCall[T any](ctx context.Context, cfg config, tag string, handler Handler, fn func(context.Context, *Scope) (T, error)) (T, *EnergyTrace, error) {
	var zero T
	meter := &Meter{cfg: cfg}
	if err := meter.Start(ctx, tag); err != nil {
		return zero, nil, err
	}
	// Cleanup must not be cut short by a cancelled ctx: the stop exchange
	// keeps ctx's values and falls back to the default deadlines.
	stopCtx := context.WithoutCancel(ctx)

	completed := false
	defer func() {
		if !completed {
			// fn panicked (or called runtime.Goexit): close the meter and
			// let the panic continue.
			_ = meter.Stop(stopCtx)
		}
	}()
	value, fnErr := fn(ctx, &Scope{meter: meter})
	completed = true

	if err := meter.Stop(stopCtx); err != nil {
		return value, nil, joinErrors(fnErr, err)
	}
	trace, err := meter.Trace()
	if err != nil {
		return value, nil, joinErrors(fnErr, err)
	}
	if handler != nil {
		if err := handler.Process(trace); err != nil {
			return value, trace, joinErrors(fnErr, wattchErrorf("trace handler failed: %w", err))
		}
	}
	return value, trace, fnErr
}

// joinErrors returns fnErr unchanged when other is nil, so callers can
// compare it by identity.
func joinErrors(fnErr, other error) error {
	switch {
	case other == nil:
		return fnErr
	case fnErr == nil:
		return other
	default:
		return errors.Join(fnErr, other)
	}
}

// functionName returns fn's short name ("work", "TestX.func1"), or
// "start" when it is unknown.
func functionName(fn any) string {
	value := reflect.ValueOf(fn)
	if value.Kind() != reflect.Func || value.IsNil() {
		return "start"
	}
	info := runtime.FuncForPC(value.Pointer())
	if info == nil {
		return "start"
	}
	name := info.Name()
	if slash := strings.LastIndex(name, "/"); slash >= 0 {
		name = name[slash+1:]
	}
	if dot := strings.Index(name, "."); dot >= 0 {
		name = name[dot+1:]
	}
	name = strings.TrimSuffix(name, "-fm")
	if name == "" {
		return "start"
	}
	return name
}
