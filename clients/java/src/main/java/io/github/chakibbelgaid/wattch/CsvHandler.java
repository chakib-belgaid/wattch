package io.github.chakibbelgaid.wattch;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.TreeMap;

/**
 * Appends long-format rows {@code tag,duration_s,domain,joules,kind} to a CSV
 * file, as pywattch's {@code CSVHandler}: the header is written only when the
 * file is new, {@code kind} is {@code measured} or {@code estimated}, and rows
 * use Python's csv dialect (minimal quoting, CRLF line endings, UTF-8).
 */
public final class CsvHandler implements EnergyHandler {
    public static final List<String> HEADER = List.of("tag", "duration_s", "domain", "joules", "kind");

    private final Path path;

    public CsvHandler(Path path) {
        this.path = Objects.requireNonNull(path, "path");
    }

    public CsvHandler(String path) {
        this(Path.of(path));
    }

    public Path path() {
        return path;
    }

    /** @throws UncheckedIOException if the file cannot be written */
    @Override
    public void process(EnergyTrace trace) {
        boolean newFile = !Files.exists(path);
        try (Writer out = Files.newBufferedWriter(path, StandardCharsets.UTF_8,
                StandardOpenOption.CREATE, StandardOpenOption.WRITE, StandardOpenOption.APPEND)) {
            if (newFile) {
                writeRow(out, HEADER);
            }
            for (EnergySample sample : trace) {
                String duration = PyFormat.fixed(sample.durationSeconds(), 6);
                for (Map.Entry<String, Double> domain : new TreeMap<>(sample.energy()).entrySet()) {
                    writeRow(out, List.of(sample.tag(), duration, domain.getKey(),
                            PyFormat.repr(domain.getValue()), "measured"));
                }
                for (Map.Entry<String, Double> domain : new TreeMap<>(sample.estimatedEnergy()).entrySet()) {
                    writeRow(out, List.of(sample.tag(), duration, domain.getKey(),
                            PyFormat.repr(domain.getValue()), "estimated"));
                }
            }
        } catch (IOException e) {
            throw new UncheckedIOException("failed to write energy CSV " + path, e);
        }
    }

    private static void writeRow(Writer out, List<String> fields) throws IOException {
        for (int i = 0; i < fields.size(); i++) {
            if (i > 0) {
                out.write(',');
            }
            out.write(quote(fields.get(i)));
        }
        out.write("\r\n");
    }

    /** Python csv QUOTE_MINIMAL: quote fields holding a delimiter, quote, CR or LF. */
    private static String quote(String field) {
        if (field.indexOf(',') < 0 && field.indexOf('"') < 0
                && field.indexOf('\r') < 0 && field.indexOf('\n') < 0) {
            return field;
        }
        return '"' + field.replace("\"", "\"\"") + '"';
    }
}
