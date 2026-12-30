import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import i18n from "../../../i18n";
import { ConversationApprovals } from "./ConversationApprovals";
import { approvalTransport } from "../transport/approval";
import type { PendingApproval } from "../../../api/modules/console";
import { conversationActivity } from "../../conversation-host/activityGate";
import { chatExtensions } from "../../../plugins/registry/chatExtensions";
import { hostFetch } from "../../../plugins/hostSdk/fetch";
import * as React from "react";
import * as antd from "antd";
import { DeleteOutlined, ReloadOutlined } from "@ant-design/icons";
import type { ChatApprovalRendererItem } from "../../../plugins/registry/types";

const originalLanguage = i18n.language;
beforeEach(async () => {
  await i18n.changeLanguage("zh");
});
afterEach(async () => {
  vi.restoreAllMocks();
  await i18n.changeLanguage(originalLanguage);
});
const session = {
  agentId: "A",
  chatId: "canonical",
  runtimeSessionId: "runtime",
  userId: "user",
  channel: "console",
};
const approval: PendingApproval = {
  request_id: "request",
  session_id: "child",
  root_session_id: "runtime",
  owner_agent_id: "A",
  agent_id: "child-agent",
  tool_name: "execute",
  severity: "high",
  findings_count: 1,
  findings_summary: "Review target",
  tool_params: { command: "pwd" },
  created_at: Date.now() / 1000,
  timeout_seconds: 300,
  source_type: "tool_guard",
  approval_behavior: "session_rule",
  is_generalized: true,
  exact_target: "pwd",
  similar_target: "pwd *",
};

it("runs the real Computer Use source component through failure, verification and a session decision", async () => {
  const previous = Object.getOwnPropertyDescriptor(window, "QwenPaw");
  const registrations: Array<{ dispose(): void }> = [];
  Object.defineProperty(window, "QwenPaw", {
    configurable: true,
    value: {
      host: {
        React,
        antd,
        antdIcons: { DeleteOutlined, ReloadOutlined },
        fetch: hostFetch,
        getApiUrl: (path: string) => path,
        getApiToken: () => "",
        useLocale: () => "zh",
      },
      chat: {
        approval: {
          render: (
            id: string,
            source: string,
            renderer: ChatApprovalRendererItem["render"],
          ) => {
            const registration = chatExtensions.addApprovalRenderer(
              id,
              source,
              renderer,
            );
            registrations.push(registration);
            return registration;
          },
        },
      },
    },
  });
  let view: ReturnType<typeof render> | undefined;
  const onActivity = vi.fn();
  let finish!: (response: Response) => void;
  const decision = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  const fetch = vi
    .spyOn(globalThis, "fetch")
    .mockRejectedValueOnce(new TypeError("lost"));
  const verify = vi
    .spyOn(approvalTransport, "isPending")
    .mockResolvedValue(true);
  try {
    // Load the actual source while preserving the plugin's separate TS project.
    const pluginModules = import.meta.glob(
      "../../../../../plugins/bundle/computer-use/frontend/src/index.tsx",
    );
    await pluginModules[
      "../../../../../plugins/bundle/computer-use/frontend/src/index.tsx"
    ]();
    view = render(
      <ConversationApprovals
        session={session}
        approvals={[
          {
            ...approval,
            request_id: "real-computer-use",
            approval_behavior: "session_app",
            source_type: "computer_use_app_access",
            tool_params: {
              canonical_app_id: "test.app",
              display_name: "Test Application",
              risk: "high",
            },
          },
          approval,
        ]}
        onActivity={onActivity}
      />,
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "本会话允许此应用" }),
    );
    expect(screen.queryByText(i18n.t("chat.approvals.hintApp"))).toBeNull();
    await screen.findByText(/提交结果不明/);
    expect(onActivity).toHaveBeenLastCalledWith({
      running: false,
      unknown: true,
    });
    expect(fetch).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "核对状态" }));
    await waitFor(() => expect(verify).toHaveBeenCalledTimes(1));
    const retry = await screen.findByRole("button", {
      name: "本会话允许此应用",
    });
    fetch.mockReturnValueOnce(decision);
    fireEvent.click(retry);
    fireEvent.click(screen.getByRole("button", { name: "下一条审批" }));
    expect(retry).not.toBeVisible();
    expect(conversationActivity.tryFreeze(session)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "上一条审批" }));
    expect(retry).toBeVisible();
    expect(retry).toBeDisabled();
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(conversationActivity.tryFreeze(session)).toBeNull();
    const options = fetch.mock.calls[1][1]!;
    expect(String(fetch.mock.calls[1][0])).toContain(
      "/computer-use/session/pending/decision",
    );
    expect(JSON.parse(String(options.body))).toEqual({
      request_id: "real-computer-use",
      session_id: "child",
      decision: "session",
    });
    expect(new Headers(options.headers).get("X-Agent-Id")).toBe("A");
    await act(async () => finish(Response.json({ resolved: true })));
    await screen.findByText("插件已确认处理");
    expect(onActivity).toHaveBeenLastCalledWith({
      running: false,
      unknown: false,
    });
    expect(conversationActivity.getOperations(session)).toEqual([]);
  } finally {
    view?.unmount();
    registrations.forEach((registration) => registration.dispose());
    act(() => antd.message.destroy());
    if (previous) Object.defineProperty(window, "QwenPaw", previous);
    else Reflect.deleteProperty(window, "QwenPaw");
  }
});

