import { describe, expect, it } from "vitest";
import type { PoolSkillSpec } from "../../../api/types";
import {
  DEFAULT_SKILL_POOL_SORT,
  sortPoolSkills,
  toggleSkillPoolSort,
} from "./skillSort";

function skill(name: string, last_updated?: string): PoolSkillSpec {
  return {
    name,
    source: "local",
    last_updated,
  };
}

describe("sortPoolSkills", () => {
  it("sorts by name ascending and descending", () => {
    const skills = [skill("zeta"), skill("alpha"), skill("beta")];

    expect(
      sortPoolSkills(skills, { field: "name", direction: "asc" }).map(
        (item) => item.name,
      ),
    ).toEqual(["alpha", "beta", "zeta"]);
    expect(
      sortPoolSkills(skills, { field: "name", direction: "desc" }).map(
        (item) => item.name,
      ),
    ).toEqual(["zeta", "beta", "alpha"]);
  });

  it("sorts by last updated and keeps missing timestamps last", () => {
    const skills = [
      skill("missing"),
      skill("old", "2026-01-01T00:00:00Z"),
      skill("new", "2026-03-01T00:00:00Z"),
    ];

    expect(
      sortPoolSkills(skills, {
        field: "last_updated",
        direction: "desc",
      }).map((item) => item.name),
    ).toEqual(["new", "old", "missing"]);
    expect(
      sortPoolSkills(skills, {
        field: "last_updated",
        direction: "asc",
      }).map((item) => item.name),
    ).toEqual(["old", "new", "missing"]);
  });

  it("falls back to names when timestamps are equal", () => {
    const timestamp = "2026-02-01T00:00:00Z";
    const skills = [skill("beta", timestamp), skill("alpha", timestamp)];

    expect(
      sortPoolSkills(skills, {
        field: "last_updated",
        direction: "desc",
      }).map((item) => item.name),
    ).toEqual(["alpha", "beta"]);
  });

  it("puts empty and invalid timestamps last and orders them by name", () => {
    const skills = [
      skill("zeta"),
      skill("alpha", "invalid-date"),
      skill("beta", ""),
      skill("new", "2026-03-01T00:00:00Z"),
    ];

    expect(
      sortPoolSkills(skills, {
        field: "last_updated",
        direction: "desc",
      }).map((item) => item.name),
    ).toEqual(["new", "alpha", "beta", "zeta"]);
  });

  it("uses numeric and case-insensitive name ordering with a locale", () => {
    const skills = [
      skill("skill-10"),
      skill("Beta"),
      skill("skill-2"),
      skill("alpha"),
    ];

    expect(
      sortPoolSkills(skills, { field: "name", direction: "asc" }, "en").map(
        (item) => item.name,
      ),
    ).toEqual(["alpha", "Beta", "skill-2", "skill-10"]);
  });

  it("normalizes underscore locales like zh_CN", () => {
    const skills = [
      skill("skill-10"),
      skill("Beta"),
      skill("skill-2"),
      skill("alpha"),
    ];

    expect(
      sortPoolSkills(skills, { field: "name", direction: "asc" }, "zh_CN").map(
        (item) => item.name,
      ),
    ).toEqual(["alpha", "Beta", "skill-2", "skill-10"]);
  });

  it("falls back to the default locale for invalid locale tags", () => {
    const skills = [skill("skill-10"), skill("skill-2")];

    expect(() =>
      sortPoolSkills(
        skills,
        { field: "name", direction: "asc" },
        "invalid locale!",
      ),
    ).not.toThrow();
    expect(
      sortPoolSkills(
        skills,
        { field: "name", direction: "asc" },
        "invalid locale!",
      ).map((item) => item.name),
    ).toEqual(["skill-2", "skill-10"]);
  });
});

describe("toggleSkillPoolSort", () => {
  it("toggles the active field and resets direction for a new field", () => {
    expect(toggleSkillPoolSort(DEFAULT_SKILL_POOL_SORT, "name")).toEqual({
      field: "name",
      direction: "desc",
    });
    expect(
      toggleSkillPoolSort({ field: "name", direction: "desc" }, "last_updated"),
    ).toEqual({
      field: "last_updated",
      direction: "desc",
    });
    expect(
      toggleSkillPoolSort(
        { field: "last_updated", direction: "desc" },
        "last_updated",
      ),
    ).toEqual({
      field: "last_updated",
      direction: "asc",
    });
  });
});
