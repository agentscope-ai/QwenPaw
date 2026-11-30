import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders } from "@/test/common_setup";
import { agentsApi } from "@/api/modules/agents";
import { AgentMembersModal } from "./AgentMembersModal";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("@/api/modules/agents", () => ({
  agentsApi: {
    listMembers: vi.fn(),
    listShareableUsers: vi.fn(),
    grantMember: vi.fn(),
    revokeMember: vi.fn(),
    transferOwner: vi.fn(),
  },
}));

describe("AgentMembersModal", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(agentsApi.listMembers).mockResolvedValue([
      { user_id: "u1", username: "alice", role: "collaborator" },
    ]);
    vi.mocked(agentsApi.listShareableUsers).mockResolvedValue([
      { id: "u2", username: "bob", platform_role: "member" },
    ]);
    vi.mocked(agentsApi.grantMember).mockResolvedValue({ success: true });
  });

  it("loads members and allows the owner to grant a run-only role", async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <AgentMembersModal
        open
        agentId="a1"
        onClose={vi.fn()}
        onChanged={vi.fn()}
      />,
    );

    expect(await screen.findByText("alice")).toBeInTheDocument();
    await user.click(
      screen.getByRole("combobox", { name: "agent.memberUser" }),
    );
    await user.click(await screen.findByText("bob"));
    await user.click(screen.getByRole("button", { name: /agent.addMember/ }));

    await waitFor(() => {
      expect(agentsApi.grantMember).toHaveBeenCalledWith("a1", "u2", "user");
    });
  });

  it("shares to the current users with nickname chips and retries only failures", async () => {
    const user = userEvent.setup();
    vi.mocked(agentsApi.listShareableUsers).mockResolvedValue([
      { id: "u1", username: "alice", platform_role: "member" },
      {
        id: "u2",
        username: "bob",
        display_name: "小博",
        platform_role: "member",
      },
      {
        id: "u3",
        username: "carol",
        display_name: "小卡",
        platform_role: "member",
      },
    ]);
    vi.mocked(agentsApi.grantMember)
      .mockResolvedValueOnce({ success: true })
      .mockRejectedValueOnce(new Error("offline"));
    renderWithProviders(
      <AgentMembersModal
        open
        agentId="a1"
        onClose={vi.fn()}
        onChanged={vi.fn()}
      />,
    );

    await user.click(
      await screen.findByRole("button", { name: "所有可分享用户（2 人）" }),
    );
    expect(screen.getByText("小博")).toBeInTheDocument();
    expect(screen.getByText("小卡")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /agent.addMember/ }));
    expect(
      await screen.findByText("1 人未能授权，成功项已保留"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("小卡（carol）：请求未完成，请检查网络后重试"),
    ).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "重试 1 人" }));

    await waitFor(() => expect(agentsApi.grantMember).toHaveBeenCalledTimes(3));
    expect(vi.mocked(agentsApi.grantMember).mock.calls).toEqual([
      ["a1", "u2", "user"],
      ["a1", "u3", "user"],
      ["a1", "u3", "user"],
    ]);
  });
});
