package io.github.chakibbelgaid.wattch;

/** A runnable that may throw the checked exception {@code E}; see {@link CheckedSupplier}. */
@FunctionalInterface
public interface CheckedRunnable<E extends Exception> {
    void run() throws E;
}
