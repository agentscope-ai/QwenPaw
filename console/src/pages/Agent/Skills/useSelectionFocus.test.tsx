import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, it } from "vitest";
import { useSelectionFocus } from "./useSelectionFocus";

function Workspace({
  names,
  search = true,
  onDelete,
  owner = "default",
  ready = true,
  failed = false,
  downloadReturn,
}: {
  names: string[];
  owner?: string;
  ready?: boolean;
  failed?: boolean;
  downloadReturn?: { current: string | undefined };
  search?: boolean;
  onDelete?: (restore: () => void) => void;
}) {
  const [active, setActive] = useState(false);
  const { header, body, loadError, remember, exit, afterDelete } =
    useSelectionFocus(
      active,
      owner,
      names.map((name) => ({ name })),
      ready && !failed,
      failed,
      downloadReturn,
    );
  if (failed) {
    return (
      <>
        <div ref={loadError} {...(ready ? {} : { inert: "" })}>
          <button disabled={!ready}>Retry</button>
        </div>
        <button>Next</button>
      </>
    );
  }
  const enter = (name?: string) => {
    remember(name);
    setActive(true);
  };
  return (
    <>
      <div ref={header}>
        {downloadReturn && ready && (
          <button data-settings-open="skill-add">Add</button>
        )}
        <button data-selection-menu="" onClick={() => enter()}>
          More
        </button>
      </div>
      <div ref={body}>
        {search && <input placeholder="Search" />}
        {names.map((name) => (
          <button
            key={name}
            role="checkbox"
            aria-checked={active}
            aria-label={name}
            onClick={() => enter(name)}
          />
        ))}
      </div>
      {active && onDelete && (
        <button
          onClick={() => {
            setActive(false);
            onDelete(afterDelete);
          }}
        >
          Delete
        </button>
      )}
      {active && (
        <button onClick={() => exit(() => setActive(false))}>Exit</button>
      )}
    </>
  );
}

it.each([
  ["More", ["xlsx"], "More"],
  ["docx", ["docx", "xlsx"], "docx"],
  ["docx", ["xlsx"], "xlsx"],
  ["docx", [], "search"],
  ["docx", [], "More"],
] as const)(
  "restores the first %s entry after the results change to %j (%s)",
  async (entry, names, expected) => {
    const user = userEvent.setup();
    const { rerender } = render(<Workspace names={["docx", "xlsx"]} />);
    const more = screen.getByRole("button", { name: "More" });
    await user.click(entry === "More" ? more : screen.getByLabelText(entry));
    await user.click(screen.getByLabelText("xlsx"));
    rerender(<Workspace names={[...names]} search={expected !== "More"} />);
    await user.click(screen.getByText("Exit"));
    const target =
      expected === "More"
        ? more
        : expected === "search"
        ? screen.getByRole("textbox")
        : screen.getByLabelText(expected);
    expect(target).toHaveFocus();
    expect(target).toHaveAttribute("data-selection-return");
    await user.tab();
    expect(target).not.toHaveAttribute("data-selection-return");
  },
);

it.each([false, true])(
  "restores after deletion unless focus moved (%s)",
  async (moved) => {
    const user = userEvent.setup();
    let finish!: () => void;
    const { rerender } = render(
      <Workspace
        names={["docx", "epub", "xlsx"]}
        onDelete={(restore) => {
          finish = restore;
        }}
      />,
    );
    await user.click(screen.getByLabelText("docx"));
    await user.click(screen.getByText("Delete"));
    rerender(<Workspace names={["epub", "xlsx"]} />);
    const input = screen.getByRole("textbox");
    if (moved) await user.click(input);
    act(() => finish());
    expect(moved ? input : screen.getByLabelText("epub")).toHaveFocus();
  },
);

it.each([false, true])(
  "only restores missing focus on new workspace readiness (moved %s)",
  async (moved) => {
    const user = userEvent.setup();
    const { rerender } = render(<Workspace names={["docx"]} />);
    await user.click(screen.getByLabelText("docx"));
    rerender(<Workspace names={["other"]} owner="other" ready={false} />);
    expect(document.body).toHaveFocus();
    const more = screen.getByText("More");
    if (moved) more.focus();
    rerender(<Workspace names={["other"]} owner="other" />);
    expect(moved ? more : screen.getByRole("textbox")).toHaveFocus();
  },
);

it.each([false, true])(
  "hands off a failed switch once when retry becomes usable (moved %s)",
  async (moved) => {
    const user = userEvent.setup();
    const { rerender } = render(<Workspace names={["docx"]} />);
    await user.click(screen.getByLabelText("docx"));
    rerender(<Workspace names={[]} owner="other" ready={false} />);
    expect(document.body).toHaveFocus();
    rerender(<Workspace names={[]} owner="other" failed ready={false} />);
    const retry = screen.getByText("Retry");
    expect(retry).toBeDisabled();
    expect(document.body).toHaveFocus();
    await act(async () => {
      retry.removeAttribute("disabled");
    });
    expect(document.body).toHaveFocus();
    const next = screen.getByText("Next");
    if (moved) next.focus();
    rerender(<Workspace names={[]} owner="other" failed />);
    await waitFor(() => expect(moved ? next : retry).toHaveFocus());
    if (!moved) await user.tab();
    expect(next).toHaveFocus();
    next.blur();
    rerender(<Workspace names={[]} owner="other" failed />);
    expect(document.body).toHaveFocus();
    rerender(<Workspace names={["new"]} owner="other" />);
    expect(screen.getByRole("textbox")).toHaveFocus();
  },
);

it("drops pending retry focus on another switch or unmount", async () => {
  const { rerender, unmount } = render(<Workspace names={["docx"]} />);
  await userEvent.click(screen.getByLabelText("docx"));
  rerender(<Workspace names={[]} owner="other" failed ready={false} />);
  const stale = screen.getByText("Retry");
  rerender(<Workspace names={[]} owner="third" ready={false} />);
  await act(async () => {
    stale.removeAttribute("disabled");
  });
  expect(document.body).toHaveFocus();
  rerender(<Workspace names={[]} owner="third" failed />);
  expect(screen.getByText("Retry")).toHaveFocus();
  unmount();
  render(<Workspace names={[]} owner="third" failed />);
  expect(document.body).toHaveFocus();
});

it.each(["success", "switched", "moved", "failure"])(
  "restores focus after a skill download refresh (%s)",
  (scenario) => {
    const downloadReturn = { current: "default" as string | undefined };
    const view = (ready: boolean) => (
      <Workspace
        names={["demo"]}
        ready={ready}
        owner={ready && scenario === "switched" ? "other" : "default"}
        failed={ready && scenario === "failure"}
        downloadReturn={downloadReturn}
      />
    );
    const { rerender } = render(view(false));
    if (scenario === "moved") screen.getByText("More").focus();
    rerender(view(true));
    if (scenario === "switched")
      expect(screen.getByText("Add")).not.toHaveFocus();
    else
      expect(
        screen.getByText(
          scenario === "moved"
            ? "More"
            : scenario === "failure"
            ? "Retry"
            : "Add",
        ),
      ).toHaveFocus();
    if (scenario === "failure") {
      rerender(view(false));
      rerender(<Workspace names={["demo"]} downloadReturn={downloadReturn} />);
      expect(screen.getByText("Add")).toHaveFocus();
    }
    expect(downloadReturn.current).toBeUndefined();
  },
);