it("keeps plugin-specific decision bodies and scopes its host request through the approval gate", async () => {
  let resolve!: (response: Response) => void;
  const pending = new Promise<Response>((done) => {
    resolve = done;
  });
  const fetch = vi.spyOn(globalThis, "fetch").mockReturnValue(pending);
  const registration = chatExtensions.addApprovalRenderer(
    "plugin-probe",
    "plugin-access",
    ({ approval: data, onResolved }) => (
      <button
        type="button"
        onClick={() => {
          void hostFetch("/computer-use/session/pending/decision", {
            method: "POST",
            body: JSON.stringify({
              request_id: data.requestId,
              session_id: data.sessionId,
              decision: "always",
            }),
          }).then(async (response) => {
            if ((await response.json()).resolved) onResolved();
          });
        }}
      >
        始终允许插件应用
      </button>
    ),
  );
  const onActivity = vi.fn();
  const view = render(
    <ConversationApprovals
      session={session}
      approvals={[
        {
          ...approval,
          request_id: "plugin-command",
          source_type: "plugin-access",
        },
      ]}
      onActivity={onActivity}
    />,
  );
  try {
    fireEvent.click(
      await screen.findByRole("button", { name: "始终允许插件应用" }),
    );
    expect(conversationActivity.tryFreeze(session)).toBeNull();
    expect(screen.queryByRole("button", { name: "允许精确目标" })).toBeNull();
    expect(new Headers(fetch.mock.calls[0][1]?.headers).get("X-Agent-Id")).toBe(
      "A",
    );
    expect(JSON.parse(String(fetch.mock.calls[0][1]?.body))).toEqual({
      request_id: "plugin-command",
      session_id: "child",
      decision: "always",
    });
    await act(async () => resolve(Response.json({ resolved: true })));
    await screen.findByText("插件已确认处理");
    expect(onActivity).toHaveBeenLastCalledWith({
      running: false,
      unknown: false,
    });
    expect(conversationActivity.getOperations(session)).toEqual([]);
  } finally {
    view.unmount();
    registration.dispose();
  }
});

