import type { PoolSkillSpec } from "../../../api/types";

export type SkillPoolSortField = "name" | "last_updated";
export type SkillPoolSortDirection = "asc" | "desc";

export interface SkillPoolSort {
  field: SkillPoolSortField;
  direction: SkillPoolSortDirection;
}

export const DEFAULT_SKILL_POOL_SORT: SkillPoolSort = {
  field: "name",
  direction: "asc",
};

export function defaultSkillPoolSortDirection(
  field: SkillPoolSortField,
): SkillPoolSortDirection {
  return field === "last_updated" ? "desc" : "asc";
}

export function toggleSkillPoolSort(
  current: SkillPoolSort,
  field: SkillPoolSortField,
): SkillPoolSort {
  if (current.field === field) {
    return {
      field,
      direction: current.direction === "asc" ? "desc" : "asc",
    };
  }
  return {
    field,
    direction: defaultSkillPoolSortDirection(field),
  };
}

function parseUpdatedAt(value?: string): number | null {
  if (!value) return null;
  const timestamp = Date.parse(value);
  return Number.isFinite(timestamp) ? timestamp : null;
}

function createNameCollator(locale?: string): Intl.Collator {
  const normalized = locale?.trim().replace(/_/g, "-");
  const options: Intl.CollatorOptions = {
    numeric: true,
    sensitivity: "base",
  };
  if (normalized) {
    try {
      return new Intl.Collator(normalized, options);
    } catch {
      // Fall back to the default runtime locale for invalid tags.
    }
  }
  return new Intl.Collator(undefined, options);
}

function compareNames(
  a: PoolSkillSpec,
  b: PoolSkillSpec,
  collator: Intl.Collator,
): number {
  return collator.compare(a.name, b.name);
}

function compareSkills(
  a: PoolSkillSpec,
  b: PoolSkillSpec,
  sort: SkillPoolSort,
  collator: Intl.Collator,
): number {
  if (sort.field === "name") {
    const cmp = compareNames(a, b, collator);
    return sort.direction === "asc" ? cmp : -cmp;
  }

  const aUpdated = parseUpdatedAt(a.last_updated);
  const bUpdated = parseUpdatedAt(b.last_updated);
  if (aUpdated === null && bUpdated === null) {
    return compareNames(a, b, collator);
  }
  if (aUpdated === null) return 1;
  if (bUpdated === null) return -1;
  if (aUpdated !== bUpdated) {
    return sort.direction === "asc" ? aUpdated - bUpdated : bUpdated - aUpdated;
  }
  return compareNames(a, b, collator);
}

export function sortPoolSkills(
  skills: PoolSkillSpec[],
  sort: SkillPoolSort,
  locale?: string,
): PoolSkillSpec[] {
  const collator = createNameCollator(locale);
  return skills.slice().sort((a, b) => compareSkills(a, b, sort, collator));
}
