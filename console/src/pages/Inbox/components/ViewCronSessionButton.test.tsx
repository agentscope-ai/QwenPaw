// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { ViewCronSessionButton } from "./ViewCronSessionButton";
import { InboxExecutionPreview } from "./InboxExecutionPreview";
import { act } from "@testing-library/react";
import type { ReactNode } from "react";
import type { PushMessage } from "../types";

const mocks = vi.hoisted(() => ({
  trace: vi.fn(),
  preview: vi.fn(),
  chats: vi.fn(),
  selectAgent: vi.fn(),
  close: vi.fn(),
  info: vi.fn(),
  error: vi.fn(),
}));
vi.mock("../../../os/OsOverlay", () => ({
  OsDrawer: ({
    children,
    title,
    onClose,
  }: {
    children: ReactNode;
    title: ReactNode;
    onClose(): void;
  }) => (
    <section>
      {title}
      <button onClick={onClose}>关闭轨迹</button>
      {children}
    </section>
  ),
}));
vi.mock(
  "../../../features/conversation/components/InboxExecutionViewer",
  () => ({
    InboxExecutionViewer: ({
      target,
    }: {
      target: { agentId: string; runId: string };
    }) => {
      mocks.preview();
      return <div data-testid="readonly-run">{JSON.stringify(target)}</div>;
    },
  }),
);
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: string) => fallback ?? key,
  }),
}));
vi.mock("../../../api/modules/console", () => ({
  consoleApi: { getInboxTrace: mocks.trace },
}));
vi.mock("../../../api/modules/chat", () => ({
  chatApi: { listChats: mocks.chats },
}));
vi.mock("../../../stores/agentStore", () => ({
  useAgentStore: (
    selector: (state: {
      setSelectedAgent: typeof mocks.selectAgent;
    }) => unknown,
  ) => selector({ setSelectedAgent: mocks.selectAgent }),
}));
vi.mock("antd", async () => ({
  ...(await vi.importActual<object>("antd")),
  message: { info: mocks.info, error: mocks.error },
}));

const item: PushMessage = {
  id: "notification",
  channelType: "skill",
  channelName: "Cron",
  title: "Scheduled task",
  content: "Completed",
  sender: { userId: "user", username: "User" },
  createdAt: new Date(),
  read: true,
  metadata: {
    sourceType: "cron",
    agentId: "other-agent",
    payload: { run_id: "run-1" },
  },
};

it("never offers an agent trace for community metadata", () => {
  render(
    <InboxExecutionPreview
      item={{
        ...item,
        metadata: { ...item.metadata, sourceType: "community" },
      }}
    />,
  );
  expect(screen.queryByRole("button")).toBeNull();
});

it("opens the independent read-only viewer using notification identity and unmounts it on close", async () => {
  const view = render(<InboxExecutionPreview item={item} />);
  expect(screen.queryByTestId("readonly-run")).toBeNull();
  const launcher = screen.getByRole("button", { name: "使用新版查看执行轨迹" });
  expect(launcher).toHaveAttribute("aria-haspopup", "dialog");
  expect(launcher).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(launcher);
  expect(launcher).toHaveAttribute("aria-expanded", "true");
  await act(async () => {
    await vi.dynamicImportSettled();
  });
  expect(await screen.findByTestId("readonly-run")).toHaveTextContent(
    JSON.stringify({
      kind: "inbox-run",
      agentId: "other-agent",
      runId: "run-1",
    }),
  );
  expect(mocks.selectAgent).not.toHaveBeenCalled();
  expect(mocks.trace).not.toHaveBeenCalled();
  const close = screen.getByRole("button", { name: "关闭轨迹" });
  close.focus();
  fireEvent.click(close);
  expect(launcher).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByTestId("readonly-run")).toBeNull();
  expect(
    screen.getByRole("button", { name: "使用新版查看执行轨迹" }),
  ).toHaveFocus();
  view.rerender(
    <InboxExecutionPreview
      item={{ ...item, metadata: { payload: { run_id: "run-1" } } }}
    />,
  );
  expect(
    screen.queryByRole("button", { name: "使用新版查看执行轨迹" }),
  ).toBeNull();
  view.unmount();
});