it("focuses the requested approval arriving after the link and copies the visible card's details and parameters", async () => {
  const descriptor = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText },
  });
  const onActivity = vi.fn();
  const second = {
    ...approval,
    request_id: "second",
    tool_name: "second-tool",
    findings_summary: "Second findings",
    tool_params: { path: "target" },
  };
  const view = render(
    <ConversationApprovals
      session={session}
      approvals={[approval]}
      focusedRequestId="second"
      focusKey="visit"
      onActivity={onActivity}
    />,
  );
  try {
    view.rerender(
      <ConversationApprovals
        session={session}
        approvals={[approval, second]}
        focusedRequestId="second"
        focusKey="visit"
        onActivity={onActivity}
      />,
    );
    await waitFor(() =>
      expect(document.activeElement).toHaveAttribute(
        "data-approval-id",
        "second",
      ),
    );
    fireEvent.click(screen.getByRole("button", { name: "复制检查详情" }));
    await waitFor(() =>
      expect(writeText).toHaveBeenLastCalledWith("Second findings"),
    );
    const card = screen.getByRole("article", { name: "审批 second-tool" });
    card.querySelector("details")!.open = true;
    fireEvent.click(screen.getByRole("button", { name: "复制调用参数" }));
    await waitFor(() =>
      expect(writeText).toHaveBeenLastCalledWith(
        JSON.stringify({ path: "target" }, null, 2),
      ),
    );
    writeText.mockRejectedValueOnce(new Error("denied"));
    fireEvent.click(screen.getByRole("button", { name: "复制检查详情" }));
    await screen.findByText("复制失败，请选择内容后手动复制");
    await act(async () => {
      await i18n.changeLanguage("en");
    });
    expect(
      screen.getByText("Copy failed. Select the content and copy it manually."),
    ).toBeVisible();
    expect(
      screen.getByRole("article", { name: "Approval second-tool" }),
    ).toBeVisible();
    expect(writeText).toHaveBeenCalledTimes(3);
  } finally {
    view.unmount();
    if (descriptor) Object.defineProperty(navigator, "clipboard", descriptor);
    else Reflect.deleteProperty(navigator, "clipboard");
  }
});

it("keeps keyboard verification available after a failed check without repeating a pending request", async () => {
  let reject!: (error: Error) => void;
  const check = vi
    .spyOn(approvalTransport, "isPending")
    .mockReturnValueOnce(
      new Promise<boolean>((_, fail) => {
        reject = fail;
      }),
    )
    .mockResolvedValue(false);
  const page = (approvals: PendingApproval[]) => (
    <ConversationApprovals
      session={session}
      approvals={approvals}
      onActivity={vi.fn()}
    />
  );
  const view = render(page([approval]));
  view.rerender(page([]));
  const verify = screen.getByRole("button", { name: "核对状态" });
  verify.focus();
  fireEvent.click(verify);
  expect(verify).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(verify);
  expect(check).toHaveBeenCalledTimes(1);
  await act(async () =>
    reject(new Error('状态查询暂时失败 - {"detail":"状态查询暂时失败"}')),
  );
  expect(screen.getByText("状态查询暂时失败")).toBeVisible();
  expect(verify).toHaveFocus();
  expect(screen.getByRole("button", { name: "拒绝本次调用" })).toBeDisabled();
  fireEvent.click(verify);
  expect(
    await screen.findByRole("button", { name: "关闭此审批" }),
  ).toHaveFocus();
  expect(screen.queryByText("状态查询暂时失败")).toBeNull();
});

it("locks a missing request until checked and ignores repeated empty polls during verification", async () => {
  let resolve!: (pending: boolean) => void;
  const check = vi
    .spyOn(approvalTransport, "isPending")
    .mockReturnValueOnce(
      new Promise<boolean>((done) => {
        resolve = done;
      }),
    )
    .mockResolvedValueOnce(false);
  const decide = vi
    .spyOn(approvalTransport, "decide")
    .mockRejectedValue(new Error("unexpected decision"));
  const page = (approvals: PendingApproval[]) => (
    <ConversationApprovals
      session={session}
      approvals={approvals}
      onActivity={vi.fn()}
    />
  );
  const view = render(page([approval]));
  const deny = screen.getByRole("button", { name: "拒绝本次调用" });
  view.rerender(page([]));
  expect(deny).toBeDisabled();
  expect(screen.getByRole("alert")).toHaveTextContent(
    "待审批列表中已找不到此请求",
  );
  fireEvent.click(deny);
  const verify = screen.getByRole("button", { name: "核对状态" });
  fireEvent.click(verify);
  view.rerender(page([]));
  await act(async () => resolve(true));
  expect(deny).toBeEnabled();
  view.rerender(page([approval]));
  view.rerender(page([]));
  expect(deny).toBeDisabled();
  fireEvent.click(verify);
  await screen.findByText("请求已处理或不可用");
  expect(check).toHaveBeenCalledTimes(2);
  expect(decide).not.toHaveBeenCalled();
});

