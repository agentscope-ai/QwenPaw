import { describe, it, expect, vi } from "vitest";
import { fireEvent, screen } from "@testing-library/react";
import { renderWithProviders } from "@/test/common_setup";

import ChatActionGroup from "./index";

vi.mock("react-i18next", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-i18next")>()),
  useTranslation: () => ({ t: (key: string) => key }),
}));

describe("ChatActionGroup", () => {
  it("renders without crash", () => {
    expect(() => renderWithProviders(<ChatActionGroup />)).not.toThrow();
  });

  it("does not render the former history or overflow actions", () => {
    renderWithProviders(<ChatActionGroup />);
    expect(
      document.querySelector('[data-icon="SparkHistoryLine"]'),
    ).not.toBeInTheDocument();
    expect(document.querySelector(".anticon-more")).not.toBeInTheDocument();
  });

  it("keeps the terminal before the workspace toggle alongside new chat", () => {
    const onToggleTerminal = vi.fn();
    renderWithProviders(
      <ChatActionGroup
        terminalEnabled
        onToggleTerminal={onToggleTerminal}
        onToggleWorkspace={vi.fn()}
      />,
    );
    expect(
      document.querySelector("svg.lucide-square-pen"),
    ).not.toBeInTheDocument();

    const terminal = screen.getByRole("button", { name: "terminal.title" });
    const workspace = screen.getByRole("button", {
      name: "files.openWorkspace",
    });
    const phone = screen.getByRole("button", {
      name: "platformAccess.addToPhone",
    });
    expect(screen.getAllByRole("button")).toEqual([
      phone,
      screen.getByRole("button", { name: "chat.newTask" }),
      terminal,
      workspace,
    ]);
    expect(terminal).toHaveAttribute("aria-expanded", "false");
    expect(terminal).toHaveStyle({
      width: "32px",
      height: "32px",
      padding: "0px",
    });
    expect(terminal.querySelector("svg")).toHaveStyle({
      width: "17px",
      height: "17px",
    });
    fireEvent.click(terminal);
    expect(onToggleTerminal).toHaveBeenCalledOnce();
  });

  it("offers normal and Voice Chat from the new-chat split menu", async () => {
    const onCreateVoiceChat = vi.fn();
    renderWithProviders(
      <ChatActionGroup onCreateVoiceChat={onCreateVoiceChat} />,
    );

    expect(
      document.querySelector('[data-icon="SparkVoiceChat01Line"]'),
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "chat.newChatMenu" }));
    fireEvent.click(
      await screen.findByRole("menuitem", {
        name: "realtimeVoice.newChat",
      }),
    );

    expect(onCreateVoiceChat).toHaveBeenCalledOnce();
  });

  it("renders the Session workspace toggle next to essential actions", () => {
    const onToggleWorkspace = vi.fn();
    renderWithProviders(
      <ChatActionGroup onToggleWorkspace={onToggleWorkspace} />,
    );

    const button = document.querySelector(
      'button[aria-label="files.openWorkspace"]',
    ) as HTMLButtonElement | null;
    expect(button).toBeInTheDocument();
    expect(button).toHaveStyle({
      width: "32px",
      height: "32px",
      padding: "0px",
    });
    expect(button?.querySelector("svg")).toHaveAttribute("width", "17");
    expect(button?.querySelector("svg")).toHaveAttribute("height", "17");
    expect(button?.querySelector("svg")).toHaveStyle({
      width: "17px",
      height: "17px",
    });
    button?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(onToggleWorkspace).toHaveBeenCalledOnce();
  });
});
