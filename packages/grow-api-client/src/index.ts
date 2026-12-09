export * from "./generated/index.js";
export * from "./generated/zod.gen.js";

export function knownOrFallback<Known extends string, Fallback>(
  value: string,
  knownValues: readonly Known[],
  fallback: Fallback,
): Known | Fallback {
  return knownValues.find((known) => known === value) ?? fallback;
}
