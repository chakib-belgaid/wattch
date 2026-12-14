package io.github.chakibbelgaid.wattch;

/**
 * A supplier that may throw the checked exception {@code E}. Lambdas that throw
 * nothing checked infer {@code E} as {@link RuntimeException}, so callers of
 * {@link Energy#measure} only handle what their own code throws.
 */
@FunctionalInterface
public interface CheckedSupplier<T, E extends Exception> {
    T get() throws E;
}
