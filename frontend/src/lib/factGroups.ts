// The facts of a profile by field (#230). A field declared `list` in the profile definition has one fact
// per entry, all with the same `field`; the API gives them in the order of the definition and, within a
// field, by entry number. Any other field has at most one fact. The order of the API is kept.
import type { Fact } from "./api";

/** The facts of each field, in the order the API gives them. */
export function groupFacts(facts: readonly Fact[]): Map<string, Fact[]> {
  const groups = new Map<string, Fact[]>();
  for (const fact of facts) {
    const entries = groups.get(fact.field);
    if (entries) entries.push(fact);
    else groups.set(fact.field, [fact]);
  }
  return groups;
}

/** One row of a profile ledger: a field and one of its facts (null: none stored), with its position. */
export type FieldRow<F> = {
  field: F;
  fact: Fact | null;
  /** 1-based position of the entry within its field. */
  n: number;
  /** Number of rows of the field (1 for a field without entries). */
  total: number;
};

/** The rows of a list of fields: one per fact, or one with no fact for a field nothing was stored for. */
export function fieldRows<F extends { id: string }>(
  fields: readonly F[],
  byField: Map<string, Fact[]>,
): FieldRow<F>[] {
  return fields.flatMap((field): FieldRow<F>[] => {
    const entries = byField.get(field.id) ?? [];
    if (entries.length === 0) return [{ field, fact: null, n: 1, total: 1 }];
    return entries.map((fact, index) => ({ field, fact, n: index + 1, total: entries.length }));
  });
}

/** Whether a field has at least one fact with a value (not "No public evidence found"). */
export const hasEvidence = (entries: readonly Fact[] | undefined): boolean =>
  (entries ?? []).some((fact) => fact.status !== "not_found");