it("shows scope details and keeps an unknown decision visible after polling removes it, then clears it only after checking", async () => {
  const decide = vi
    .spyOn(approvalTransport, "decide")
    .mockRejectedValue(new TypeError("lost"));
  const check = vi
    .spyOn(approvalTransport, "isPending")
    .mockResolvedValue(false);
  const onActivity = vi.fn();
  const view = render(
    <ConversationApprovals
      session={session}
      approvals={[approval]}
      onActivity={onActivity}
    />,
  );
  expect(await screen.findByText(/后端未提供唯一对话/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "允许相似目标" }));
  await screen.findByText(/提交结果不明/);
  expect(decide).toHaveBeenCalledWith(
    {
      agentId: "A",
      rootSessionId: "runtime",
      requestId: "request",
      executorId: approval.agent_id,
      sessionId: approval.session_id,
      toolName: approval.tool_name,
      createdAt: approval.created_at,
    },
    "approve",
    expect.any(AbortSignal),
    "similar",
  );
  expect(onActivity).toHaveBeenLastCalledWith({
    running: false,
    unknown: true,
  });
  view.rerender(
    <ConversationApprovals
      session={session}
      approvals={[]}
      onActivity={onActivity}
    />,
  );
  await act(async () => {
    await i18n.changeLanguage("en");
  });
  expect(
    screen.getByText(
      "Submission result unknown. Check the status first; the decision will not be resent automatically.",
    ),
  ).toBeVisible();
  expect(screen.getByRole("button", { name: "Deny this call" })).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "Allow similar targets" }),
  ).toBeDisabled();
  expect(decide).toHaveBeenCalledTimes(1);
  expect(check).not.toHaveBeenCalled();
  await act(async () => {
    await i18n.changeLanguage("zh");
  });
  expect(screen.getByRole("button", { name: "拒绝本次调用" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "核对状态" }));
  await screen.findByText("请求已处理或不可用");
  expect(check).toHaveBeenCalledTimes(1);
  expect(onActivity).toHaveBeenLastCalledWith({
    running: false,
    unknown: false,
  });
  fireEvent.click(screen.getByRole("button", { name: "关闭此审批" }));
  expect(screen.queryByRole("article")).toBeNull();
  view.unmount();
});

it("filters other roots/owners, updates same-ID details and holds the gate until an unmounted decision settles", async () => {
  let resolve!: (value: { success: boolean; message: string }) => void;
  const pending = new Promise<{ success: boolean; message: string }>((done) => {
    resolve = done;
  });
  const decide = vi.spyOn(approvalTransport, "decide").mockReturnValue(pending);
  const onActivity = vi.fn();
  const view = render(
    <ConversationApprovals
      session={session}
      approvals={[{ ...approval, owner_agent_id: "B" }]}
      onActivity={onActivity}
    />,
  );
  expect(screen.queryByRole("article")).toBeNull();
  view.rerender(
    <ConversationApprovals
      session={session}
      approvals={[approval]}
      onActivity={onActivity}
    />,
  );
  await screen.findByText("Review target");
  view.rerender(
    <ConversationApprovals
      session={session}
      approvals={[{ ...approval, findings_summary: "Updated findings" }]}
      onActivity={onActivity}
    />,
  );
  await screen.findByText("Updated findings");
  fireEvent.click(screen.getByRole("button", { name: "拒绝本次调用" }));
  expect(conversationActivity.tryFreeze(session)).toBeNull();
  expect(onActivity).toHaveBeenLastCalledWith({
    running: true,
    unknown: false,
  });
  const signal = decide.mock.calls[0][2];
  view.unmount();
  expect(signal.aborted).toBe(true);
  expect(conversationActivity.tryFreeze(session)).toBeNull();
  await act(async () => resolve({ success: true, message: "ok" }));
  await waitFor(() =>
    expect(conversationActivity.getOperations(session)).toEqual([]),
  );
});

