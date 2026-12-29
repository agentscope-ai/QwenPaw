import { SelectionBar } from "./CollectionControls";
import { useCollection } from "../skillCollection";
import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SkillsToolbar } from "./SkillsToolbar";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("@agentscope-ai/design", async () => {
  const antd = await vi.importActual<typeof import("antd")>("antd");
  return { Input: antd.Input, Select: antd.Select };
});

afterEach(() => {
  localStorage.removeItem("qwenpaw.skills.view");
  localStorage.removeItem("qwenpaw.skillPool.view");
});

function ToolbarHarness({ allTags }: { allTags: string[] }) {
  const [searchTags, setSearchTags] = useState<string[]>([]);
  const [filterOpen, setFilterOpen] = useState(false);

  return (
    <SkillsToolbar
      searchQuery=""
      onSearchChange={vi.fn()}
      searchTags={searchTags}
      onTagsChange={setSearchTags}
      allTags={allTags}
      filterOpen={filterOpen}
      onFilterOpenChange={setFilterOpen}
      viewMode="card"
      onViewModeChange={vi.fn()}
    />
  );
}

describe("SkillsToolbar tag filter", () => {
  it("closes the empty tag popup when Escape is pressed", async () => {
    const user = userEvent.setup();
    render(<ToolbarHarness allTags={[]} />);

    const tagFilter = screen.getByRole("combobox", {
      name: "skills.filterByTag",
    });
    await user.pointer({ keys: "[MouseLeft]", target: tagFilter });
    expect(tagFilter).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("skills.noTags")).toBeInTheDocument();
    expect(tagFilter).toHaveFocus();

    await user.keyboard("{Escape}");

    expect(tagFilter).toHaveAttribute("aria-expanded", "false");
  });

  it("closes the populated tag popup when Escape is pressed", async () => {
    const user = userEvent.setup();
    render(<ToolbarHarness allTags={["automation"]} />);

    const tagFilter = screen.getByRole("combobox", {
      name: "skills.filterByTag",
    });
    await user.pointer({ keys: "[MouseLeft]", target: tagFilter });
    expect(tagFilter).toHaveAttribute("aria-expanded", "true");
    expect(
      screen.getByRole("button", { name: "automation" }),
    ).toBeInTheDocument();
    expect(tagFilter).toHaveFocus();

    await user.keyboard("{Escape}");

    expect(tagFilter).toHaveAttribute("aria-expanded", "false");
  });

  it("keeps outside pointer dismissal working", async () => {
    const user = userEvent.setup();
    render(<ToolbarHarness allTags={["automation"]} />);

    const tagFilter = screen.getByRole("combobox", {
      name: "skills.filterByTag",
    });
    await user.pointer({ keys: "[MouseLeft]", target: tagFilter });
    expect(tagFilter).toHaveAttribute("aria-expanded", "true");

    await user.pointer({ keys: "[MouseLeft]", target: document.body });

    expect(tagFilter).toHaveAttribute("aria-expanded", "false");
  });
});

