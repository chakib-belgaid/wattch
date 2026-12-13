package io.github.chakibbelgaid.wattch;

/**
 * The result of measured work and the energy trace of the call.
 *
 * @param value what the work returned (may be {@code null})
 */
public record Measured<T>(T value, EnergyTrace trace) {}