it("keeps queued requests mounted on collapse, navigates by id and honors a new focus link", async () => {
  const second = {
    ...approval,
    request_id: "second",
    tool_name: "second-tool",
  };
  const props = { session, approvals: [approval, second], onActivity: vi.fn() };
  const view = render(<ConversationApprovals {...props} />);
  const toggle = await screen.findByRole("button", {
    name: "需要审批 · execute",
  });
  const first = screen.getByRole("article", { name: "审批 execute" });
  const details = first.querySelector("details")!;
  details.open = true;
  const panel = screen.getByRole("group", { name: "需要审批 · execute" });
  panel.scrollTop = 200;
  fireEvent.click(toggle);
  fireEvent.click(toggle);
  expect(panel.scrollTop).toBe(0);
  expect(details.open).toBe(true);
  fireEvent.click(toggle);
  expect(first).not.toBeVisible();
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(screen.getByRole("button", { name: "下一条审批" }));
  expect(document.activeElement).toHaveAttribute("data-approval-id", "second");
  expect(first).not.toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "上一条审批" }));
  expect(first).toBeVisible();
  expect(details.open).toBe(true);
  fireEvent.click(toggle);
  view.rerender(
    <ConversationApprovals
      {...props}
      focusedRequestId="second"
      focusKey="inbox"
    />,
  );
  expect(document.activeElement).toHaveAttribute("data-approval-id", "second");
  expect(
    screen.getByRole("article", { name: "审批 second-tool" }),
  ).toBeVisible();
  view.unmount();
});

it("ignores a retired plugin card confirming a later decision after recheck", async () => {
  const fetch = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(async () => Response.json({}));
  vi.spyOn(approvalTransport, "isPending").mockResolvedValue(true);
  let confirm!: () => void;
  const registration = chatExtensions.addApprovalRenderer(
    "late-probe",
    "late-access",
    ({ onResolved }) => {
      confirm = onResolved;
      return <span>审批插件</span>;
    },
  );
  const onActivity = vi.fn();
  const view = render(
    <ConversationApprovals
      session={session}
      approvals={[
        { ...approval, request_id: "late", source_type: "late-access" },
      ]}
      onActivity={onActivity}
    />,
  );
  const send = async () => {
    await hostFetch("/computer-use/session/pending/decision", {
      method: "POST",
      body: JSON.stringify({ request_id: "late", session_id: "child" }),
    });
  };
  try {
    await screen.findByText("审批插件");
    const retired = confirm;
    await act(send);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "核对状态" }));
    });
    await act(send);
    act(retired);
    expect(onActivity).toHaveBeenLastCalledWith({
      running: false,
      unknown: true,
    });
    act(confirm);
    await screen.findByText("插件已确认处理");
    expect(fetch).toHaveBeenCalledTimes(2);
  } finally {
    view.unmount();
    registration.dispose();
  }
});

