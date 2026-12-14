package io.github.chakibbelgaid.wattch;

/**
 * The raw batch the daemon read at an event, and the daemon-monotonic bracket around the read.
 */
public record EventRead(long batchSequenceNo, long readStartNs, long readEndNs) {}
