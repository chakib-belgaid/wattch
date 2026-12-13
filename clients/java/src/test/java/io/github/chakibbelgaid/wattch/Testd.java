package io.github.chakibbelgaid.wattch;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Assumptions;

/** Spawns the real Rust {@code wattch-testd} on a unique socket; skips when it is not built. */
final class Testd implements AutoCloseable {
    /** The repository root, two levels above this Maven project. */
    static final Path REPO_ROOT = Path.of(System.getProperty("user.dir")).toAbsolutePath().resolve("../..").normalize();
    static final Path BINARY = REPO_ROOT.resolve("target/debug/wattch-testd");
    static final Path SCENARIO = REPO_ROOT.resolve("examples/scenarios/laptop_cpu_gpu_nested.json");

    final Path socketPath;
    private final Process process;

    private Testd(Path socketPath, Process process) {
        this.socketPath = socketPath;
        this.process = process;
    }

    static Testd start() throws IOException, InterruptedException {
        Assumptions.assumeTrue(Files.isExecutable(BINARY),
                "build wattch-testd first: cargo build -p wattch-testd (looked for " + BINARY + ")");
        Path socket = Path.of("/tmp", "wattch-testd-junit-" + ProcessHandle.current().pid() + "-"
                + UUID.randomUUID().toString().substring(0, 8) + ".sock");
        Process process = new ProcessBuilder(BINARY.toString(), "--scenario", SCENARIO.toString(),
                "--socket", socket.toString())
                .redirectOutput(ProcessBuilder.Redirect.DISCARD)
                .redirectError(ProcessBuilder.Redirect.DISCARD)
                .start();
        Testd testd = new Testd(socket, process);
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        while (!Files.exists(socket)) {
            if (System.nanoTime() > deadline || !process.isAlive()) {
                testd.close();
                throw new IllegalStateException("wattch-testd did not bind " + socket);
            }
            Thread.sleep(20);
        }
        return testd;
    }

    @Override
    public void close() throws IOException {
        process.destroy(); // SIGTERM
        try {
            if (!process.waitFor(5, TimeUnit.SECONDS)) {
                process.destroyForcibly();
                process.waitFor(5, TimeUnit.SECONDS);
            }
        } catch (InterruptedException e) {
            process.destroyForcibly();
            Thread.currentThread().interrupt();
        }
        Files.deleteIfExists(socketPath);
    }
}
