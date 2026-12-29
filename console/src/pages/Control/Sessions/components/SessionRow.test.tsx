// @vitest-environment jsdom
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, it, expect, vi } from "vitest";
import { ConfigProvider } from "antd";
import { SessionRow, SortMenu, timeLabels } from "./SessionRow";
import { formatTime, type Session } from "./constants";
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@agentscope-ai/design", async () => ({
  Popover: (await import("antd")).Popover,
}));
vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: {} }),
}));
vi.mock("@/hooks/useIsMobile", () => ({ useIsMobile: () => false }));
vi.mock("../../Channels/components", () => ({ ChannelIcon: () => null }));
afterEach(() => {
  vi.clearAllMocks();
  cleanup();
  vi.restoreAllMocks();
});
const row: Session = {
  id: "record",
  session_id: "session",
  user_id: "Ada",
  name: "Report",
  channel: "console",
  created_at: "2026-01-01T10:00:00Z",
  updated_at: "2026-02-02T10:00:00Z",
  archived_at: "2026-03-03T10:00:00Z",
  archived: true,
};
const props = {
  row,
  hint: "Ada",
  owner: "Agent",
  batch: false,
  blocked: false,
  checked: false,
  failed: false,
  toggle: vi.fn(),
  act: vi.fn(),
  field: "archived_at" as const,
};
it.each(["created_at", "updated_at", "archived_at"] as const)(
  "shows the actual sort field %s in both header and row",
  (field) => {
    const { container } = render(
      <>
        <SortMenu
          archived
          compact={false}
          order={{ field, descending: true }}
          change={vi.fn()}
        />
        <SessionRow {...props} field={field} />
      </>,
    );
    expect(
      screen.getByRole("button", { name: /sessions.sort/ }),
    ).toHaveTextContent(timeLabels[field]);
    expect(container.querySelector("time")).toHaveAttribute(
      "title",
      formatTime(row[field] ?? null),
    );
  },
);
it("toggles the name and row without detail or single actions during selection", () => {
  const { container } = render(<SessionRow {...props} batch />);
  expect(
    screen.queryByRole("button", {
      name: /sessions.more|sessions.restore|sessions.detail/,
    }),
  ).toBeNull();
  fireEvent.click(screen.getByText("Report"));
  expect(props.toggle).toHaveBeenCalledOnce();
  expect(screen.queryByText("record")).toBeNull();
  expect(screen.getByRole("checkbox")).toHaveFocus();
  fireEvent.click(container.querySelector("time")!);
  expect(props.toggle).toHaveBeenCalledTimes(2);
});
it("keeps identity fields and copy actions in read-only details without toggling selection", async () => {
  // jsdom has no layout or transition events for Ant's portal.
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
    new DOMRect(20, 20, 200, 40),
  );
  render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <SessionRow {...props} />
    </ConfigProvider>,
  );

  const name = screen.getByRole("button", {
    name: /sessions\.detail ·\s*Report\s*· Ada/,
  });
  fireEvent.click(name);
  await screen.findByText("record");
  expect(name).toHaveAttribute("aria-expanded", "true");
  await waitFor(() => expect(screen.getByText("session")).toBeVisible());
  expect(screen.getAllByRole("button", { name: /common.copy/ })).toHaveLength(
    3,
  );
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(props.toggle).not.toHaveBeenCalled();
  fireEvent.keyDown(name, { key: "Escape" });
  expect(name).toHaveAttribute("aria-expanded", "false");
});
it("opens details from the row and restores focus on Escape", async () => {
  const { container } = render(<SessionRow {...props} />);
  fireEvent.click(container.querySelector("time")!);
  const copy = await screen.findByRole("button", {
    name: /common\.copy · sessions\.recordId/,
  });
  copy.focus();
  fireEvent.keyDown(copy, { key: "Escape" });
  expect(
    screen.getByRole("button", { name: /sessions\.detail ·\s*Report/ }),
  ).toHaveFocus();
});
it.each([true, false])(
  "omits redundant details in the menu for archived=%s",
  async (archived) => {
    render(<SessionRow {...props} row={{ ...row, archived }} />);
    fireEvent.click(screen.getByRole("button", { name: /sessions.more/ }));
    await screen.findByRole("menuitem", { name: /common.delete/ });
    expect(
      screen.queryByRole("menuitem", { name: /sessions.detail/ }),
    ).toBeNull();
    expect(
      !!screen.queryByRole("menuitem", { name: /chat.contextMenu.rename/ }),
    ).toBe(!archived);
  },
);
