package io.github.chakibbelgaid.wattch;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class HandlersTest {

    static EnergyTrace trace() {
        Map<String, Double> energy = new LinkedHashMap<>();
        energy.put("cpu/package/0/energy", 1.25);
        return new EnergyTrace(List.of(
                new EnergySample("phase1", 0.5, energy, Map.of("gpu/0/power", 0.75)),
                new EnergySample("phase2", 0.25, Map.of("cpu/package/0/energy", 0.5), Map.of())));
    }

    @Test
    void printHandlerWritesPythonFormat() {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        new PrintHandler(new PrintStream(bytes, true, StandardCharsets.UTF_8)).process(trace());
        String nl = System.lineSeparator();
        assertEquals("phase1: 500.0 ms, 1.250000 J" + nl
                        + "  cpu/package/0/energy: 1.250000 J" + nl
                        + "  gpu/0/power: 0.750000 J (estimated)" + nl
                        + "phase2: 250.0 ms, 0.500000 J" + nl
                        + "  cpu/package/0/energy: 0.500000 J" + nl,
                bytes.toString(StandardCharsets.UTF_8));
    }

    @Test
    void printHandlerSortsDomains() {
        Map<String, Double> energy = new LinkedHashMap<>();
        energy.put("z/energy", 1.0);
        energy.put("a/energy", 2.0);
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        new PrintHandler(new PrintStream(bytes, true, StandardCharsets.UTF_8))
                .process(new EnergyTrace(List.of(new EnergySample("t", 0.001, energy, Map.of()))));
        String[] lines = bytes.toString(StandardCharsets.UTF_8).split("\\R");
        assertEquals("t: 1.0 ms, 3.000000 J", lines[0]);
        assertEquals("  a/energy: 2.000000 J", lines[1]);
        assertEquals("  z/energy: 1.000000 J", lines[2]);
    }

    @Test
    void csvHandlerAppendsLongFormatRowsWithOneHeader(@TempDir Path dir) throws IOException {
        Path path = dir.resolve("energy.csv");
        CsvHandler handler = new CsvHandler(path);
        handler.process(trace());
        handler.process(trace()); // appending keeps a single header

        String text = Files.readString(path, StandardCharsets.UTF_8);
        String[] rows = text.split("\r\n", -1);
        assertEquals("tag,duration_s,domain,joules,kind", rows[0]);
        assertEquals("phase1,0.500000,cpu/package/0/energy,1.25,measured", rows[1]);
        assertEquals("phase1,0.500000,gpu/0/power,0.75,estimated", rows[2]);
        assertEquals("phase2,0.250000,cpu/package/0/energy,0.5,measured", rows[3]);
        assertEquals(1 + 6 + 1, rows.length); // header, 6 rows, trailing empty after the last CRLF
        assertEquals("", rows[7]);
    }

    @Test
    void csvHandlerQuotesLikePythonCsv(@TempDir Path dir) throws IOException {
        Path path = dir.resolve("quoted.csv");
        Files.writeString(path, "existing\r\n");
        new CsvHandler(path.toString()).process(new EnergyTrace(List.of(
                new EnergySample("a,\"b\"", 1.0, Map.of("d", 1e-05), Map.of()))));
        assertEquals("existing\r\n\"a,\"\"b\"\"\",1.000000,d,1e-05,measured\r\n",
                Files.readString(path, StandardCharsets.UTF_8));
    }

    @Test
    void anyLambdaIsAHandler() {
        List<EnergyTrace> seen = new ArrayList<>();
        EnergyHandler handler = seen::add;
        handler.process(trace());
        assertEquals(1, seen.size());
    }

    @Test
    void totalJoulesRules() {
        Map<String, Double> energy = new LinkedHashMap<>();
        energy.put("cpu/package/0/energy", 2.0);
        energy.put("cpu/package/0/dram/energy", 0.5);
        Map<String, Double> estimated = Map.of("gpu/0/power", 7.0);
        // Topology known: only top-level domains count (DRAM is nested in package).
        assertEquals(2.0, new EnergySample("t", 1, energy, estimated,
                Optional.of(List.of("cpu/package/0/energy", "missing/domain"))).totalJoules());
        // Topology unknown: every measured domain counts.
        assertEquals(2.5, new EnergySample("t", 1, energy, estimated).totalJoules());
        // Nothing measured: the instant-power estimates count.
        assertEquals(7.0, new EnergySample("t", 1, Map.of(), estimated, Optional.of(List.of())).totalJoules());
        assertEquals(1.75, trace().totalJoules());
    }

    @Test
    void traceJsonHasPythonToDictKeys() {
        Map<?, ?> json = (Map<?, ?>) Json.parse(trace().toJson());
        assertEquals(List.of("samples", "total_joules"), new ArrayList<>(json.keySet()));
        assertEquals(1.75, json.get("total_joules"));
        Map<?, ?> first = (Map<?, ?>) ((List<?>) json.get("samples")).get(0);
        assertEquals(List.of("tag", "duration_s", "energy_joules", "estimated_energy_joules", "total_joules"),
                new ArrayList<>(first.keySet()));
        assertEquals("phase1", first.get("tag"));
        assertEquals(0.5, first.get("duration_s"));
        assertEquals(Map.of("cpu/package/0/energy", 1.25), first.get("energy_joules"));
        assertEquals(Map.of("gpu/0/power", 0.75), first.get("estimated_energy_joules"));
        assertEquals(1.25, first.get("total_joules"));
        assertTrue(trace().toJson().startsWith("{\"samples\":[{\"tag\":\"phase1\",\"duration_s\":0.5,"));
    }
}