it("isolates preview render failures and supports retry and close without navigating", async () => {
  mocks.preview.mockImplementation(() => {
    throw new Error("private trace error");
  });
  const view = render(<InboxExecutionPreview item={item} />);
  const open = screen.getByRole("button", { name: "使用新版查看执行轨迹" });
  fireEvent.click(open);
  expect(await screen.findByRole("alert")).not.toHaveTextContent(
    "private trace error",
  );
  expect(open).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "关闭" }));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(open).toHaveFocus();
  fireEvent.click(open);
  await screen.findByRole("alert");
  mocks.preview.mockImplementation(() => undefined);
  const retry = screen.getByRole("button", { name: "重试" });
  retry.focus();
  fireEvent.click(retry);
  expect(await screen.findByTestId("readonly-run")).toHaveTextContent("run-1");
  expect(screen.getByText("只读执行轨迹")).toHaveFocus();
  expect(mocks.selectAgent).not.toHaveBeenCalled();
  expect(mocks.chats).not.toHaveBeenCalled();
  view.unmount();
});

function Location() {
  return <div data-testid="location">{useLocation().pathname}</div>;
}

function mount(value = item, detailSignal = new AbortController().signal) {
  render(
    <MemoryRouter initialEntries={["/inbox"]}>
      <ViewCronSessionButton
        detailSignal={detailSignal}
        item={value}
        onNavigate={mocks.close}
      />
      <Location />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  mocks.trace.mockResolvedValue({
    run_id: "run-1",
    meta: {
      run_session_id: "cron-session",
      target_session_id: "original-session",
      dispatch_channel: "console",
      target_user_id: "user",
    },
  });
  mocks.chats.mockResolvedValue([
    { id: "original-chat", session_id: "original-session" },
    {
      id: "wrong-user",
      session_id: "cron-session",
      channel: "console",
      user_id: "another-user",
    },
    {
      id: "chat/123",
      session_id: "cron-session",
      channel: "console",
      user_id: "user",
    },
  ]);
});

