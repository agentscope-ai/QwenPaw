import type { HarnessModel } from "@/api/modules/harness";

export function harnessModelCatalog(rows: HarnessModel[]) {
  function resolve(row?: HarnessModel) {
    return row?.alias_for
      ? rows.find((candidate) => candidate.id === row.alias_for) ?? row
      : row;
  }
  const recommended = resolve(rows.find((row) => row.is_default));
  return {
    choices: rows.filter((row) => resolve(row) === row),
    recommended,
    selected: (id?: string | null) =>
      id ? resolve(rows.find((row) => row.id === id)) : recommended,
  };
}