function Workspace({
  simple = false,
  pool = false,
}: {
  simple?: boolean;
  pool?: boolean;
}) {
  const skills: Parameters<typeof useCollection>[0] = simple
    ? [{ name: "docx", source: "builtin", enabled: true }]
    : [
        { name: "docx", source: "builtin", enabled: true, tags: ["docs"] },
        { name: "xlsx", source: "custom", enabled: false, tags: ["sheets"] },
      ];
  const state = useCollection(skills, pool);
  return (
    <SkillsToolbar
      {...state}
      onSearchChange={state.setSearchQuery}
      onTagsChange={state.setSearchTags}
      filterOpen={false}
      onFilterOpenChange={vi.fn()}
      onViewModeChange={state.setViewMode}
    />
  );
}
it("resets facets independently of search, status and layout", async () => {
  const user = userEvent.setup();
  render(<Workspace />);
  const input = screen.getByRole("textbox");
  const filter = screen.getByLabelText("skills.refine");
  await user.click(screen.getByText("tools.filterEnabled"));
  await user.type(input, "docx");
  await user.click(screen.getByLabelText("skills.listView"));
  await user.click(filter);
  await user.click(await screen.findByText("skills.builtin"));
  await user.click(screen.getByLabelText("docs"));
  await user.click(screen.getByText("skills.resetFacets"));
  expect(filter).toHaveFocus();
  expect(input).toHaveValue("docx");
  expect(screen.getByText("tools.filterEnabled")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await user.click(screen.getByText("tools.clearFilters"));
  expect(input).toHaveFocus();
  expect(input).toHaveValue("");
  expect(screen.getByLabelText("skills.listView")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getByRole("button", { name: "common.all 2" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  localStorage.removeItem("qwenpaw.skills.view");
});
it("omits unavailable facets and keeps the pool controls separate", async () => {
  const user = userEvent.setup();
  const { unmount } = render(<Workspace simple />);
  expect(screen.queryByLabelText("skills.refine")).toBeNull();
  screen.getByRole("textbox").focus();
  await user.tab();
  expect(screen.getByLabelText("skills.gridView")).toHaveFocus();
  unmount();
  render(<Workspace pool />);
  const tags = screen.getByRole("button", { name: "skills.tags" });
  expect(tags).toHaveAttribute("title", "skills.tags");
  await user.click(tags);
  await user.click(await screen.findByLabelText("docs"));
  expect(screen.getByLabelText("docs")).toBeChecked();
  await user.keyboard("{Escape}");
  await user.click(screen.getByLabelText("skills.listView"));
  expect(localStorage.getItem("qwenpaw.skillPool.view")).toBe("list");
  localStorage.removeItem("qwenpaw.skillPool.view");
});

it("keeps active tags across text clear and removes individual chips", async () => {
  const user = userEvent.setup();
  render(<Workspace />);
  const input = screen.getByRole("textbox");
  const filter = screen.getByLabelText("skills.refine");
  await user.type(input, "docx");
  await user.click(filter);
  await user.click(await screen.findByLabelText("docs"));
  await user.click(screen.getByLabelText("sheets"));
  await user.keyboard("{Escape}");
  expect(filter).toHaveFocus();
  await user.click(screen.getByLabelText("tools.clearQuery"));
  expect(input).toHaveFocus();
  expect(input).toHaveValue("");
  const docs = screen.getByRole("button", { name: "docs" });
  await user.click(docs);
  expect(input).toHaveFocus();
  expect(screen.getByRole("button", { name: "sheets" })).toBeInTheDocument();
  await user.click(screen.getByText("tools.clearFilters"));
  expect(screen.queryByRole("button", { name: "sheets" })).toBeNull();
  expect(filter).toHaveAttribute("data-active", "false");
});
it("defaults to cards and can switch views with unavailable storage", async () => {
  const key = "qwenpaw.skills.view";
  localStorage.setItem(key, "list");
  const blocked = new Error("blocked");
  const fail = () => {
    throw blocked;
  };
  const read = vi.spyOn(localStorage, "getItem").mockImplementation(fail);
  const write = vi.spyOn(localStorage, "setItem").mockImplementation(fail);
  try {
    const user = userEvent.setup();
    render(<Workspace simple />);
    expect(read).toHaveBeenCalledWith(key);
    expect(read.mock.results.slice(-1)[0]).toEqual({
      type: "throw",
      value: blocked,
    });
    expect(screen.getByLabelText("skills.gridView")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await user.click(screen.getByLabelText("skills.listView"));
    expect(write).toHaveBeenCalledWith(key, "list");
    expect(write.mock.results.slice(-1)[0]).toEqual({
      type: "throw",
      value: blocked,
    });
    expect(screen.getByLabelText("skills.listView")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  } finally {
    read.mockRestore();
    write.mockRestore();
  }
});

function selectedWorkspace() {
  const close = vi.fn();
  render(
    <>
      <Workspace />
      <SelectionBar
        owner="default"
        names={new Set(["xlsx"])}
        matches={[{ name: "docx" }]}
        append={vi.fn()}
        invert={vi.fn()}
        drop={vi.fn()}
        close={close}
        remove={vi.fn()}
        transfer={vi.fn()}
      />
    </>,
  );
  return {
    close,
    input: screen.getByRole("textbox"),
    filter: screen.getByLabelText("skills.refine"),
    user: userEvent.setup(),
  };
}

it("keeps hidden selections through empty and repeated search Escape until explicit exit", async () => {
  const { user, input, close } = selectedWorkspace();
  await user.click(input);
  await user.keyboard("{Escape}docx");
  expect(screen.getByText("skills.outside")).toBeVisible();
  fireEvent.compositionStart(input);
  await user.keyboard("{Escape}");
  expect(input).toHaveValue("docx");
  fireEvent.compositionEnd(input);
  await user.keyboard("{Escape}{Escape}");
  expect(input).toHaveValue("");
  expect(input).toHaveFocus();
  expect(close).not.toHaveBeenCalled();
  await user.click(screen.getByLabelText("skills.clearSelection"));
  expect(close).toHaveBeenCalledOnce();
});

it.each([true, false])(
  "returns focus after leaving facets by Tab (shift %s)",
  async (shift) => {
    const { user, input, filter, close } = selectedWorkspace();
    await user.type(input, "docx");
    await user.click(filter);
    const first = await screen.findByRole("button", { name: "common.all" });
    await waitFor(() => expect(first).toHaveFocus());
    if (!shift) screen.getByLabelText("sheets").focus();
    await user.tab({ shift });
    const focused = document.activeElement;
    if (!(focused instanceof HTMLElement)) {
      throw new Error("Expected an HTML element to receive focus after Tab");
    }
    expect(first.parentElement).not.toContainElement(focused);
    fireEvent.keyDown(focused, {
      key: "Escape",
      isComposing: true,
    });
    expect(filter).toHaveAttribute("aria-expanded", "true");
    const dialog = render(<div role="dialog" />);
    await user.keyboard("{Escape}");
    expect(filter).toHaveAttribute("aria-expanded", "true");
    dialog.unmount();
    await user.keyboard("{Escape}");
    expect(filter).toHaveAttribute("aria-expanded", "false");
    expect(filter).toHaveFocus();
    expect(input).toHaveValue("docx");
    expect(close).not.toHaveBeenCalled();
  },
);

it("ignores composing Escape outside search during workspace selection", async () => {
  const { close } = selectedWorkspace();
  const exit = screen.getByLabelText("skills.clearSelection");
  fireEvent.keyDown(exit, { key: "Escape", isComposing: true });
  expect(close).not.toHaveBeenCalled();
  fireEvent.keyDown(exit, { key: "Escape", keyCode: 229 });
  expect(close).not.toHaveBeenCalled();
  fireEvent.keyDown(exit, { key: "Escape" });
  expect(close).toHaveBeenCalledOnce();
});

it("restores the hidden selection trigger when the dialog had no saved focus", async () => {
  const { close } = selectedWorkspace();
  const trigger = screen.getByRole("button", { name: "skills.outside" });
  const expandedAtReturn: (string | null)[] = [];
  trigger.addEventListener("focus", () =>
    expandedAtReturn.push(trigger.getAttribute("aria-expanded")),
  );
  // Open without a focused trigger to exercise missing native restoration.
  fireEvent.click(trigger);
  const dialog = await screen.findByRole("dialog");
  fireEvent.keyDown(dialog, { key: "Escape", keyCode: 27 });
  await waitFor(() => expect(trigger).toHaveFocus(), { timeout: 3000 });
  expect(expandedAtReturn).toEqual(["false"]);
  expect(close).not.toHaveBeenCalled();
});

it("hands focus to the first enabled action after dropping hidden names", async () => {
  function Bar() {
    const [names, setNames] = useState(new Set(["docx", "xlsx"]));
    return (
      <SelectionBar
        owner="default"
        names={names}
        matches={[{ name: "docx" }]}
        skills={[{ name: "docx", enabled: true }]}
        append={vi.fn()}
        drop={() => setNames(new Set(["docx"]))}
        close={vi.fn()}
        remove={vi.fn()}
        transfer={vi.fn()}
        enable={vi.fn()}
        disable={vi.fn()}
      />
    );
  }
  const user = userEvent.setup();
  render(<Bar />);
  await user.click(screen.getByText("skills.outside"));
  await user.click(await screen.findByText("skills.dropOutside"));
  await waitFor(() => expect(screen.getByText("common.disable")).toHaveFocus());
  await user.tab();
  expect(screen.getByLabelText("common.actions")).toHaveFocus();
});

it("offers select-all directly without applying any skill changes", () => {
  const append = vi.fn();
  const enable = vi.fn();
  const disable = vi.fn();
  const props = {
    matches: [{ name: "docx" }],
    append,
    enable,
    disable,
    close: vi.fn(),
    drop: vi.fn(),
    remove: vi.fn(),
    transfer: vi.fn(),
  };
  const { rerender } = render(<SelectionBar {...props} names={new Set()} />);
  const all = screen.getByRole("button", { name: "skills.addMatches" });
  fireEvent.click(all);
  expect(append).toHaveBeenCalledOnce();
  rerender(<SelectionBar {...props} names={new Set(["docx"])} />);
  expect(all).toBeDisabled();
  expect(enable).not.toHaveBeenCalled();
  expect(disable).not.toHaveBeenCalled();
});

it("only a visible modal takes Escape before selection", () => {
  const { close } = selectedWorkspace();
  const dialog = document.createElement("div");
  dialog.setAttribute("role", "dialog");
  document.body.append(dialog);
  try {
    fireEvent.keyDown(document, { key: "Escape" });
    expect(close).not.toHaveBeenCalled();
    dialog.hidden = true;
    fireEvent.keyDown(document, { key: "Escape" });
    expect(close).toHaveBeenCalledOnce();
  } finally {
    dialog.remove();
  }
});

it("keeps pool source, tags and list mode independent of keyboard search", async () => {
  const user = userEvent.setup();
  render(<Workspace pool />);
  const input = screen.getByRole("textbox", {
    name: "skills.searchPlaceholder",
  });
  const group = screen.getByRole("group", { name: "skills.source" });
  const all = screen.getByRole("button", { name: "common.all 2" });
  const custom = screen.getByRole("button", { name: "skills.custom 1" });
  const tags = screen.getByLabelText("skills.tags");
  expect(group).toContainElement(custom);
  await user.click(all);
  await user.keyboard("{ArrowLeft}");
  expect(custom).toHaveFocus();
  expect(custom).toHaveAttribute("aria-pressed", "true");
  await user.keyboard("/");
  expect(input).toHaveFocus();
  await user.keyboard("xlsx");
  await user.click(tags);
  const sheets = await screen.findByLabelText("sheets");
  await waitFor(() => expect(screen.getByLabelText("docs")).toHaveFocus());
  await user.click(sheets);
  await user.keyboard("{Escape}");
  expect(tags).toHaveFocus();
  await user.click(screen.getByLabelText("skills.listView"));
  await user.click(screen.getByLabelText("tools.clearQuery"));
  expect(input).toHaveFocus();
  expect(input).toHaveValue("");
  expect(custom).toHaveAttribute("aria-pressed", "true");
  await user.click(screen.getByRole("button", { name: "sheets" }));
  expect(input).toHaveFocus();
  expect(custom).toHaveAttribute("aria-pressed", "true");
  await user.click(screen.getByText("tools.clearFilters"));
  expect(input).toHaveFocus();
  expect(all).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByLabelText("skills.listView")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  localStorage.removeItem("qwenpaw.skillPool.view");
});
