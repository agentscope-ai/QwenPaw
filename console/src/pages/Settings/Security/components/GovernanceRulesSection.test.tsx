// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { GovernanceRulesSection } from "./GovernanceRulesSection";

const mock = vi.hoisted(() => ({
  get: vi.fn(),
  update: vi.fn(),
  t: (key: string) => key,
  message: { error: vi.fn() },
}));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: mock.t }) }));
vi.mock("@agentscope-ai/design", async () => await vi.importActual("antd"));
vi.mock("../../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: mock.message }),
}));
vi.mock("../../../../api", () => ({
  default: {
    getGovernanceBuiltinRules: mock.get,
    updateGovernanceBuiltinRules: mock.update,
  },
}));

const SUDO = "Bash(sudo *)";
const SSH = "*(**/.ssh/**)";
const DENY = "Bash(evil *)";
const rules = (disabled: string[]) =>
  [SUDO, SSH, DENY].map((match) => ({
    match,
    action: match === DENY ? "deny" : "ask",
    reason: `reason ${match}`,
    enabled: !disabled.includes(match),
    configurable: match !== DENY,
  }));

describe("GovernanceRulesSection", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mock.get.mockResolvedValue(rules([SSH]));
  });

  it("disables a rule while keeping the ones already disabled", async () => {
    mock.update.mockResolvedValue(rules([SUDO, SSH]));
    render(<GovernanceRulesSection />);
    const sudo = await screen.findByRole("switch", { name: SUDO });
    expect(sudo).toBeChecked();

    fireEvent.click(sudo);

    await waitFor(() => expect(sudo).not.toBeChecked());
    expect(mock.update).toHaveBeenCalledWith({
      disabled_builtin_rules: [SUDO, SSH],
    });
  });

  it("enables a disabled rule", async () => {
    mock.update.mockResolvedValue(rules([]));
    render(<GovernanceRulesSection />);
    const ssh = await screen.findByRole("switch", { name: SSH });
    expect(ssh).not.toBeChecked();

    fireEvent.click(ssh);

    await waitFor(() => expect(ssh).toBeChecked());
    expect(mock.update).toHaveBeenCalledWith({ disabled_builtin_rules: [] });
  });

  it("keeps the saved state and reports an error when saving fails", async () => {
    mock.update.mockRejectedValue(new Error("offline"));
    render(<GovernanceRulesSection />);
    const sudo = await screen.findByRole("switch", { name: SUDO });

    fireEvent.click(sudo);

    await waitFor(() =>
      expect(mock.message.error).toHaveBeenCalledWith(
        "security.governanceRules.saveFailed",
      ),
    );
    expect(sudo).toBeChecked();
  });

  it("does not let a hard block be switched off", async () => {
    render(<GovernanceRulesSection />);
    expect(await screen.findByRole("switch", { name: DENY })).toBeDisabled();
  });

  it("offers a retry when loading fails", async () => {
    mock.get.mockRejectedValueOnce(new Error("offline"));
    render(<GovernanceRulesSection />);
    await screen.findByText("security.governanceRules.loadFailed");

    fireEvent.click(screen.getByRole("button", { name: "environments.retry" }));

    expect(await screen.findByRole("switch", { name: SUDO })).toBeChecked();
  });
});
