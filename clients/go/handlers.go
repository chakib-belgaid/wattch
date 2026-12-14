package wattch

import (
	"encoding/csv"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"math"
	"os"
	"sort"
	"strconv"
	"strings"
)

// Handler receives the trace of a measured run, like pyJoules handlers.
type Handler interface {
	// Process consumes one trace.
	Process(trace *EnergyTrace) error
}

// HandlerFunc adapts an ordinary function to [Handler].
type HandlerFunc func(trace *EnergyTrace) error

// Process calls f(trace).
func (f HandlerFunc) Process(trace *EnergyTrace) error { return f(trace) }

// PrintHandler writes one line per phase and one indented line per domain,
// in pywattch's format:
//
//	compute: 512.3 ms, 4.200000 J
//	  cpu/package/0/energy: 4.200000 J
//	  gpu/0/power: 1.100000 J (estimated)
type PrintHandler struct {
	// Writer receives the lines; nil means os.Stdout.
	Writer io.Writer
}

// Process writes the trace.
func (h PrintHandler) Process(trace *EnergyTrace) error {
	if trace == nil {
		return wattchErrorf("print trace: nil trace")
	}
	w := h.Writer
	if w == nil {
		w = os.Stdout
	}
	var b strings.Builder
	for _, sample := range trace.Samples {
		fmt.Fprintf(&b, "%s: %.1f ms, %.6f J\n", sample.Tag, float64(sample.Duration)/1e6, sample.TotalJoules())
		for _, domain := range sortedDomains(sample.Energy) {
			fmt.Fprintf(&b, "  %s: %.6f J\n", domain, sample.Energy[domain])
		}
		for _, domain := range sortedDomains(sample.EstimatedEnergy) {
			fmt.Fprintf(&b, "  %s: %.6f J (estimated)\n", domain, sample.EstimatedEnergy[domain])
		}
	}
	if _, err := io.WriteString(w, b.String()); err != nil {
		return wattchErrorf("print trace: %w", err)
	}
	return nil
}

// CSVHandler appends long-format rows to a CSV file, one per phase and
// domain: tag, duration_s, domain, joules, kind (measured or estimated).
// The header is written only when the file is created. Rows match
// pywattch's CSVHandler (excel dialect, CRLF line endings).
type CSVHandler struct {
	// Path is the CSV file to append to.
	Path string
}

// Process appends the trace's rows.
func (h CSVHandler) Process(trace *EnergyTrace) (err error) {
	if trace == nil {
		return wattchErrorf("write energy CSV: nil trace")
	}
	newFile := false
	if _, statErr := os.Stat(h.Path); errors.Is(statErr, fs.ErrNotExist) {
		newFile = true
	}
	file, err := os.OpenFile(h.Path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err != nil {
		return wattchErrorf("open energy CSV: %w", err)
	}
	defer func() {
		if closeErr := file.Close(); closeErr != nil && err == nil {
			err = wattchErrorf("close energy CSV: %w", closeErr)
		}
	}()

	writer := csv.NewWriter(file)
	writer.UseCRLF = true
	if newFile {
		if err := writer.Write([]string{"tag", "duration_s", "domain", "joules", "kind"}); err != nil {
			return wattchErrorf("write energy CSV: %w", err)
		}
	}
	for _, sample := range trace.Samples {
		duration := strconv.FormatFloat(sample.Duration.Seconds(), 'f', 6, 64)
		for _, domain := range sortedDomains(sample.Energy) {
			row := []string{sample.Tag, duration, domain, pythonFloatRepr(sample.Energy[domain]), "measured"}
			if err := writer.Write(row); err != nil {
				return wattchErrorf("write energy CSV: %w", err)
			}
		}
		for _, domain := range sortedDomains(sample.EstimatedEnergy) {
			row := []string{sample.Tag, duration, domain, pythonFloatRepr(sample.EstimatedEnergy[domain]), "estimated"}
			if err := writer.Write(row); err != nil {
				return wattchErrorf("write energy CSV: %w", err)
			}
		}
	}
	writer.Flush()
	if err := writer.Error(); err != nil {
		return wattchErrorf("write energy CSV: %w", err)
	}
	return nil
}

func sortedDomains(energy map[string]float64) []string {
	domains := make([]string, 0, len(energy))
	for domain := range energy {
		domains = append(domains, domain)
	}
	sort.Strings(domains)
	return domains
}

// pythonFloatRepr formats f like Python's repr(float): the shortest
// round-tripping digits, fixed notation with a ".0" for integral values
// when the decimal exponent is in [-4, 16), scientific notation otherwise.
// It keeps the joules column identical to pywattch's CSVHandler.
func pythonFloatRepr(f float64) string {
	switch {
	case math.IsNaN(f):
		return "nan"
	case math.IsInf(f, 1):
		return "inf"
	case math.IsInf(f, -1):
		return "-inf"
	}
	scientific := strconv.FormatFloat(f, 'e', -1, 64)
	exponent, err := strconv.Atoi(scientific[strings.IndexByte(scientific, 'e')+1:])
	if err != nil {
		return scientific
	}
	if exponent < -4 || exponent >= 16 {
		return scientific
	}
	fixed := strconv.FormatFloat(f, 'f', -1, 64)
	if !strings.ContainsRune(fixed, '.') {
		fixed += ".0"
	}
	return fixed
}
