import { renderHook, act } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SKILL_TAG_FILTER_PREFIX } from "@/constants/skill";
import { useCollection, skillGroup, skillLabel } from "./skillCollection";

const translations = vi.hoisted(() => ({
  t: (k: string) => (k === "skills.catalog.docx" ? "Word 文档" : k),
}));
vi.mock("react-i18next", () => ({ useTranslation: () => translations }));
const rows = [
  { name: "docx", source: "builtin", enabled: true, tags: [] },
  {
    name: "weekly",
    source: "customized",
    enabled: false,
    tags: ["办公", "协作"],
  },
  { name: "notes", source: "customized", enabled: true, tags: ["协作"] },
];
describe("Skill collection contracts", () => {
  it("keeps the two page filters independent and intersects source, state, search and tags", () => {
    const { result } = renderHook(() => ({
      skills: useCollection(rows),
      pool: useCollection(rows, true),
    }));
    act(() => {
      result.current.skills.collection.setSource("custom");
      result.current.skills.collection.setStatus("disabled");
      result.current.skills.setSearchTags(
        ["办公", "协作"].map((t) => SKILL_TAG_FILTER_PREFIX + t),
      );
    });
    expect(result.current.skills.filteredSkills).toEqual([rows[1]]);
    expect(result.current.skills.collection.counts).toEqual([3, 2, 1]);
    expect(result.current.pool.collection.counts).toEqual([3, 1, 2]);
    expect(result.current.pool.filteredSkills).toEqual(rows);
    act(() => result.current.skills.setSearchQuery("docx"));
    expect(result.current.skills.filteredSkills).toEqual([]);
    act(() => {
      result.current.skills.collection.reset();
      result.current.skills.setSearchQuery(" Word 文档 ");
    });
    expect(result.current.skills.filteredSkills).toEqual([rows[0]]);
  });
  it("assigns a single stable group and keeps non-builtin names", () => {
    expect(skillGroup(rows[1])).toBe("office");
    expect(skillGroup({ ...rows[1], tags: ["协作", "办公"] })).toBe("office");
    expect(skillGroup({ ...rows[0], tags: ["协作"] })).toBe("office");
    expect(skillGroup({ ...rows[0], name: "unknown" })).toBe("other");
    expect(skillLabel({ ...rows[0], source: "agent" }, translations.t)).toBe(
      "docx",
    );
  });
  it("uses separate view preferences", () => {
    const { result } = renderHook(() => ({
      skills: useCollection(rows),
      pool: useCollection(rows, true),
    }));
    act(() => result.current.skills.setViewMode("list"));
    expect(result.current.pool.viewMode).toBe("card");
    expect(renderHook(() => useCollection(rows)).result.current.viewMode).toBe(
      "list",
    );
    act(() => result.current.skills.setViewMode("card"));
  });
});