it("checks the latest approval deadline before a delayed plugin request between timer ticks", async () => {
  const fetch = vi
    .spyOn(globalThis, "fetch")
    .mockResolvedValue(Response.json({ resolved: true }));
  const registration = chatExtensions.addApprovalRenderer(
    "expiry-probe",
    "late-plugin",
    () => <button>plugin probe</button>,
  );
  const start = Date.now();
  const item = {
    ...approval,
    request_id: "late",
    source_type: "late-plugin",
    created_at: start / 1000,
    timeout_seconds: 300,
  };
  const onActivity = vi.fn();
  const page = (timeout_seconds: number) => (
    <ConversationApprovals
      session={session}
      approvals={[{ ...item, timeout_seconds }]}
      onActivity={onActivity}
    />
  );
  const view = render(page(300));
  try {
    await screen.findByText("plugin probe");
    view.rerender(page(5));
    vi.spyOn(Date, "now").mockReturnValue(start + 5001);
    await expect(
      hostFetch("/computer-use/session/pending/decision", {
        method: "POST",
        body: JSON.stringify({
          request_id: item.request_id,
          session_id: item.session_id,
          decision: "always",
        }),
      }),
    ).rejects.toThrow();
    expect(fetch).not.toHaveBeenCalled();
    expect(conversationActivity.getOperations(session)).toEqual([]);
    expect(onActivity).not.toHaveBeenCalledWith(
      expect.objectContaining({ unknown: true }),
    );
  } finally {
    view.unmount();
    registration.dispose();
  }
});

it.each(
  [
    [{ ...approval, owner_agent_id: "other" }, approval],
    [approval, { ...approval, root_session_id: "other" }],
    [{ ...approval, agent_id: "other" }],
    [{ ...approval, session_id: "other" }],
    [{ ...approval, tool_name: "other" }],
    [{ ...approval, created_at: approval.created_at + 1 }],
  ].map((rows) => ({ rows })),
)("requires verification after a conflicting poll %#", async ({ rows }) => {
  const decide = vi
    .spyOn(approvalTransport, "decide")
    .mockResolvedValue({ success: true, message: "ok" });
  vi.spyOn(approvalTransport, "isPending").mockResolvedValue(true);
  const page = (approvals: PendingApproval[]) => (
    <ConversationApprovals
      session={session}
      approvals={approvals}
      onActivity={vi.fn()}
    />
  );
  const view = render(page([approval]));
  const deny = screen.getByRole("button", { name: "拒绝本次调用" });
  view.rerender(page(rows));
  expect(deny).toBeDisabled();
  expect(screen.getByRole("alert")).toHaveTextContent("审批请求归属冲突");
  view.rerender(page([approval]));
  expect(deny).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "核对状态" }));
  await waitFor(() => expect(deny).toBeEnabled());
  expect(decide).not.toHaveBeenCalled();
});

it.each(["retired", "replacement", "disposed"] as const)(
  "scopes a plugin decision to its renderer registration (%s)",
  async (phase) => {
    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async () => Response.json({}));
    const source = "registration-test";
    const requestId = "registration-" + phase;
    const send = async () => {
      await hostFetch("/computer-use/session/pending/decision", {
        method: "POST",
        body: JSON.stringify({ request_id: requestId, session_id: "child" }),
      });
    };
    let confirm!: () => void;
    const renderer: ChatApprovalRendererItem["render"] = ({ onResolved }) => {
      confirm = onResolved;
      return <span>审批插件</span>;
    };
    const register = () =>
      chatExtensions.addApprovalRenderer("approval-probe", source, renderer);
    const first = register();
    const onActivity = vi.fn();
    const view = render(
      <ConversationApprovals
        session={session}
        approvals={[
          { ...approval, request_id: requestId, source_type: source },
        ]}
        onActivity={onActivity}
      />,
    );
    try {
      await screen.findByText("审批插件");
      const retired = confirm;
      if (phase === "disposed") {
        let result!: Promise<void>;
        act(() => {
          first.dispose();
          result = send();
        });
        await expect(result).rejects.toThrow();
        expect(fetch).not.toHaveBeenCalled();
        expect(conversationActivity.getOperations(session)).toEqual([]);
        return;
      }
      if (phase === "replacement") await act(send);
      act(() => {
        first.dispose();
        register();
      });
      if (phase === "retired") await act(send);
      act(phase === "retired" ? retired : confirm);
      expect(onActivity).toHaveBeenLastCalledWith({
        running: false,
        unknown: true,
      });
      expect(screen.queryByText("插件已确认处理")).toBeNull();
      expect(fetch).toHaveBeenCalledOnce();
      if (phase === "retired") {
        act(confirm);
        await screen.findByText("插件已确认处理");
      }
    } finally {
      view.unmount();
      chatExtensions.disposeAll("approval-probe");
    }
  },
);

