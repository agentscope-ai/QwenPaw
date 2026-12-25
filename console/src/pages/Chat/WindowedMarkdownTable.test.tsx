import { act, cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import XMarkdown from "@ant-design/x-markdown";
import {
  WindowedMarkdownTable,
  WindowedMarkdownTableBody,
} from "./WindowedMarkdownTable";
import { revealCachedMessage } from "./MeasuredMessageWindow";

afterEach(cleanup);

it("opts scrollable tables with inline code into the chat table styles", () => {
  const command =
    "pytest tests/unit/modes/test_code_mode_subagent_isolation.py -v";
  const view = render(
    <XMarkdown
      content={`Run \`${command}\`\n\n| Command | Result |\n| --- | --- |\n| \`${command}\` | 4 passed |`}
      components={{ table: WindowedMarkdownTable }}
    />,
  );

  expect(view.getByRole("table")).toHaveAttribute("data-chat-scroll-table");
  expect(view.getByRole("table").parentElement).not.toHaveAttribute("tabindex");
  expect(view.container.querySelector("td code")).toHaveTextContent(command);
  expect(
    view.container.querySelector("p code")?.closest("[data-chat-scroll-table]"),
  ).toBeNull();
});

it.each([201, 1000])("keeps %i rows scrollable with bounded DOM", (count) => {
  const content =
    "| Module | State |\n| --- | --- |\n" +
    Array.from({ length: count }, (_, i) => `| module-${i} | verified |`).join(
      "\n",
    );
  const view = render(
    <div data-history-message-window="true">
      <XMarkdown
        content={content}
        components={{
          table: WindowedMarkdownTable,
          tbody: WindowedMarkdownTableBody,
        }}
      />
    </div>,
  );
  const table = view.getByRole("table");
  expect(table).not.toHaveAttribute("data-chat-scroll-table");
  expect(table).toHaveStyle({ minWidth: "32em", tableLayout: "fixed" });
  expect(table.parentElement).toHaveAttribute("tabindex", "0");
  expect(
    view.container.querySelectorAll("tbody > tr[data-window-row]"),
  ).toHaveLength(32);
  expect(
    view.container
      .querySelector("tbody > tr > td[colspan]")
      ?.getAttribute("colspan"),
  ).toBe("2");
  expect(view.container.querySelectorAll("tbody > div")).toHaveLength(0);
  act(() => {
    expect(
      revealCachedMessage(
        view.container.firstElementChild as HTMLElement,
        `table-row:${count - 1}`,
        () => {},
      ),
    ).toBe(true);
  });
  expect(view.getByText(`module-${count - 1}`)).toBeInTheDocument();
  expect(
    view.container.querySelectorAll("tbody > tr[data-window-row]"),
  ).toHaveLength(32);
});
