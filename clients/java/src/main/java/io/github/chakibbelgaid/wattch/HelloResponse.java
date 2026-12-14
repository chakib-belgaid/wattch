package io.github.chakibbelgaid.wattch;

import java.util.List;
import java.util.Objects;

/**
 * The daemon's handshake answer: identity, clock epoch, and every static source descriptor.
 *
 * @param clockInstanceId opaque identity of the daemon's monotonic-clock epoch;
 *     empty only when decoding a legacy v0.1 response (rejected by the client)
 */
public record HelloResponse(
        String daemonName,
        String daemonVersion,
        String protocolVersion,
        String nodeId,
        List<SourceDescriptor> sources,
        String clockInstanceId) {

    public HelloResponse {
        Objects.requireNonNull(daemonName, "daemonName");
        Objects.requireNonNull(daemonVersion, "daemonVersion");
        Objects.requireNonNull(protocolVersion, "protocolVersion");
        Objects.requireNonNull(nodeId, "nodeId");
        sources = List.copyOf(sources);
        Objects.requireNonNull(clockInstanceId, "clockInstanceId");
    }
}