it.each([false, true])(
  "preserves typing focus when a linked approval arrives late (queue mounted: %s)",
  (mounted) => {
    const second = {
      ...approval,
      request_id: "second",
      tool_name: "second-tool",
    };
    const onActivity = vi.fn();
    const page = (approvals: PendingApproval[]) => (
      <>
        <ConversationApprovals
          session={session}
          approvals={approvals}
          focusedRequestId="second"
          focusKey="visit"
          onActivity={onActivity}
        />
        <textarea aria-label="草稿" defaultValue="正在输入" />
      </>
    );
    const view = render(page(mounted ? [approval] : []));
    const editor = screen.getByRole("textbox") as HTMLTextAreaElement;
    editor.focus();
    editor.setSelectionRange(1, 3);
    view.rerender(page([approval, second]));
    expect(
      screen.getByRole("article", { name: "审批 second-tool" }),
    ).toBeVisible();
    expect(editor).toHaveFocus();
    expect([editor.selectionStart, editor.selectionEnd]).toEqual([1, 3]);
    const previous = screen.getByRole("button", { name: "上一条审批" });
    previous.focus();
    fireEvent.click(previous);
    expect(document.activeElement).toHaveAttribute(
      "data-approval-id",
      approval.request_id,
    );
    view.unmount();
  },
);

it("isolates a late plugin response when a different chat reuses the runtime and approval ids", async () => {
  let finish!: (response: Response) => void;
  const first = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  const fetch = vi
    .spyOn(globalThis, "fetch")
    .mockReturnValueOnce(first)
    .mockResolvedValue(Response.json({}));
  const onActivity = vi.fn();
  let confirm!: () => void;
  const registration = chatExtensions.addApprovalRenderer(
    "switch-probe",
    "switch-access",
    ({ onResolved }) => {
      confirm = onResolved;
      return <span>审批插件</span>;
    },
  );
  const other = { ...session, chatId: "second-chat" };
  const page = (scope: typeof session) => (
    <ConversationApprovals
      key={JSON.stringify([scope.agentId, scope.chatId])}
      session={scope}
      approvals={[
        { ...approval, request_id: "reused", source_type: "switch-access" },
      ]}
      onActivity={onActivity}
    />
  );
  const send = () =>
    hostFetch("/computer-use/session/pending/decision", {
      method: "POST",
      body: JSON.stringify({ request_id: "reused", session_id: "child" }),
    });
  const view = render(page(session));
  try {
    await screen.findByText("审批插件");
    const retired = confirm;
    let previous!: Promise<Response>;
    act(() => {
      previous = send();
    });
    const signal = fetch.mock.calls[0][1]?.signal;
    expect(signal?.aborted).toBe(false);
    view.rerender(page(other));
    expect(signal?.aborted).toBe(true);
    expect(conversationActivity.tryFreeze(session)).toBeNull();
    await act(async () => {
      await send();
    });
    await act(async () => {
      finish(Response.json({}));
      await previous;
      retired();
    });
    expect(conversationActivity.getOperations(session)).toEqual([]);
    expect(screen.queryByText("插件已确认处理")).toBeNull();
    expect(onActivity).toHaveBeenLastCalledWith({
      running: false,
      unknown: true,
    });
    act(confirm);
    await screen.findByText("插件已确认处理");
    expect(fetch).toHaveBeenCalledTimes(2);
  } finally {
    view.unmount();
    registration.dispose();
  }
});
