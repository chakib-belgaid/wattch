package io.github.chakibbelgaid.wattch;

/** A daemon Error frame payload; surfaced to callers as {@link WattchDaemonException}. */
record ErrorMessage(long code, String message) {}
