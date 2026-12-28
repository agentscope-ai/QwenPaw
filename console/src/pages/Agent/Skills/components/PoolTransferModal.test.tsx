import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { PoolTransferModal } from "./PoolTransferModal";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("@agentscope-ai/design", () => vi.importActual("antd"));

// rc-dialog checks keyCode, which user-event leaves unset.
function escape() {
  fireEvent.keyDown(document.activeElement!, { key: "Escape", keyCode: 27 });
}

function picker(phase: "idle" | "preview" | "writing", cancel: () => void) {
  return (
    <PoolTransferModal
      mode="download"
      transfer={{
        phase,
        owner: "Atlas",
        completed: [],
        rejected: [],
        rollbackFailed: [],
        unattempted: [],
        accessLost: false,
        uncertain: [],
        verification: "loading",
        recheck: vi.fn(),
        catalogState: "ready",
        retry: vi.fn(),
      }}
      poolSkills={[{ name: "sample", source: "custom", tags: ["office"] }]}
      skills={[]}
      onCancel={cancel}
      onUpload={vi.fn()}
      onDownload={vi.fn()}
    />
  );
}

it("keeps Escape available while awaiting preview but not after submission", async () => {
  const user = userEvent.setup();
  const cancel = vi.fn();
  const { rerender } = render(picker("idle", cancel));
  await user.click(await screen.findByRole("button", { name: "sample" }));
  const submit = screen.getByRole("button", {
    name: "skills.downloadFromPool",
  });
  submit.focus();
  rerender(picker("preview", cancel));
  expect(screen.getByRole("button", { name: "common.cancel" })).toHaveFocus();
  escape();
  expect(cancel).toHaveBeenCalledTimes(1);
  rerender(picker("writing", cancel));
  expect(screen.getByRole("button", { name: "common.cancel" })).toBeDisabled();
  escape();
  expect(cancel).toHaveBeenCalledTimes(1);
});

it("dismisses the tag filter before the transfer dialog", async () => {
  const user = userEvent.setup();
  const cancel = vi.fn();
  render(picker("idle", cancel));
  const tags = await screen.findByRole("combobox", {
    name: "skills.filterByTag",
  });
  await user.pointer({ keys: "[MouseLeft]", target: tags });
  expect(tags).toHaveAttribute("aria-expanded", "true");
  escape();
  expect(tags).toHaveAttribute("aria-expanded", "false");
  expect(tags).toHaveFocus();
  expect(cancel).not.toHaveBeenCalled();
  escape();
  expect(cancel).toHaveBeenCalledTimes(1);
});

it.each(["skills.selectMatches", "skills.selectBuiltinMatches"])(
  "adds matching skills with %s and never resends locked selections",
  async (action) => {
    const user = userEvent.setup();
    const submit = vi.fn();
    const base = picker("idle", vi.fn()).props;
    const view = (completed: string[] = []) => (
      <PoolTransferModal
        {...base}
        onDownload={submit}
        transfer={{
          ...base.transfer,
          completed,
          uncertain: ["locked"],
          verification: new Set(),
        }}
        poolSkills={["hidden", "match", "locked"].map((name) => ({
          name,
          source: "builtin",
          tags: [],
        }))}
      />
    );
    const { rerender } = render(view());
    const search = screen.getByLabelText("skills.searchPlaceholder");
    const button = (name: string) => screen.getByRole("button", { name });
    await user.click(button("hidden"));
    await user.type(search, "match");
    await user.click(button(action));
    await user.type(search, "absent");
    expect(button(action)).toBeDisabled();
    await user.click(button("skills.downloadFromPool"));
    expect(submit).toHaveBeenLastCalledWith(["hidden", "match"]);
    await user.clear(search);
    rerender(view(["hidden"]));
    await user.click(button(action));
    expect(button("hidden")).toBeDisabled();
    expect(button("locked")).toBeDisabled();
    await user.click(button("skills.downloadFromPool"));
    expect(submit).toHaveBeenLastCalledWith(["match"]);
    await user.click(button("skills.clearAllSelections"));
    expect(button("skills.downloadFromPool")).toBeDisabled();
  },
);

it("keeps keyboard focus in the picker during catalog retry", async () => {
  const cancel = vi.fn(),
    user = userEvent.setup();
  const base = picker("idle", cancel);
  const { rerender } = render(
    <PoolTransferModal
      {...base.props}
      transfer={{ ...base.props.transfer, catalogState: "error" }}
    />,
  );
  screen.getByRole("button", { name: "common.retry" }).focus();
  await user.keyboard("{Enter}");
  rerender(base);
  expect(
    screen.getByRole("group", { name: "skills.selectPoolItem" }),
  ).toHaveFocus();
  escape();
  expect(cancel).toHaveBeenCalledTimes(1);
});

it("keeps a retry separate from continuing with the remaining selection", async () => {
  const user = userEvent.setup();
  const onDownload = vi.fn();
  const base = picker("idle", vi.fn()).props;
  const view = (rejected: string[], accessLost = false) => (
    <PoolTransferModal
      {...base}
      onDownload={onDownload}
      poolSkills={["first", "second", "third"].map((name) => ({
        name,
        source: "builtin",
        tags: [],
      }))}
      transfer={{
        ...base.transfer,
        rejected,
        accessLost,
        unattempted: rejected.length ? ["third"] : [],
      }}
    />
  );
  const { rerender } = render(view([]));
  const button = (name: string) => screen.getByRole("button", { name });
  await user.click(button("second"));
  await user.click(button("third"));
  rerender(view(["second"]));
  expect(button("second")).toBeDisabled();
  await user.click(button("skills.retryDownload"));
  expect(onDownload).toHaveBeenLastCalledWith(["second"]);
  await user.click(button("skills.continueDownload"));
  expect(onDownload).toHaveBeenLastCalledWith(["third"]);
  await user.click(button("first"));
  await user.click(button("skills.downloadFromPool"));
  expect(onDownload).toHaveBeenLastCalledWith(["third", "first"]);
  rerender(view(["second"], true));
  expect(button("skills.downloadFromPool")).toBeDisabled();
  expect(
    screen.queryByRole("button", { name: "skills.retryDownload" }),
  ).toBeNull();
});
