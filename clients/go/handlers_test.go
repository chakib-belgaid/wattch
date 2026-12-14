package wattch

import (
	"bytes"
	"encoding/csv"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

func handlerTestTrace() *EnergyTrace {
	return &EnergyTrace{Samples: []EnergySample{
		{
			Tag:             "phase1",
			Duration:        500 * time.Millisecond,
			Energy:          map[string]float64{"cpu/package/0/energy": 1.25},
			EstimatedEnergy: map[string]float64{"gpu/0/power": 0.75},
		},
		{
			Tag:      "phase2",
			Duration: 250 * time.Millisecond,
			Energy:   map[string]float64{"cpu/package/0/energy": 0.5},
		},
	}}
}

func TestPrintHandlerWritesTagsAndDomains(t *testing.T) {
	var out bytes.Buffer
	if err := (PrintHandler{Writer: &out}).Process(handlerTestTrace()); err != nil {
		t.Fatal(err)
	}
	want := "phase1: 500.0 ms, 1.250000 J\n" +
		"  cpu/package/0/energy: 1.250000 J\n" +
		"  gpu/0/power: 0.750000 J (estimated)\n" +
		"phase2: 250.0 ms, 0.500000 J\n" +
		"  cpu/package/0/energy: 0.500000 J\n"
	if out.String() != want {
		t.Fatalf("got:\n%s\nwant:\n%s", out.String(), want)
	}
}

func TestPrintHandlerSortsDomains(t *testing.T) {
	var out bytes.Buffer
	trace := &EnergyTrace{Samples: []EnergySample{{Tag: "t", Energy: map[string]float64{"b": 1, "a": 2, "c": 3}}}}
	if err := (PrintHandler{Writer: &out}).Process(trace); err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	if len(lines) != 4 || !strings.HasPrefix(lines[1], "  a:") || !strings.HasPrefix(lines[3], "  c:") {
		t.Fatalf("lines: %q", lines)
	}
}

type failingWriter struct{}

func (failingWriter) Write([]byte) (int, error) { return 0, errors.New("disk full") }

func TestPrintHandlerReportsWriteErrors(t *testing.T) {
	err := (PrintHandler{Writer: failingWriter{}}).Process(handlerTestTrace())
	expectWattchError(t, err, "disk full")
}

func TestCSVHandlerAppendsLongFormatRows(t *testing.T) {
	path := filepath.Join(t.TempDir(), "energy.csv")
	handler := CSVHandler{Path: path}
	if err := handler.Process(handlerTestTrace()); err != nil {
		t.Fatal(err)
	}
	if err := handler.Process(handlerTestTrace()); err != nil { // appending keeps a single header
		t.Fatal(err)
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(string(raw), "tag,duration_s,domain,joules,kind\r\n") {
		t.Fatalf("header/line ending: %q", raw)
	}
	rows, err := csv.NewReader(bytes.NewReader(raw)).ReadAll()
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(rows[0], []string{"tag", "duration_s", "domain", "joules", "kind"}) {
		t.Fatalf("header: %v", rows[0])
	}
	body := rows[1:]
	if len(body) != 6 {
		t.Fatalf("rows: %v", body)
	}
	want := [][]string{
		{"phase1", "0.500000", "cpu/package/0/energy", "1.25", "measured"},
		{"phase1", "0.500000", "gpu/0/power", "0.75", "estimated"},
		{"phase2", "0.250000", "cpu/package/0/energy", "0.5", "measured"},
	}
	if !reflect.DeepEqual(body[:3], want) || !reflect.DeepEqual(body[3:], want) {
		t.Fatalf("body: %v", body)
	}
}

func TestCSVHandlerReportsOpenErrors(t *testing.T) {
	err := CSVHandler{Path: filepath.Join(t.TempDir(), "missing", "energy.csv")}.Process(handlerTestTrace())
	expectWattchError(t, err, "open energy CSV")
}

func TestPythonFloatRepr(t *testing.T) {
	cases := map[float64]string{
		1.25:        "1.25",
		0.75:        "0.75",
		1:           "1.0",
		0:           "0.0",
		0.0001:      "0.0001",
		0.00001:     "1e-05",
		123456789:   "123456789.0",
		1e15:        "1000000000000000.0",
		1e16:        "1e+16",
		1.5e16:      "1.5e+16",
		0.1:         "0.1",
		1.0 / 3.0:   "0.3333333333333333",
		-2.5:        "-2.5",
		2.999300e-6: "2.9993e-06",
	}
	for value, want := range cases {
		if got := pythonFloatRepr(value); got != want {
			t.Errorf("pythonFloatRepr(%v) = %q, want %q", value, got, want)
		}
	}
}

func TestHandlerFuncAdapter(t *testing.T) {
	var got *EnergyTrace
	var handler Handler = HandlerFunc(func(trace *EnergyTrace) error {
		got = trace
		return nil
	})
	trace := handlerTestTrace()
	if err := handler.Process(trace); err != nil || got != trace {
		t.Fatalf("handler func: %v %v", got, err)
	}
}

func TestHandlersRejectNilTrace(t *testing.T) {
	expectWattchError(t, PrintHandler{Writer: &bytes.Buffer{}}.Process(nil), "nil trace")
	expectWattchError(t, CSVHandler{Path: filepath.Join(t.TempDir(), "e.csv")}.Process(nil), "nil trace")
}