describe("ViewCronSessionButton", () => {
  it.each(["trace", "chats", "failure"])(
    "ignores a late %s response after closing detail",
    async (stage) => {
      const visit = new AbortController();
      let finish!: () => void;
      const pending = new Promise((resolve, reject) => {
        finish = () =>
          stage === "failure"
            ? reject(new Error("offline"))
            : resolve(
                stage === "trace"
                  ? {
                      run_id: "run-1",
                      meta: { run_session_id: "cron-session" },
                    }
                  : [
                      {
                        id: "late",
                        session_id: "cron-session",
                        channel: "console",
                        user_id: "user",
                      },
                    ],
              );
      });
      const api = stage === "chats" ? mocks.chats : mocks.trace;
      api.mockReturnValueOnce(pending);
      mount(item, visit.signal);
      fireEvent.click(screen.getByRole("button"));
      await waitFor(() => expect(api).toHaveBeenCalledOnce());
      expect(mocks.trace).toHaveBeenCalledWith("run-1", {
        agentId: "other-agent",
        signal: visit.signal,
      });
      if (stage === "chats")
        expect(mocks.chats).toHaveBeenCalledWith({
          agentId: "other-agent",
          signal: visit.signal,
        });
      visit.abort();
      await act(async () => finish());
      if (stage === "trace") expect(mocks.chats).not.toHaveBeenCalled();
      expect(mocks.error).not.toHaveBeenCalled();
      expect(mocks.info).not.toHaveBeenCalled();
      expect(mocks.selectAgent).not.toHaveBeenCalled();
      expect(mocks.close).not.toHaveBeenCalled();
      expect(screen.getByTestId("location")).toHaveTextContent("/inbox");
    },
  );

  it.each([
    ["run-2", "other-agent"],
    ["run-1", "wrong-agent"],
  ])(
    "rejects a mismatched trace before resolving a chat (%s, %s)",
    async (runId, agentId) => {
      mocks.trace.mockResolvedValue({
        run_id: runId,
        meta: {
          agent_id: agentId,
          run_session_id: "cron-session",
          target_user_id: "user",
        },
      });
      mount();
      await act(async () => {
        fireEvent.click(screen.getByRole("button"));
      });
      expect(mocks.chats).not.toHaveBeenCalled();
      expect(mocks.selectAgent).not.toHaveBeenCalled();
      expect(mocks.close).not.toHaveBeenCalled();
      expect(mocks.error).toHaveBeenCalledWith("inbox.openSessionFailed");
      expect(screen.getByTestId("location")).toHaveTextContent("/inbox");
    },
  );

  it("opens the execution chat using its Console ID and owning agent", async () => {
    mount();
    fireEvent.click(screen.getByRole("button"));
    await waitFor(() => {
      expect(screen.getByTestId("location").textContent).toBe(
        "/chat/chat%2F123",
      );
    });
    expect(mocks.trace).toHaveBeenCalledWith("run-1", {
      agentId: "other-agent",
      signal: expect.any(AbortSignal),
    });
    expect(mocks.chats).toHaveBeenCalledWith({
      agentId: "other-agent",
      signal: expect.any(AbortSignal),
    });
    expect(mocks.selectAgent).toHaveBeenCalledWith("other-agent");
    expect(mocks.close).toHaveBeenCalledOnce();
  });

  it.each(["", undefined])(
    "resolves an explicit empty cron user but rejects missing ambiguous identity (%s)",
    async (targetUser) => {
      mocks.trace.mockResolvedValue({
        run_id: "run-1",
        meta: {
          run_session_id: "shared-session",
          dispatch_channel: "console",
          target_user_id: targetUser,
        },
      });
      mocks.chats.mockResolvedValue([
        {
          id: "another-user-chat",
          session_id: "shared-session",
          channel: "console",
          user_id: "another-user",
        },
        {
          id: "cron-chat",
          session_id: "shared-session",
          channel: "console",
          user_id: "cron",
        },
      ]);
      mount();
      fireEvent.click(screen.getByRole("button"));
      if (targetUser === "") {
        await waitFor(() =>
          expect(screen.getByTestId("location")).toHaveTextContent(
            "/chat/cron-chat",
          ),
        );
        expect(mocks.selectAgent).toHaveBeenCalledWith("other-agent");
        expect(mocks.close).toHaveBeenCalledOnce();
      } else {
        await waitFor(() =>
          expect(mocks.info).toHaveBeenCalledWith("inbox.sessionAmbiguous"),
        );
        expect(mocks.selectAgent).not.toHaveBeenCalled();
        expect(mocks.close).not.toHaveBeenCalled();
        expect(screen.getByTestId("location")).toHaveTextContent("/inbox");
      }
    },
  );

  it.each([true, false])(
    "keeps an app-owned cron target out of main chat (shared session: %s)",
    async (shared) => {
      const app = {
        id: "app-chat",
        session_id: "cron-session",
        channel: "console",
        user_id: "user",
        meta: { pawapp: { app_id: "reporting" } },
      };
      mocks.chats.mockResolvedValue(
        shared ? [app, { ...app, id: "other-chat", meta: {} }] : [app],
      );
      mount();
      fireEvent.click(screen.getByRole("button"));
      await waitFor(() =>
        expect(mocks.info).toHaveBeenCalledWith(
          shared ? "inbox.sessionAmbiguous" : "inbox.appOwnedSession",
        ),
      );
      expect(mocks.selectAgent).not.toHaveBeenCalled();
      expect(mocks.close).not.toHaveBeenCalled();
      expect(screen.getByTestId("location").textContent).toBe("/inbox");
    },
  );

  it("stays in the inbox when the session has been deleted", async () => {
    mocks.chats.mockResolvedValue([]);
    mount();
    fireEvent.click(screen.getByRole("button"));
    await waitFor(() =>
      expect(mocks.info).toHaveBeenCalledWith("inbox.sessionNotFound"),
    );
    expect(mocks.selectAgent).not.toHaveBeenCalled();
    expect(mocks.close).not.toHaveBeenCalled();
    expect(screen.getByTestId("location").textContent).toBe("/inbox");
  });

  it("reports lookup failures without switching agents", async () => {
    mocks.trace.mockRejectedValue(new Error("offline"));
    mount();
    fireEvent.click(screen.getByRole("button"));
    await waitFor(() =>
      expect(mocks.error).toHaveBeenCalledWith("inbox.openSessionFailed"),
    );
    expect(mocks.selectAgent).not.toHaveBeenCalled();
  });

  it("disables the action when no execution trace exists", () => {
    mount({ ...item, metadata: { sourceType: "cron" } });
    expect((screen.getByRole("button") as HTMLButtonElement).disabled).toBe(
      true,
    );
  });

  it("does not show the action for other inbox sources", () => {
    mount({ ...item, metadata: { sourceType: "heartbeat" } });
    expect(screen.queryByRole("button")).toBeNull();
  });
});
