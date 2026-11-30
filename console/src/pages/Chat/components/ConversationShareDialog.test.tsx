import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiMocks = vi.hoisted(() => ({
  listConversationMembers: vi.fn(),
  listConversationShareCandidates: vi.fn(),
  addConversationViewer: vi.fn(),
  removeConversationViewer: vi.fn(),
}));

vi.mock("../../../api/modules/chat", () => ({ chatApi: apiMocks }));
vi.mock("../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: { success: vi.fn(), error: vi.fn() },
  }),
}));

import ConversationShareDialog from "./ConversationShareDialog";
import { ApiRequestError } from "../../../api/request";
import i18n from "../../../i18n";

describe("ConversationShareDialog", () => {
  beforeEach(async () => {
    await i18n.changeLanguage("zh");
    vi.clearAllMocks();
    apiMocks.listConversationMembers.mockResolvedValue([
      {
        conversation_id: "chat-1",
        user_id: "member-1",
        username: "viewer-user",
        role: "viewer",
        granted_by: "owner-1",
        created_at: "2026-08-29T00:00:00Z",
      },
    ]);
    apiMocks.listConversationShareCandidates.mockResolvedValue([
      {
        user_id: "candidate-1",
        username: "eligible-user",
        platform_role: "member",
      },
    ]);
    apiMocks.addConversationViewer.mockResolvedValue({});
    apiMocks.removeConversationViewer.mockResolvedValue({
      success: true,
      removed: true,
    });
  });

  it("lists current viewers and only Agent-eligible candidates", async () => {
    render(<ConversationShareDialog open chatId="chat-1" onClose={vi.fn()} />);

    expect(await screen.findByText("viewer-user")).toBeInTheDocument();
    expect(apiMocks.listConversationMembers).toHaveBeenCalledWith("chat-1");
    expect(apiMocks.listConversationShareCandidates).toHaveBeenCalledWith(
      "chat-1",
    );
  });

  it("revokes a viewer through the owner-only API", async () => {
    render(<ConversationShareDialog open chatId="chat-1" onClose={vi.fn()} />);

    fireEvent.click(await screen.findByRole("button", { name: "移除" }));

    await waitFor(() =>
      expect(apiMocks.removeConversationViewer).toHaveBeenCalledWith(
        "chat-1",
        "member-1",
      ),
    );
  });

  it("explains the private knowledge restriction and still allows revoking a viewer", async () => {
    apiMocks.listConversationShareCandidates.mockRejectedValueOnce(
      new ApiRequestError(
        "conversation_contains_private_knowledge",
        409,
        "conversation_contains_private_knowledge",
      ),
    );
    render(<ConversationShareDialog open chatId="chat-1" onClose={vi.fn()} />);

    expect(
      await screen.findByText("此会话包含个人知识，无法添加查看者。"),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "添加" }),
    ).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "移除" }));
    await waitFor(() =>
      expect(apiMocks.removeConversationViewer).toHaveBeenCalledWith(
        "chat-1",
        "member-1",
      ),
    );
  });

  it("selects all eligible users and retries only failed grants", async () => {
    apiMocks.listConversationShareCandidates.mockResolvedValue([
      {
        user_id: "candidate-1",
        username: "one",
        display_name: "小一",
        platform_role: "member",
      },
      {
        user_id: "candidate-2",
        username: "two",
        display_name: "小二",
        platform_role: "member",
      },
    ]);
    apiMocks.addConversationViewer
      .mockResolvedValueOnce({})
      .mockRejectedValueOnce(new Error("offline"));
    render(<ConversationShareDialog open chatId="chat-1" onClose={vi.fn()} />);

    fireEvent.click(
      await screen.findByRole("button", { name: "所有可分享用户（2 人）" }),
    );
    expect(screen.getByText("小一")).toBeInTheDocument();
    expect(screen.getByText("小二")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "添加查看者（2）" }));
    expect(
      await screen.findByText("1 人未能添加，成功项已保留"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("小二（two）：请求未完成，请检查网络后重试"),
    ).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "重试 1 人" }));
    await waitFor(() =>
      expect(apiMocks.addConversationViewer).toHaveBeenCalledTimes(3),
    );
    expect(apiMocks.addConversationViewer.mock.calls).toEqual([
      ["chat-1", "candidate-1"],
      ["chat-1", "candidate-2"],
      ["chat-1", "candidate-2"],
    ]);
  });

  it("stops the batch and explains a private source appearing after selection", async () => {
    apiMocks.listConversationShareCandidates.mockResolvedValue([
      { user_id: "candidate-1", username: "one", platform_role: "member" },
      { user_id: "candidate-2", username: "two", platform_role: "member" },
    ]);
    apiMocks.addConversationViewer.mockRejectedValueOnce(
      new ApiRequestError(
        "conversation_contains_private_knowledge",
        409,
        "conversation_contains_private_knowledge",
      ),
    );
    render(<ConversationShareDialog open chatId="chat-1" onClose={vi.fn()} />);
    fireEvent.click(
      await screen.findByRole("button", { name: "所有可分享用户（2 人）" }),
    );
    fireEvent.click(screen.getByRole("button", { name: "添加查看者（2）" }));
    expect(
      await screen.findByText("此会话包含个人知识，无法添加查看者。"),
    ).toBeInTheDocument();
    expect(apiMocks.addConversationViewer).toHaveBeenCalledTimes(1);
    expect(
      screen.queryByRole("button", { name: /添加查看者/ }),
    ).not.toBeInTheDocument();
  });
});
