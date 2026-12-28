// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ChannelCard } from "./ChannelCard";
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: { defaultValue?: string }) =>
      options?.defaultValue ?? key,
  }),
}));
vi.mock("./ChannelIcon", () => ({
  ChannelIcon: () => <span aria-hidden="true" />,
}));
describe("ChannelCard", () => {
  it("keeps the channel identity and shows only configured prefixes", () => {
    const props = { channelKey: "console" as const, onClick: vi.fn() };
    const { rerender } = render(
      <ChannelCard {...props} config={{}} isBuiltin />,
    );
    expect(screen.getByRole("button", { name: "Console" })).toBeInstanceOf(
      HTMLButtonElement,
    );
    expect(screen.queryByText("channels.configureAction")).toBeNull();
    expect(screen.getByRole("button")).toHaveAttribute(
      "aria-haspopup",
      "dialog",
    );
    expect(screen.getByText("channels.builtin")).toBeTruthy();
    expect(
      screen.queryByText(/channels.botPrefix|channels.notSet|common.enabled/),
    ).toBeNull();
    rerender(
      <ChannelCard
        {...props}
        config={{ bot_prefix: "@Atlas" }}
        isBuiltin={false}
      />,
    );
    expect(screen.getByText("channels.custom")).toBeTruthy();
    expect(screen.getByText(/@Atlas/)).toBeTruthy();
  });
  it.each(["click", "Enter", " "])(
    "activates once for %s",
    async (interaction) => {
      const user = userEvent.setup();
      const onClick = vi.fn();
      render(
        <ChannelCard
          channelKey="console"
          config={{}}
          isBuiltin
          onClick={onClick}
        />,
      );
      const row = screen.getByRole("button", { name: "Console" });
      if (interaction === "click") await user.click(row);
      else {
        row.focus();
        await user.keyboard(interaction === "Enter" ? "{Enter}" : " ");
      }
      expect(onClick).toHaveBeenCalledTimes(1);
    },
  );
});
