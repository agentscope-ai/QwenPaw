import { useUploadLimitStore } from "../../stores/uploadLimitStore";
import { composer } from "../../plugins/hostSdk/composer";
import { useTerminalSurfaceStore } from "../../stores/terminalSurfaceStore";
import { useTerminalEnabled } from "../../features/terminal/useTerminalEnabled";
vi.mock("../../features/terminal/useTerminalEnabled", () => ({
  useTerminalEnabled: vi.fn(() => ({
    enabled: false,
    confirmed: false,
    reason: "unavailable",
  })),
}));
import type { SteerTransport } from "../../features/conversation/transport/steer";
import { approvalTransport } from "../../features/conversation/transport/approval";
import {
  lazy,
  StrictMode,
  useContext,
  type ComponentProps,
  type ComponentType,
  type ReactNode,
} from "react";
import {
  ToolCallControlContext,
  type ToolCallControlOwner,
} from "../../components/Chat/ToolCards/shared/ToolCallControlContext";
import type TerminalDock from "../../features/terminal/TerminalDock";
import { terminalGroup } from "../../features/terminal/terminalIdentity";
const terminalScopes = vi.hoisted(() => vi.fn());
vi.mock("../../features/terminal/TerminalDock", () => ({
  default: ({
    children,
    scope,
    open,
    setOpen,
  }: ComponentProps<typeof TerminalDock>) => {
    terminalScopes(scope);
    return (
      <div>
        {children}
        {open && (
          <section aria-label="Terminal probe">
            <output>{JSON.stringify(scope)}</output>
            <button onClick={() => setOpen(false)}>Close terminal probe</button>
          </section>
        )}
      </div>
    );
  },
}));
import type FilesDrawer from "../../features/files-workspace/FilesDrawer";
import { ConfigProvider } from "antd";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { useConversationRoute } from "../../features/conversation-host/useConversationRoute";
import { getSessionIdFromPath } from "../../utils/sessionRoute";
import { ConversationVersionHost } from "../../features/conversation-host/ConversationVersionHost";
import { chatExtensions } from "../../plugins/registry/chatExtensions";
import { submitChat } from "../../plugins/hostSdk/chatSubmit";
import { conversationActivity } from "../../features/conversation-host/activityGate";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import {
  afterAll,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import i18n from "../../i18n";
import ChatNext from "./index";
vi.mock("../../features/files-workspace/FilesDrawer", () => ({
  default: ({
    scope,
    onMention,
    state,
    dispatch,
  }: ComponentProps<typeof FilesDrawer>) => (
    <section aria-label="Workspace probe">
      <output>{JSON.stringify(scope)}</output>
      <button
        onClick={() =>
          onMention?.({ source: "workspace", path: "/project/sample.ts" })
        }
      >
        Reference sample
      </button>
      <button
        onClick={() => {
          dispatch({ type: "CLOSE" });
          requestAnimationFrame(() => state.trigger?.focus());
        }}
      >
        Close workspace probe
      </button>
    </section>
  ),
}));
import { createConversationRuntime } from "../../features/conversation/runtime/conversation";
import type {
  ConversationSession,
  ExecutionTransport,
} from "../../features/conversation/transport/execution";
import { submitForComposer } from "../../features/conversation/runtime/submissionReceipt";
import { createConversationDraft } from "../../features/conversation/runtime/creation";
import { createConversationActivation } from "../../features/conversation/runtime/activation";
import { useAgentStore } from "../../stores/agentStore";
import { useMessageQueueStore } from "../../stores/messageQueueStore";
import { chatApi } from "../../api/modules/chat";
import { getApiUrl } from "../../api/config";
import { notifyProjectDirectoryChanged } from "../../features/project-directory/projectDirectoryChangeEvent";
import {
  CHAT_WIDE_MODE_CHANGE_EVENT,
  setChatWideModePreference,
} from "../../utils/chatLayoutPreference";
import type { ChatSpec, Message } from "../../api/types/chat";

const commandCatalog = vi.hoisted(() => ({
  failed: false,
  retrying: false,
  retry: vi.fn(),
}));
const loopModes = vi.hoisted(() => [
  {
    id: "goal",
    name: "Goal",
    slash_command: "goal",
    description: "goal",
    source: "plugin",
  },
]);

vi.mock(
  "../../features/conversation/components/composer/ConversationSettings",
  () => ({
    ConversationSettings: ({ usage }: { usage: ReactNode }) => usage,
  }),
);
vi.mock("../../features/conversation/runtime/submissionSettings", () => ({
  captureSubmissionPreparation: () => ({
    prepare: async ({ payload }: { payload: Record<string, unknown> }) =>
      payload,
    settle: () => {},
  }),
}));
vi.mock("../../features/conversation/hooks/useCommandTrigger", () => ({
  useCommandTrigger: () => ({
    trigger: {
      id: "test-commands",
      trigger: "/",
      position: "start",
      search: async () => [],
    },
    ...commandCatalog,
    modes: loopModes,
  }),
}));
// Lexical measures the caret when focus returns from a toolbar action.
const needsRangeRect = !Range.prototype.getBoundingClientRect;
beforeAll(() => {
  if (needsRangeRect)
    Object.defineProperty(Range.prototype, "getBoundingClientRect", {
      configurable: true,
      value: () => new DOMRect(),
    });
});
afterAll(() => {
  if (needsRangeRect)
    Reflect.deleteProperty(Range.prototype, "getBoundingClientRect");
});

beforeEach(() =>
  useAgentStore.setState({
    agents: [
      {
        id: "A",
        name: "A",
        backend: "qwenpaw",
        description: "",
        enabled: true,
        workspace_dir: "",
      },
    ],
  }),
);

const session: ConversationSession = {
  agentId: "A",
  chatId: "chat",
  runtimeSessionId: "runtime",
  userId: "user",
  channel: "console",
};
function compactTools(container: HTMLElement) {
  // jsdom has no container query layout. Expose the narrow header trigger.
  const trigger = within(container).getByLabelText(
    i18n.t("chat.conversationTools"),
    { selector: "button" },
  );
  trigger.style.display = "inline-flex";
  return trigger;
}
function setup(messages: Message[] = []) {
  let source!: ReadableStreamDefaultController<Uint8Array>;
  const response = new Response(
    new ReadableStream<Uint8Array>({
      start(controller) {
        source = controller;
      },
    }),
  );
  const transport: ExecutionTransport = {
    send: vi.fn().mockResolvedValue(response),
    resume: vi.fn().mockResolvedValue(new Response()),
    stop: vi.fn().mockResolvedValue({ stopped: true }),
    status: vi.fn().mockResolvedValue({ status: "idle" }),
  };
  const steer = {
    status: vi.fn<SteerTransport["status"]>().mockResolvedValue({
      scope: "steer-scope",
      turn_id: null,
      can_steer: false,
      needs_sync: false,
      receipts: [],
    }),
    submit: vi
      .fn<SteerTransport["submit"]>()
      .mockImplementation(async (_scope, input) => ({
        ...input,
        user_message_id: "steered-user",
        append_seq: 1,
        revision: 1,
        status: "accepted",
      })),
  };
  const factory = (target: ConversationSession) =>
    createConversationRuntime(target, {
      steer,
      history: {
        readPage: vi.fn().mockResolvedValue({ messages, has_more: false }),
      },
      execution: transport,
    });
  return { factory, transport, source, steer };
}

async function renderWithComposer(node: ReactNode) {
  const view = render(node);
  await act(async () => {
    await vi.dynamicImportSettled();
  });
  // ActiveConversation starts its own lazy import when React commits the
  // outer boundary. Join that module before timing the visible editor.
  await act(async () => {
    await import(
      "../../features/conversation/components/composer/ConversationComposer"
    );
  });
  await screen.findByRole("textbox");
  return view;
}

describe("independent next chat page", () => {
  it("shows file and command hints, keeps recall scoped and respects plugin placeholders", async () => {
    const { factory } = setup();
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "new", agentId: "A", draftId: "hints" }}
        createRuntime={factory}
      />,
    );
    try {
      const draft = i18n.t("chat.composer.draftHint");
      expect(draft).toContain("@");
      expect(draft).toContain("/");
      expect(draft).not.toContain("↑↓");
      expect(screen.getByRole("textbox")).toHaveAccessibleName(draft);
      view.rerender(
        <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
      );
      const history = i18n.t("chat.composer.historyHint");
      expect(history).toContain("↑↓");
      const input = await screen.findByRole("textbox", { name: history });
      act(() => {
        chatExtensions.setScalar(
          "hint-test",
          "sender.placeholder",
          "Ask about this report",
        );
      });
      expect(input).toHaveAccessibleName("Ask about this report");
      act(() => chatExtensions.disposeAll("hint-test"));
      expect(input).toHaveAccessibleName(history);
    } finally {
      view.unmount();
      chatExtensions.disposeAll("hint-test");
    }
  });

  it("provides the current tool owner to expanded plugin cards and invalidates it on conversation change", async () => {
    let owner: ToolCallControlOwner | null | undefined;
    function ToolProbe() {
      owner = useContext(ToolCallControlContext);
      return <span>Tool owner: {owner?.runtimeSessionId}</span>;
    }
    const registration = chatExtensions.addToolRender(
      "owner-probe",
      "lookup",
      ToolProbe,
    );
    const { factory, transport } = setup([
      {
        id: "tool-message",
        role: "assistant",
        type: "function_call",
        content: [
          {
            type: "data",
            data: { call_id: "owned", name: "lookup", arguments: {} },
          },
        ],
      },
    ]);
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    const expand = async () => {
      const details = view.container.querySelector<HTMLDetailsElement>(
        "details[data-turn-process]",
      )!;
      expect(details).not.toBeNull();
      details.open = true;
      fireEvent(details, new Event("toggle"));
      const tool = details.querySelector("details")!;
      tool.open = true;
      fireEvent(tool, new Event("toggle"));
      await act(async () => {});
    };
    try {
      expect(owner).toBeUndefined();
      await expand();
      await screen.findByText("Tool owner: runtime");
      const previous = owner!;
      await expect(
        previous.api.getInfo("other-runtime", "owned"),
      ).rejects.toThrow("does not belong");
      view.rerender(
        <ChatNext
          target={{
            kind: "chat",
            session: {
              ...session,
              chatId: "other-chat",
              runtimeSessionId: "other-runtime",
            },
          }}
          createRuntime={factory}
        />,
      );
      await waitFor(() =>
        expect(screen.queryByText("Tool owner: runtime")).toBeNull(),
      );
      await expect(
        previous.api.cancel("runtime", "owned"),
      ).rejects.toMatchObject({ name: "AbortError" });
      await expand();
      await screen.findByText("Tool owner: other-runtime");
      expect(owner).not.toBe(previous);
      view.unmount();
      await expect(owner!.api.getOffloadPolicy()).rejects.toMatchObject({
        name: "AbortError",
      });
      expect(transport.stop).not.toHaveBeenCalled();
    } finally {
      view.unmount();
      registration.dispose();
    }
  });
  it("quotes only assistant text into the existing draft and dismisses selection on conversation changes", async () => {
    const rect = Object.getOwnPropertyDescriptor(
      Range.prototype,
      "getBoundingClientRect",
    );
    Object.defineProperty(Range.prototype, "getBoundingClientRect", {
      configurable: true,
      value: () => new DOMRect(40, 100, 120, 20),
    });
    const { factory, transport } = setup([
      { id: "user-quote", role: "user", content: "User excluded" },
      { id: "assistant-quote", role: "assistant", content: "Selected answer" },
      { id: "system-quote", role: "system", content: "System excluded" },
    ]);
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    const select = async (text: string) => {
      await act(async () => {
        const range = document.createRange();
        range.selectNodeContents(screen.getByText(text));
        const selection = window.getSelection()!;
        selection.removeAllRanges();
        selection.addRange(range);
        document.dispatchEvent(new Event("selectionchange"));
      });
    };
    try {
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "Existing draft" } });
      await waitFor(() =>
        expect(composer.read()).toMatchObject({
          agentId: session.agentId,
          chatId: session.chatId,
          sessionId: session.runtimeSessionId,
          text: "Existing draft",
        }),
      );
      for (const text of ["User excluded", "System excluded"]) {
        await select(text);
        expect(
          screen.queryByRole("button", { name: /Quote to follow-up|引用追问/ }),
        ).toBeNull();
      }
      await select("Selected answer");
      fireEvent.click(
        screen.getByRole("button", { name: /Quote to follow-up|引用追问/ }),
      );
      await waitFor(() =>
        expect(input).toHaveValue("Existing draft\n\n> Selected answer\n\n"),
      );
      expect(transport.send).not.toHaveBeenCalled();
      await select("Selected answer");
      // Let the previous quote's deferred focus run before the shortcut.
      await act(async () => {
        await new Promise<void>((resolve) =>
          requestAnimationFrame(() => resolve()),
        );
      });
      expect(window.getSelection()?.toString()).toBe("Selected answer");
      fireEvent.keyDown(document, {
        key: "q",
        code: "KeyQ",
        altKey: true,
        shiftKey: true,
      });
      await waitFor(() =>
        expect(input).toHaveValue(
          "Existing draft\n\n> Selected answer\n\n> Selected answer\n\n",
        ),
      );
      await select("Selected answer");
      view.rerender(
        <ChatNext
          target={{ kind: "chat", session: { ...session, chatId: "other" } }}
          createRuntime={factory}
        />,
      );
      expect(
        screen.queryByRole("button", { name: /Quote to follow-up|引用追问/ }),
      ).toBeNull();
      expect(transport.send).not.toHaveBeenCalled();
    } finally {
      window.getSelection()?.removeAllRanges();
      view.unmount();
      if (rect)
        Object.defineProperty(Range.prototype, "getBoundingClientRect", rect);
      else Reflect.deleteProperty(Range.prototype, "getBoundingClientRect");
    }
  });

  it("honors the saved wide layout and live setting changes without remounting history or the composer", async () => {
    setChatWideModePreference(true);
    const { factory } = setup([
      { id: "history-wide", role: "assistant", content: "Preserved history" },
    ]);
    const view = await renderWithComposer(
      <main id="main-content">
        <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />
      </main>,
    );
    try {
      const history = await screen.findByText("Preserved history");
      expect(screen.getByRole("main")).toHaveAttribute("id", "main-content");
      const editor = screen.getByRole("textbox");
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "Keep this draft" } });
      await waitFor(() => expect(editor).toHaveTextContent("Keep this draft"));
      const page = history.closest("[data-wide]");
      expect(page).toHaveAttribute("data-wide", "true");
      act(() => setChatWideModePreference(false));
      expect(page).toHaveAttribute("data-wide", "false");
      expect(screen.getByText("Preserved history")).toBe(history);
      expect(screen.getByRole("textbox")).toBe(editor);
      expect(input).toHaveValue("Keep this draft");
      act(() => setChatWideModePreference(true));
      expect(page).toHaveAttribute("data-wide", "true");
      expect(input).toHaveValue("Keep this draft");
    } finally {
      view.unmount();
      setChatWideModePreference(false);
    }
  });
  it("keeps linked draft text in the real editor after URL acknowledgement without starting execution", async () => {
    const initialText = "Linked question\nSecond line";
    const onInitialTextAccepted = vi.fn();
    const factory = vi.fn(createConversationRuntime);
    const target = {
      kind: "new" as const,
      agentId: "A",
      draftId: "linked-draft",
    };
    const view = await renderWithComposer(
      <ChatNext
        target={target}
        initialText={initialText}
        onInitialTextAccepted={onInitialTextAccepted}
        createRuntime={factory}
      />,
    );
    try {
      const input = view.container.querySelector("textarea")!;
      await waitFor(() => expect(input).toHaveValue(initialText));
      expect(onInitialTextAccepted).toHaveBeenCalledTimes(1);
      expect(factory).not.toHaveBeenCalled();
      view.rerender(
        <ChatNext
          target={target}
          onInitialTextAccepted={onInitialTextAccepted}
          createRuntime={factory}
        />,
      );
      expect(view.container.querySelector("textarea")).toBe(input);
      expect(input).toHaveValue(initialText);
    } finally {
      view.unmount();
    }
  });
  it("ignores empty nested SDK attachment lists before checking status or sending", async () => {
    const { factory, transport } = setup();
    const registration = chatExtensions.setScalar(
      "empty",
      "welcome.render",
      ({ onSubmit }) => (
        <button onClick={() => onSubmit({ query: " ", fileList: [[]] })}>
          Empty plugin
        </button>
      ),
    );
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    try {
      const trigger = await screen.findByRole("button", {
        name: "Empty plugin",
      });
      vi.mocked(transport.status).mockClear();
      await act(async () => fireEvent.click(trigger));
      expect(transport.status).not.toHaveBeenCalled();
      expect(transport.send).not.toHaveBeenCalled();
    } finally {
      view.unmount();
      registration.dispose();
    }
  });

  it("disables card input after an unconfirmed plugin submission and does not reimport files", async () => {
    const { factory, transport } = setup([
      { id: "question", role: "user", content: "source" },
    ]);
    vi.mocked(transport.send).mockRejectedValue(new TypeError("lost headers"));
    let saved: (() => void) | undefined;
    const registration = chatExtensions.addCard(
      "input",
      "AgentScopeRuntimeRequestCard",
      ({ context }) => {
        const { onInput } = context as {
          onInput: {
            disabled: boolean;
            onSubmit?: (data: { query: string; fileList: unknown[] }) => void;
          };
        };
        const trigger = () =>
          onInput.onSubmit?.({
            query: "plugin",
            fileList: [{ name: "plugin.txt", response: { url: "stored" } }],
          });
        if (!onInput.disabled && !saved) saved = trigger;
        return (
          <button disabled={onInput.disabled} onClick={trigger}>
            Plugin attachment
          </button>
        );
      },
    );
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    try {
      const button = (
        await screen.findAllByRole("button", { name: "Plugin attachment" })
      )[0];
      await waitFor(() => expect(button).toBeEnabled());
      await act(async () => fireEvent.click(button));
      expect(transport.send).toHaveBeenCalledOnce();
      await act(async () => saved?.());
      expect(screen.queryByTitle("plugin.txt")).toBeNull();
      expect(
        screen
          .getAllByRole("button", { name: "Plugin attachment" })
          .every((item) => item.hasAttribute("disabled")),
      ).toBe(true);
      expect(transport.send).toHaveBeenCalledOnce();
    } finally {
      view.unmount();
      registration.dispose();
    }
  });
  it("retries a plugin attachment after a failed status check without consuming user files or leaving a duplicate", async () => {
    const { factory, transport } = setup();
    const upload = vi
      .spyOn(chatApi, "uploadFile")
      .mockResolvedValue({ url: "stored-note", file_name: "note.txt" });
    const registration = chatExtensions.setScalar(
      "retry",
      "welcome.render",
      ({ onSubmit }) => (
        <button
          onClick={() =>
            onSubmit({
              query: "Plugin input",
              fileList: [
                {
                  name: "report.txt",
                  type: "text/plain",
                  status: "done",
                  response: { url: "stored-report" },
                },
              ],
            })
          }
        >
          Submit report
        </button>
      ),
    );
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    try {
      const button = await screen.findByRole("button", {
        name: "Submit report",
      });
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "My draft" } });
      fireEvent.change(screen.getByLabelText(/添加附件|add attachment/i), {
        target: { files: [new File(["a"], "note.txt")] },
      });
      await screen.findByText(i18n.t("chat.attachments.status.ready"));
      vi.mocked(transport.status).mockRejectedValueOnce(new Error("offline"));
      await act(async () => fireEvent.click(button));
      expect(transport.send).not.toHaveBeenCalled();
      expect(
        screen.queryByText(i18n.t("chat.pluginSubmission.notReady")),
      ).toBeNull();
      expect(
        screen.getByText(i18n.t("chat.executionIssue.status")),
      ).toHaveAttribute("role", "alert");
      expect(screen.getAllByTitle("report.txt")).toHaveLength(1);
      await act(async () => fireEvent.click(button));
      await waitFor(() => expect(transport.send).toHaveBeenCalledOnce());
      expect(vi.mocked(transport.send).mock.calls[0][1].input).toEqual([
        expect.objectContaining({
          role: "user",
          content: [
            { type: "text", text: "Plugin input" },
            {
              type: "file",
              file_name: "report.txt",
              file_url: "stored-report",
            },
          ],
        }),
      ]);
      expect(screen.queryByTitle("report.txt")).toBeNull();
      expect(screen.getByTitle("note.txt")).toBeVisible();
      expect(input).toHaveValue("My draft");
      expect(upload).toHaveBeenCalledOnce();
    } finally {
      view.unmount();
      registration.dispose();
      upload.mockRestore();
    }
  });
  it("reports the plugin attachment rejection once without telling users to reopen the current chat", async () => {
    const originalLanguage = i18n.language;
    const { factory, transport } = setup();
    vi.mocked(transport.send).mockResolvedValueOnce(
      new Response(null, { status: 400 }),
    );
    const registration = chatExtensions.setScalar(
      "preview-rejection",
      "welcome.render",
      ({ onSubmit }) => (
        <button
          onClick={() =>
            onSubmit({
              query: "plugin input",
              fileList: [
                {
                  name: "report.txt",
                  status: "done",
                  response: { url: "stored-report" },
                },
              ],
            })
          }
        >
          Submit attachment
        </button>
      ),
    );
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    try {
      fireEvent.click(
        await screen.findByRole("button", { name: "Submit attachment" }),
      );
      await screen.findByText(/Chat request failed.*400/);
      expect(
        screen.queryByText(i18n.t("chat.pluginSubmission.notReady")),
      ).toBeNull();
      expect(screen.getByText(/Chat request failed.*400/)).toHaveAttribute(
        "role",
        "alert",
      );
      expect(screen.queryByText("plugin input")).toBeNull();
      expect(
        screen.getByRole("button", { name: "Submit attachment" }),
      ).toBeVisible();
      expect(screen.getByTitle("report.txt")).toBeVisible();
      await act(async () => {
        await i18n.changeLanguage("zh");
      });
      expect(screen.getByText("对话请求失败（HTTP 400）。")).toHaveAttribute(
        "role",
        "alert",
      );
      expect(transport.send).toHaveBeenCalledOnce();
    } finally {
      view.unmount();
      registration.dispose();
      await i18n.changeLanguage(originalLanguage);
    }
  });
  it.each(["welcome", "card"] as const)(
    "submits %s plugin files through the owned attachment and execution flow",
    async (surface) => {
      const payload = {
        query: "Read this report",
        fileList: [
          {
            name: "report.txt",
            status: "done",
            type: "text/plain",
            response: {
              url: getApiUrl(
                "/files/preview/media/stored%20report.txt?token=synthetic",
              ),
            },
          },
        ],
      };
      let staleSubmit: ((input: { query: string }) => void) | undefined;
      const extension =
        surface === "welcome"
          ? chatExtensions.setScalar(
              "welcome-test",
              "welcome.render",
              (props) => (
                <button onClick={() => props.onSubmit(payload)}>
                  Welcome plugin send
                </button>
              ),
            )
          : chatExtensions.addCard(
              "card-test",
              "AgentScopeRuntimeResponseCard",
              (props) => {
                const { onInput } = props.context as {
                  onInput: {
                    disabled: boolean;
                    onSubmit(input: {
                      query: string;
                      fileList?: unknown[];
                    }): void;
                  };
                };
                staleSubmit = onInput.onSubmit;
                return (
                  <button
                    disabled={onInput.disabled}
                    onClick={() =>
                      onInput.onSubmit({
                        ...payload,
                        fileList: [payload.fileList],
                      })
                    }
                  >
                    Welcome plugin send
                  </button>
                );
              },
            );
      const { factory, transport } = setup(
        surface === "card"
          ? [{ id: "history", role: "assistant", content: "existing reply" }]
          : [],
      );
      const view = await renderWithComposer(
        <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
      );
      try {
        const button = await screen.findByRole("button", {
          name: "Welcome plugin send",
        });
        const editor = screen.getByRole("textbox");
        fireEvent.compositionStart(editor);
        await act(async () => fireEvent.click(button));
        expect(transport.send).not.toHaveBeenCalled();
        expect(screen.queryByTitle("report.txt")).toBeNull();
        fireEvent.compositionEnd(editor);
        for (const operation of [
          "settings",
          "agent-settings",
          "record",
          "upload",
        ] as const) {
          await act(async () => {
            const lease = conversationActivity.begin(session, operation);
            expect(lease).not.toBeNull();
            try {
              fireEvent.click(button);
            } finally {
              lease?.release();
            }
          });
          expect(screen.queryByTitle("report.txt")).toBeNull();
          expect(transport.send).not.toHaveBeenCalled();
        }
        const permit = conversationActivity.tryFreeze(session);
        expect(permit).not.toBeNull();
        try {
          await act(async () => fireEvent.click(button));
          expect(transport.send).not.toHaveBeenCalled();
        } finally {
          permit?.release();
        }
        fireEvent.click(button);
        await waitFor(() => expect(transport.send).toHaveBeenCalledTimes(1));
        expect(vi.mocked(transport.send).mock.calls[0][1]).toMatchObject({
          input: [
            {
              role: "user",
              content: [
                { type: "text", text: "Read this report" },
                {
                  type: "file",
                  file_url: "/media/stored report.txt",
                  file_name: "report.txt",
                },
              ],
            },
          ],
        });
        if (surface === "welcome")
          expect(
            screen.queryByRole("button", { name: "Welcome plugin send" }),
          ).toBeNull();
        view.unmount();
        await act(async () => staleSubmit?.({ query: "stale card callback" }));
        expect(transport.send).toHaveBeenCalledTimes(1);
      } finally {
        view.unmount();
        extension.dispose();
      }
    },
  );
  it("opens a canonical terminal without remounting history or losing the composer draft", async () => {
    vi.mocked(useTerminalEnabled).mockReturnValue({
      enabled: true,
      confirmed: true,
      reason: "",
    });
    const { factory } = setup([
      { id: "history", role: "assistant", content: "Terminal history" },
    ]);
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    try {
      const history = await screen.findByText("Terminal history");
      const editor = screen.getByRole("textbox");
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "Keep my draft" } });
      await waitFor(() => expect(editor).toHaveTextContent("Keep my draft"));
      const more = compactTools(view.container);
      fireEvent.click(more);
      expect(more).toHaveAttribute("aria-expanded", "true");
      fireEvent.keyDown(more, { key: "Escape" });
      expect(more).toHaveFocus();
      expect(more).toHaveAttribute("aria-expanded", "false");
      fireEvent.click(more);
      fireEvent.pointerDown(history);
      expect(more).toHaveAttribute("aria-expanded", "false");
      fireEvent.click(more);
      fireEvent.click(screen.getByRole("button", { name: /终端|Terminal/ }));
      expect(more).toHaveAttribute("aria-expanded", "false");
      expect(
        screen.getByRole("region", { name: "Terminal probe" }),
      ).toHaveTextContent('"chatId":"chat"');
      expect(
        screen.getByRole("region", { name: "Terminal probe" }),
      ).toHaveTextContent('"sessionId":"conversation-next:chat"');
      fireEvent.click(
        screen.getByRole("button", { name: "Close terminal probe" }),
      );
      expect(screen.getByText("Terminal history")).toBe(history);
      expect(screen.getByRole("textbox")).toBe(editor);
      expect(editor).toHaveTextContent("Keep my draft");
      expect(input).toHaveValue("Keep my draft");
    } finally {
      view.unmount();
      vi.mocked(useTerminalEnabled).mockReturnValue({
        enabled: false,
        confirmed: false,
        reason: "unavailable",
      });
    }
  });
  it("opens the workspace on demand and inserts a capsule through the mounted composer instance", async () => {
    const { factory, transport } = setup([
      { id: "history", role: "assistant", content: "Readable history" },
    ]);
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    try {
      await screen.findByText("Readable history");
      expect(
        screen.queryByRole("region", { name: "Workspace probe" }),
      ).toBeNull();
      const more = compactTools(view.container);
      vi.spyOn(more, "getClientRects").mockReturnValue([
        new DOMRect(),
      ] as unknown as DOMRectList);
      fireEvent.click(more);
      fireEvent.click(screen.getByRole("button", { name: /工作区|Workspace/ }));
      // The drawer chunk is requested only after opening the workspace.
      await act(async () => {
        await import(
          "../../features/conversation/components/ConversationWorkspace"
        );
      });
      const panel = await screen.findByRole("region", {
        name: "Workspace probe",
      });
      expect(more).toHaveAttribute("aria-expanded", "false");
      expect(panel).toHaveTextContent('"agentId":"A"');
      expect(panel).toHaveTextContent('"chatId":"chat"');
      fireEvent.click(screen.getByText("Reference sample"));
      await screen.findByRole("button", { name: "sample.ts" });
      expect(
        screen.queryByRole("region", { name: "Workspace probe" }),
      ).toBeInTheDocument();
      expect(screen.getByText("Readable history")).toBeInTheDocument();
      const raw = view.container.querySelector("textarea")!.value;
      expect(raw).toContain("@ /project/sample.ts");
      fireEvent.click(screen.getByRole("button", { name: /发送|send/i }));
      await waitFor(() => expect(transport.send).toHaveBeenCalledTimes(1));
      expect(vi.mocked(transport.send).mock.calls[0][0]).toEqual(session);
      expect(vi.mocked(transport.send).mock.calls[0][1]).toMatchObject({
        input: [{ role: "user", content: [{ type: "text", text: raw }] }],
      });
    } finally {
      view.unmount();
    }
  });

  it.each([
    { fromMenu: false, closingWidth: 780, returnTo: "workspace" },
    { fromMenu: false, closingWidth: 480, returnTo: "more" },
    { fromMenu: true, closingWidth: 780, returnTo: "more" },
  ])(
    "returns workspace focus to $returnTo (menu: $fromMenu, header: $closingWidth)",
    async ({ fromMenu, closingWidth, returnTo }) => {
      const { factory } = setup();
      const view = await renderWithComposer(
        <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
      );
      try {
        const header = view.container.querySelector("header")!;
        const observer = vi.mocked(ResizeObserver);
        const index = observer.mock.results.findIndex(
          (result) =>
            result.type === "return" &&
            vi
              .mocked(result.value.observe)
              .mock.calls.some(([node]) => node === header),
        );
        let width = fromMenu ? 480 : 780;
        vi.spyOn(header, "getBoundingClientRect").mockImplementation(
          () => new DOMRect(0, 0, width, 52),
        );
        const resize = (next: number) => {
          width = next;
          const entry: ResizeObserverEntry = {
            target: header,
            contentRect: header.getBoundingClientRect(),
            borderBoxSize: [],
            contentBoxSize: [],
            devicePixelContentBoxSize: [],
          };
          act(() =>
            observer.mock.calls[index][0](
              [entry],
              observer.mock.results[index].value,
            ),
          );
        };
        resize(width);
        const more = compactTools(view.container);
        const menu = document.getElementById(
          more.getAttribute("aria-controls")!,
        );
        const terminal = within(header).getByLabelText(
          i18n.t("terminal.title"),
        );
        expect(menu).toContainElement(terminal);
        expect(terminal).toBeDisabled();
        expect(terminal).toHaveAttribute(
          "title",
          i18n.t("terminal.unavailable"),
        );
        const workspace = () =>
          within(header).getByRole("button", {
            name: i18n.t("files.workspace"),
          });
        if (fromMenu) fireEvent.click(more);
        const openedFrom = workspace();
        openedFrom.focus();
        fireEvent.click(openedFrom);
        const close = await screen.findByRole("button", {
          name: "Close workspace probe",
        });
        resize(480);
        if (!fromMenu) expect(openedFrom).not.toBeInTheDocument();

        close.focus();
        width = closingWidth;
        fireEvent.click(close);
        if (closingWidth !== 480) resize(closingWidth);
        expect(close).not.toBeInTheDocument();
        const target = returnTo === "workspace" ? workspace() : more;
        await waitFor(() => expect(target).toHaveFocus());
      } finally {
        view.unmount();
      }
    },
  );

  it("keeps a live user in the directory while reading older history and locates it without resending", async () => {
    const index = vi
      .spyOn(chatApi, "getChatUserMessages")
      .mockResolvedValue({ items: [], has_more: false });
    const { transport, steer } = setup();
    vi.mocked(transport.send).mockResolvedValue(
      new Response(
        'data: {"object":"response","status":"completed","output":[]}\n\n',
      ),
    );
    const readPage = vi.fn(
      async (_scope: unknown, _signal: AbortSignal, before?: string) => ({
        messages: [
          {
            id: `question-${before ?? "latest"}`,
            role: "user",
            content: "Earlier question",
          },
          {
            id: before ?? "latest",
            role: "assistant",
            content: `History ${before ?? "latest"}`,
          },
        ],
        has_more: true,
        next_before: String(Number(before ?? 0) + 1),
        snapshot: "same",
      }),
    );
    const runtime = createConversationRuntime(session, {
      execution: transport,
      steer,
      history: { readPage },
    });
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "chat", session }}
        createRuntime={() => runtime}
      />,
    );
    try {
      await screen.findByText("History latest");
      readPage.mockRejectedValueOnce(new Error("503"));
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.loadMore") }),
      );
      const failure = await screen.findByText(i18n.t("chat.historyLoadFailed"));
      expect(within(failure).queryByRole("button")).toBeNull();
      expect(
        screen.getByRole("button", { name: i18n.t("chat.loadMore") }),
      ).toHaveTextContent(i18n.t("common.retry"));
      expect(screen.getByText("History latest")).toBeVisible();
      for (let i = 1; i <= 3; i++) {
        fireEvent.click(
          screen.getByRole("button", { name: i18n.t("chat.loadMore") }),
        );
        await screen.findByText(`History ${i}`);
      }
      await act(async () => {
        await runtime.submit({
          input: [{ role: "user", content: "New live question" }],
        });
      });
      const messages = screen.getByRole("region", {
        name: i18n.t("chat.messages"),
      });
      expect(within(messages).queryByText("New live question")).toBeNull();
      expect(within(messages).getByText("History 3")).toBeInTheDocument();
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.userDirectory") }),
      );
      fireEvent.click(
        await screen.findByRole("button", { name: "New live question" }),
      );
      await within(messages).findByText("New live question");
      expect(within(messages).queryByText("History 3")).toBeNull();
      expect(transport.send).toHaveBeenCalledTimes(1);
      expect(transport.stop).not.toHaveBeenCalled();
      expect(index).toHaveBeenCalledTimes(1);
    } finally {
      view.unmount();
      index.mockRestore();
    }
  });

  it("opens the user directory on demand and replaces the window at the selected canonical anchor", async () => {
    const index = vi.spyOn(chatApi, "getChatUserMessages").mockResolvedValue({
      items: [
        {
          message_id: "target-user",
          anchor: "target-anchor",
          preview: "Locate this question",
          created_at: "",
        },
      ],
      has_more: false,
    });
    const { transport, steer } = setup();
    const readPage = vi.fn(
      async (_scope: unknown, _signal: AbortSignal, before?: string) => ({
        messages:
          before === "target-anchor"
            ? [
                {
                  id: "target-user",
                  role: "user",
                  content: "Located historical question",
                },
              ]
            : [
                { id: "one", role: "user", content: "One" },
                { id: "two", role: "user", content: "Two" },
                { id: "latest", role: "assistant", content: "Latest answer" },
              ],
        has_more: false,
      }),
    );
    const createRuntime = (target: ConversationSession) =>
      createConversationRuntime(target, {
        execution: transport,
        steer,
        history: { readPage },
      });
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "chat", session }}
        createRuntime={createRuntime}
      />,
    );
    try {
      await screen.findByText("Latest answer");
      expect(index).not.toHaveBeenCalled();
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.userDirectory") }),
      );
      fireEvent.click(await screen.findByText("Locate this question"));
      await screen.findByText("Located historical question");
      expect(screen.queryByText("Latest answer")).toBeNull();
      expect(readPage).toHaveBeenLastCalledWith(
        expect.objectContaining({ agentId: "A", chatId: "chat" }),
        expect.any(AbortSignal),
        "target-anchor",
        true,
      );
      expect(index).toHaveBeenCalledWith(
        "chat",
        expect.objectContaining({ agentId: "A" }),
      );
      expect(
        screen.queryByRole("button", { name: i18n.t("chat.loadNewer") }),
      ).toBeNull();
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.backToLatest") }),
      );
      await screen.findByText("Latest answer");
      let resolveLate!: (value: Awaited<ReturnType<typeof readPage>>) => void;
      readPage.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveLate = resolve;
          }),
      );
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.userDirectory") }),
      );
      fireEvent.click(await screen.findByText("Locate this question"));
      await waitFor(() => expect(readPage).toHaveBeenCalledTimes(4));
      fireEvent.wheel(
        screen.getByRole("region", { name: i18n.t("chat.messages") }),
      );
      expect(readPage.mock.calls[3][1].aborted).toBe(true);
      expect(screen.queryByText(i18n.t("chat.cancelLocate"))).toBeNull();
      await act(async () =>
        resolveLate({
          messages: [
            { id: "target-user", role: "user", content: "Late question" },
          ],
          has_more: false,
        }),
      );
      expect(screen.queryByText("Late question")).toBeNull();
      expect(screen.getByText("Latest answer")).toBeInTheDocument();
      expect(screen.queryByText(i18n.t("chat.userNotLocated"))).toBeNull();
      expect(transport.send).not.toHaveBeenCalled();
      expect(transport.stop).not.toHaveBeenCalled();
    } finally {
      view.unmount();
      index.mockRestore();
    }
  });

  it("offers newer-page navigation and return-to-latest after evicting history bodies", async () => {
    const { transport, steer } = setup();
    const readPage = vi.fn(
      async (_scope: unknown, _signal: AbortSignal, before?: string) => ({
        messages: [
          {
            id: before ?? "latest",
            role: "assistant",
            content: `Page ${before ?? "latest"}`,
          },
        ],
        has_more: true,
        next_before: String(Number(before ?? 0) + 1),
        snapshot: "same",
      }),
    );
    const createRuntime = (target: ConversationSession) =>
      createConversationRuntime(target, {
        execution: transport,
        steer,
        history: { readPage },
      });
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "chat", session }}
        createRuntime={createRuntime}
      />,
    );
    try {
      await screen.findByText("Page latest");
      for (let i = 1; i <= 3; i++) {
        fireEvent.click(
          screen.getByRole("button", { name: i18n.t("chat.loadMore") }),
        );
        await screen.findByText(`Page ${i}`);
      }
      expect(screen.queryByText("Page latest")).toBeNull();
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.loadNewer") }),
      );
      await screen.findByText("Page latest");
      expect(screen.queryByText("Page 3")).toBeNull();
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.loadMore") }),
      );
      await screen.findByText("Page 3");
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.backToLatest") }),
      );
      await screen.findByText("Page latest");
      expect(screen.queryByText("Page 1")).toBeNull();
      expect(transport.send).not.toHaveBeenCalled();
      expect(transport.stop).not.toHaveBeenCalled();
    } finally {
      view.unmount();
    }
  });

  it("blocks version switching for an unknown approval until explicit verification while history stays readable", async () => {
    localStorage.removeItem("qwenpaw_conversation_version");
    const { factory } = setup([
      {
        id: "history",
        role: "assistant",
        status: "completed",
        content: "History during approval",
      },
    ]);
    const readStatus = vi.fn().mockResolvedValue("idle");
    const decide = vi
      .spyOn(approvalTransport, "decide")
      .mockRejectedValue(new TypeError("lost"));
    const check = vi
      .spyOn(approvalTransport, "isPending")
      .mockResolvedValue(false);
    const view = await renderWithComposer(
      <ConversationVersionHost scope={session} readStatus={readStatus}>
        {(version) =>
          version === "next" ? (
            <ChatNext
              target={{ kind: "chat", session }}
              createRuntime={factory}
              approvals={[
                {
                  request_id: "request",
                  session_id: "runtime",
                  root_session_id: "runtime",
                  agent_id: "A",
                  tool_name: "execute",
                  severity: "high",
                  findings_count: 1,
                  findings_summary: "Check command",
                  tool_params: {},
                  created_at: Date.now() / 1000,
                  timeout_seconds: 300,
                  source_type: "tool_guard",
                },
              ]}
            />
          ) : (
            <div>legacy after approval check</div>
          )
        }
      </ConversationVersionHost>,
    );
    try {
      expect(screen.getByText("History during approval")).toBeInTheDocument();
      fireEvent.click(
        await screen.findByRole("button", {
          name: i18n.t("chat.approvals.approveOnce"),
        }),
      );
      await screen.findByText(i18n.t("chat.approvals.status.unknown"));
      const more = compactTools(view.container);
      const switchVersion = screen.getByRole("button", {
        name: i18n.t("chat.switchLegacy"),
      });
      expect(more.closest("header")).toContainElement(switchVersion);
      expect(
        document.getElementById(more.getAttribute("aria-controls")!),
      ).not.toContainElement(switchVersion);
      fireEvent.click(more);
      fireEvent.keyDown(more, { key: "Escape" });
      expect(more).toHaveFocus();
      expect(more).toHaveAttribute("aria-expanded", "false");
      fireEvent.click(more);
      fireEvent.pointerDown(switchVersion);
      fireEvent.click(switchVersion);
      expect(more).toHaveAttribute("aria-expanded", "false");
      await screen.findByText(
        i18n.t("chat.versionSwitch.unresolved-submission"),
      );
      expect(readStatus).not.toHaveBeenCalled();
      expect(
        screen.queryByRole("button", { name: i18n.t("chat.versionAbandon") }),
      ).toBeNull();
      expect(screen.getByText("History during approval")).toBeInTheDocument();
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.approvals.check") }),
      );
      await screen.findByText(i18n.t("chat.approvals.status.unavailable"));
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
      );
      await screen.findByText("legacy after approval check");
      expect(decide).toHaveBeenCalledTimes(1);
    } finally {
      view.unmount();
      decide.mockRestore();
      check.mockRestore();
      localStorage.removeItem("qwenpaw_conversation_version");
    }
  });
  it.each(["open", "edit", "close", "switch", "directory", "retry"])(
    "scopes relative composer previews to the active chat (%s)",
    async (action) => {
      const { factory } = setup();
      let finish!: (response: Response) => void;
      const directory = new Promise<Response>((resolve) => {
        finish = resolve;
      });
      const fetchFile = vi
        .spyOn(globalThis, "fetch")
        .mockImplementation(async (url) => {
          if (String(url).includes("/chats/chat/project-dir")) return directory;
          if (String(url).includes("/files/preview/"))
            return new Response("Scoped body");
          return Response.json({ transcription_provider_type: "disabled" });
        });
      const view = await renderWithComposer(
        <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
      );
      try {
        fireEvent.change(view.container.querySelector("textarea")!, {
          target: { value: "@ src/a.txt" },
        });
        fireEvent.click(await screen.findByRole("button", { name: "a.txt" }));
        const open = screen.getByRole("button", { name: /查看|view/i });
        fireEvent.click(open);
        await vi.dynamicImportSettled();
        const previews = () =>
          fetchFile.mock.calls.filter(([url]) =>
            String(url).includes("/files/preview/"),
          );
        expect(previews()).toHaveLength(0);
        const lookup = fetchFile.mock.calls.find(([url]) =>
          String(url).includes("/chats/chat/project-dir"),
        );
        expect(lookup).toBeDefined();
        if (action === "edit")
          fireEvent.change(
            screen.getByRole("dialog").querySelector("textarea")!,
            { target: { value: "@ src/b.txt" } },
          );
        if (action === "close")
          fireEvent.click(screen.getByRole("button", { name: /取消|cancel/i }));
        if (action === "directory")
          act(() =>
            notifyProjectDirectoryChanged({ kind: "agent", agentId: "A" }),
          );
        if (action === "switch")
          view.rerender(
            <ChatNext
              target={{
                kind: "chat",
                session: { ...session, chatId: "second" },
              }}
              createRuntime={factory}
            />,
          );
        if (action === "retry") {
          finish(Response.json({ project_dir: "" }));
          await screen.findByText(/上次预览失败|last preview failed/i);
          expect(previews()).toHaveLength(0);
          fetchFile.mockResolvedValueOnce(
            Response.json({ project_dir: "/Project A" }),
          );
          fireEvent.click(open);
        } else {
          await act(async () => {
            finish(Response.json({ project_dir: "/Project A" }));
          });
        }
        await vi.dynamicImportSettled();
        if (action === "open" || action === "retry") {
          await screen.findByText("Scoped body");
          expect(previews()[0][0]).toContain(
            "/files/preview/Project%20A/src/a.txt",
          );
          expect(view.container.querySelector("textarea")).toHaveValue(
            "@ src/a.txt",
          );
        } else {
          expect(lookup?.[1]?.signal?.aborted).toBe(true);
          expect(previews()).toHaveLength(0);
        }
      } finally {
        view.unmount();
        fetchFile.mockRestore();
      }
    },
  );
  it("isolates a failed file preview and restores the reference trigger without losing the draft", async () => {
    const { factory } = setup();
    const preview = await import("../Coding/FilePreview");
    const getType = vi
      .spyOn(preview, "getPreviewType")
      .mockImplementation(() => {
        throw new Error("preview rendering failed");
      });
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    try {
      const draft = view.container.querySelector("textarea")!;
      fireEvent.change(draft, { target: { value: "@ /workspace/a.pdf" } });
      fireEvent.click(await screen.findByRole("button", { name: "a.pdf" }));
      const trigger = screen.getByRole("button", { name: /查看|view/i });
      trigger.focus();
      fireEvent.click(trigger);
      await vi.dynamicImportSettled();
      const alert = await screen.findByText(
        i18n.t("conversationViewer.previewError"),
      );
      expect(draft).toHaveValue("@ /workspace/a.pdf");
      expect(draft).toBeInTheDocument();
      // Ant uses the same test-id for all dialog title IDs under Vitest.
      const drawer = alert.closest<HTMLElement>('[role="dialog"]')!;
      expect(within(drawer).getByText("a.pdf")).toBeVisible();
      const failure = alert.parentElement!;
      const close = within(failure).getByRole("button", {
        name: i18n.t("common.close"),
      });
      close.focus();
      fireEvent.click(close);
      await waitFor(() => expect(trigger).toHaveFocus());
      fireEvent.click(trigger);
      await screen.findByText(i18n.t("conversationViewer.previewError"));
      getType.mockRestore();
      const retry = screen.getByRole("button", {
        name: i18n.t("conversationViewer.retry"),
      });
      retry.focus();
      fireEvent.click(retry);
      await waitFor(() =>
        expect(
          document.querySelector('embed[title="a.pdf"]'),
        ).toBeInTheDocument(),
      );
      expect(draft).toHaveValue("@ /workspace/a.pdf");
      expect(document.activeElement).toHaveTextContent("a.pdf");
      expect(
        document.activeElement?.closest('[role="dialog"]'),
      ).toContainElement(document.querySelector('embed[title="a.pdf"]'));
    } finally {
      view.unmount();
      getType.mockRestore();
    }
  });

  it("opens an input reference in its own preview when no external handler is provided", async () => {
    const { factory } = setup();
    const fetchFile = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (url) =>
        String(url).includes("/workspace/transcription-provider-type")
          ? Response.json({ transcription_provider_type: "disabled" })
          : new Response("Reference preview body", {
              headers: { "Content-Type": "text/plain" },
            }),
      );
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    try {
      fireEvent.change(view.container.querySelector("textarea")!, {
        target: { value: "@ /workspace/a.txt" },
      });
      fireEvent.click(await screen.findByRole("button", { name: "a.txt" }));
      fireEvent.click(screen.getByRole("button", { name: /查看|view/i }));
      // Module transformation in Vitest is not browser response latency.
      await vi.dynamicImportSettled();
      await screen.findByText("Reference preview body");
      expect(fetchFile).toHaveBeenCalledWith(
        expect.stringContaining("/files/preview/workspace/a.txt"),
        { signal: expect.any(AbortSignal) },
      );
      expect(view.container.querySelector("textarea")).toHaveValue(
        "@ /workspace/a.txt",
      );
      expect(
        screen.getByText(/上次预览成功|last preview succeeded/i),
      ).toBeInTheDocument();
      view.rerender(
        <ChatNext
          target={{
            kind: "chat",
            session: { ...session, agentId: "B", chatId: "other" },
          }}
          createRuntime={factory}
        />,
      );
      await waitFor(() =>
        expect(
          screen.queryByText("Reference preview body"),
        ).not.toBeInTheDocument(),
      );
      expect(
        screen.queryByRole("dialog", { name: /引用详情/ }),
      ).not.toBeInTheDocument();
    } finally {
      view.unmount();
      fetchFile.mockRestore();
    }
  });

  it.each([false, true])(
    "renders history while startup status is pending and respects departure=%s",
    async (depart) => {
      let resolveHistory!: (page: {
        messages: Message[];
        has_more: boolean;
      }) => void;
      let resolveStatus!: (status: { status: "idle" | "running" }) => void;
      const history = new Promise<{ messages: Message[]; has_more: boolean }>(
        (resolve) => {
          resolveHistory = resolve;
        },
      );
      const status = new Promise<{ status: "idle" | "running" }>((resolve) => {
        resolveStatus = resolve;
      });
      const readPage = vi.fn().mockReturnValue(history);
      const { transport, steer } = setup();
      vi.mocked(transport.status).mockReturnValue(status);
      const factory = (target: ConversationSession) =>
        createConversationRuntime(target, {
          steer,
          history: { readPage },
          execution: transport,
        });
      const view = render(
        <ChatNext
          target={{ kind: "chat", session }}
          createRuntime={factory}
          onOpenReference={vi.fn()}
        />,
      );
      expect(readPage).toHaveBeenCalledTimes(1);
      expect(transport.status).toHaveBeenCalledTimes(1);
      expect(transport.resume).not.toHaveBeenCalled();
      // Settle module loading, not the deliberately pending status request.
      await act(async () => {
        await vi.dynamicImportSettled();
      });
      await act(async () =>
        resolveHistory({
          messages: [
            {
              id: "first-screen",
              role: "assistant",
              content: "Readable first screen",
              status: "completed",
            },
          ],
          has_more: false,
        }),
      );
      await screen.findByText("Readable first screen");
      await act(async () => {
        await vi.dynamicImportSettled();
      });
      expect(await screen.findByRole("textbox")).toBeInTheDocument();
      if (depart) view.unmount();
      await act(async () => resolveStatus({ status: "running" }));
      expect(transport.resume).toHaveBeenCalledTimes(depart ? 0 : 1);
      if (!depart) view.unmount();
      expect(transport.stop).not.toHaveBeenCalled();
      expect(vi.mocked(transport.status).mock.calls[0][1].aborted).toBe(depart);
    },
  );

  it.each(["running", "idle", "offline", "switched", "departed"])(
    "rechecks deferred startup recovery after a version check (%s)",
    async (outcome) => {
      const { factory, transport } = setup([
        { id: "u", role: "user", content: "Existing history" },
      ]);
      let startup!: (value: { status: "running" }) => void;
      let finish!: (value: "running" | "idle") => void;
      vi.mocked(transport.status).mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            startup = resolve;
          }),
      );
      if (outcome === "offline")
        vi.mocked(transport.status).mockRejectedValueOnce(new Error("offline"));
      else
        vi.mocked(transport.status).mockResolvedValueOnce({
          status: outcome === "idle" ? "idle" : "running",
        });
      const check = vi.fn(
        () =>
          new Promise<"running" | "idle">((resolve) => {
            finish = resolve;
          }),
      );
      const view = await renderWithComposer(
        <ConversationVersionHost
          scope={session}
          readStatus={check}
          defaultVersion="next"
        >
          {(version) =>
            version === "next" ? (
              <ChatNext
                target={{ kind: "chat", session }}
                createRuntime={factory}
                onOpenReference={vi.fn()}
              />
            ) : (
              <div>Legacy target</div>
            )
          }
        </ConversationVersionHost>,
      );
      try {
        await screen.findByText("Existing history");
        fireEvent.click(
          screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
        );
        await waitFor(() => expect(check).toHaveBeenCalledOnce());
        expect(conversationActivity.isFrozen()).toBe(true);
        await act(async () => startup({ status: "running" }));
        expect(transport.resume).not.toHaveBeenCalled();
        expect(transport.status).toHaveBeenCalledOnce();
        if (outcome === "departed") view.unmount();
        await act(async () =>
          finish(outcome === "switched" ? "idle" : "running"),
        );
        if (outcome === "switched") await screen.findByText("Legacy target");
        expect(conversationActivity.isFrozen()).toBe(false);
        const left = outcome === "departed" || outcome === "switched";
        expect(transport.status).toHaveBeenCalledTimes(left ? 1 : 2);
        expect(transport.resume).toHaveBeenCalledTimes(
          outcome === "running" ? 1 : 0,
        );
        if (!left) expect(screen.getByText("Existing history")).toBeVisible();
        expect(transport.send).not.toHaveBeenCalled();
        expect(transport.stop).not.toHaveBeenCalled();
      } finally {
        view.unmount();
        localStorage.removeItem("qwenpaw_conversation_version");
      }
    },
  );

  it.each(["idle", "running", "departed"])(
    "retries a failed execution observation on refresh (%s)",
    async (result) => {
      const { factory, transport } = setup([
        { id: "u", role: "user", content: "Kept history" },
      ]);
      let finish!: (value: { status: "running" | "idle" }) => void;
      vi.mocked(transport.status)
        .mockRejectedValueOnce(new Error("offline"))
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finish = resolve;
            }),
        );
      const view = await renderWithComposer(
        <ChatNext
          target={{ kind: "chat", session }}
          createRuntime={factory}
          onOpenReference={vi.fn()}
        />,
      );
      try {
        const notice = i18n.t("chat.executionIssue.status");
        await screen.findByText(notice);
        const refresh = screen.getByRole("button", {
          name: i18n.t("common.refresh"),
        });
        fireEvent.click(refresh);
        fireEvent.click(refresh);
        await waitFor(() => expect(transport.status).toHaveBeenCalledTimes(2));
        expect(screen.getByText("Kept history")).toBeVisible();
        expect(transport.resume).not.toHaveBeenCalled();
        if (result === "departed") view.unmount();
        await act(async () =>
          finish({ status: result === "idle" ? "idle" : "running" }),
        );
        expect(screen.queryByText(notice)).toBeNull();
        expect(transport.resume).toHaveBeenCalledTimes(
          result === "running" ? 1 : 0,
        );
        expect(transport.send).not.toHaveBeenCalled();
        expect(transport.stop).not.toHaveBeenCalled();
      } finally {
        view.unmount();
      }
    },
  );

  it("confirms a real draft before unmounting without transferring its content", async () => {
    localStorage.removeItem("qwenpaw_conversation_version");
    const { factory } = setup();
    const confirmDiscard = vi.fn().mockResolvedValue(false);
    const readStatus = vi.fn().mockResolvedValue("idle");
    const view = await renderWithComposer(
      <ConversationVersionHost
        scope={session}
        readStatus={readStatus}
        confirmDiscard={confirmDiscard}
      >
        {(version) =>
          version === "next" ? (
            <ChatNext
              target={{ kind: "chat", session }}
              createRuntime={factory}
              onOpenReference={vi.fn()}
            />
          ) : (
            <div>legacy independently mounted</div>
          )
        }
      </ConversationVersionHost>,
    );
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "private draft" } });
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
    );
    await waitFor(() => expect(confirmDiscard).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
      ).not.toBeDisabled(),
    );
    expect(readStatus).not.toHaveBeenCalled();
    expect(input).toHaveValue("private draft");
    let confirm!: (accepted: boolean) => void;
    confirmDiscard.mockImplementationOnce(
      () =>
        new Promise<boolean>((resolve) => {
          confirm = resolve;
        }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
    );
    await waitFor(() => expect(confirmDiscard).toHaveBeenCalledTimes(2));
    fireEvent.change(input, { target: { value: "revised draft" } });
    await act(async () => confirm(true));
    await screen.findByText(i18n.t("chat.versionSwitch.content-changed"));
    expect(input).toHaveValue("revised draft");
    expect(readStatus).not.toHaveBeenCalled();
    confirmDiscard.mockResolvedValue(true);
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
    );
    await screen.findByText("legacy independently mounted");
    expect(view.container.querySelector("textarea")).toBeNull();
    expect(readStatus).toHaveBeenCalledTimes(1);
    view.unmount();
    localStorage.removeItem("qwenpaw_conversation_version");
  });

  it("keeps an IME composition started during an idle check until input ends", async () => {
    localStorage.removeItem("qwenpaw_conversation_version");
    const { factory } = setup();
    let resolveIdle!: (status: "idle") => void;
    const readStatus = vi
      .fn()
      .mockResolvedValue("idle")
      .mockImplementationOnce(
        () =>
          new Promise<"idle">((resolve) => {
            resolveIdle = resolve;
          }),
      );
    const view = await renderWithComposer(
      <ConversationVersionHost scope={session} readStatus={readStatus}>
        {(version) =>
          version === "next" ? (
            <ChatNext
              target={{ kind: "chat", session }}
              createRuntime={factory}
              onOpenReference={vi.fn()}
            />
          ) : (
            <div>legacy independently mounted</div>
          )
        }
      </ConversationVersionHost>,
    );
    const input = screen.getByRole("textbox");
    const toggle = screen.getByRole("button", {
      name: i18n.t("chat.switchLegacy"),
    });
    fireEvent.click(toggle);
    await waitFor(() => expect(readStatus).toHaveBeenCalledTimes(1));
    fireEvent.compositionStart(input);
    await act(async () => resolveIdle("idle"));
    expect(input).toBeInTheDocument();
    expect(
      screen.getByText(i18n.t("chat.versionSwitch.composing")),
    ).toBeVisible();
    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).toBeEnabled());
    expect(readStatus).toHaveBeenCalledTimes(1);
    fireEvent.compositionEnd(input);
    fireEvent.click(toggle);
    await screen.findByText("legacy independently mounted");
    expect(readStatus).toHaveBeenCalledTimes(2);
    view.unmount();
    localStorage.removeItem("qwenpaw_conversation_version");
  });

  it("blocks version switching while the real page owns a live execution", async () => {
    localStorage.removeItem("qwenpaw_conversation_version");
    const { factory, transport, source } = setup();
    const readStatus = vi.fn().mockResolvedValue("idle");
    const view = await renderWithComposer(
      <ConversationVersionHost scope={session} readStatus={readStatus}>
        {(version) =>
          version === "next" ? (
            <ChatNext
              target={{ kind: "chat", session }}
              createRuntime={factory}
              onOpenReference={vi.fn()}
            />
          ) : (
            <div>legacy after terminal</div>
          )
        }
      </ConversationVersionHost>,
    );
    fireEvent.change(view.container.querySelector("textarea")!, {
      target: { value: "question" },
    });
    fireEvent.click(screen.getByRole("button", { name: /发送|send/i }));
    await waitFor(() => expect(transport.send).toHaveBeenCalledTimes(1));
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
    );
    await screen.findByText(i18n.t("chat.versionSwitch.running"));
    expect(readStatus).not.toHaveBeenCalled();
    expect(transport.stop).not.toHaveBeenCalled();
    await act(async () => {
      source.enqueue(
        new TextEncoder().encode(
          'data: {"object":"response","status":"completed","output":[]}\n\n',
        ),
      );
      source.close();
    });
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: /停止|stop/i })).toBeNull(),
    );
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
    );
    await screen.findByText("legacy after terminal");
    expect(readStatus).toHaveBeenCalledTimes(1);
    expect(transport.stop).not.toHaveBeenCalled();
    view.unmount();
    localStorage.removeItem("qwenpaw_conversation_version");
  });

  it.each(["background", "foreground"])(
    "blocks switching for an owned %s tool even while the main execution is idle",
    async (mode) => {
      const status = mode === "foreground" ? "running" : "offloaded";
      localStorage.removeItem("qwenpaw_conversation_version");
      const { transport } = setup();
      const background = {
        list: vi.fn().mockResolvedValue({
          items: [
            {
              tool_call_id: "background",
              tool_name: "shell",
              status,
              elapsed: 1,
            },
          ],
          unassignedCount: 0,
        }),
        cancel: vi.fn(),
        getInfo: vi.fn(),
        getOutput: vi.fn(),
        readStream: vi.fn(),
      };
      let runtime!: ReturnType<typeof createConversationRuntime>;
      const factory = (target: ConversationSession) =>
        (runtime = createConversationRuntime(target, {
          execution: transport,
          history: {
            readPage: vi
              .fn()
              .mockResolvedValue({ messages: [], has_more: false }),
          },
          backgroundTasks: background,
        }));
      const readStatus = vi.fn().mockResolvedValue("idle");
      const view = await renderWithComposer(
        <ConversationVersionHost scope={session} readStatus={readStatus}>
          {(version) =>
            version === "next" ? (
              <ChatNext
                target={{ kind: "chat", session }}
                createRuntime={factory}
              />
            ) : (
              <div>legacy after background completion</div>
            )
          }
        </ConversationVersionHost>,
      );
      try {
        await waitFor(() =>
          expect(runtime.backgroundTasks.getSwitchState()).toBe("running"),
        );
        fireEvent.click(
          screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
        );
        await screen.findByText(i18n.t("chat.versionSwitch.running"));
        expect(readStatus).not.toHaveBeenCalled();
        background.list.mockRejectedValueOnce(new Error("offline"));
        await act(async () => runtime.backgroundTasks.refresh());
        fireEvent.click(
          screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
        );
        await screen.findByRole("button", {
          name: i18n.t("chat.versionAbandon"),
        });
        let fail!: (error: Error) => void;
        background.list.mockReturnValueOnce(
          new Promise((_, reject) => {
            fail = reject;
          }),
        );
        let retry!: Promise<void>;
        act(() => {
          retry = runtime.backgroundTasks.refresh();
        });
        const abandon = () =>
          screen.queryByRole("button", { name: i18n.t("chat.versionAbandon") });
        expect(abandon()).toBeVisible();
        await act(async () => {
          fail(new Error("still offline"));
          await retry;
        });
        expect(abandon()).toBeVisible();
        background.list.mockResolvedValue({
          items: [
            {
              tool_call_id: "background",
              tool_name: "shell",
              status: "completed",
              elapsed: 1,
            },
          ],
          unassignedCount: 0,
        });
        await act(async () => runtime.backgroundTasks.refresh());
        expect(
          screen.queryByRole("button", { name: i18n.t("chat.versionAbandon") }),
        ).toBeNull();
        fireEvent.click(
          screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
        );
        await screen.findByText("legacy after background completion");
        expect(readStatus).toHaveBeenCalledTimes(1);
        expect(background.cancel).not.toHaveBeenCalled();
        expect(transport.stop).not.toHaveBeenCalled();
      } finally {
        view.unmount();
        localStorage.removeItem("qwenpaw_conversation_version");
      }
    },
  );

  it("submits the existing OpenUI action with its captured canonical scope and admission gate", async () => {
    const modules = import.meta.glob<{
      dispatchAction(
        api: { chat: { submit: typeof submitChat } },
        scope: { agentId: string; sessionId: string },
        event: Record<string, unknown>,
      ): Promise<void>;
    }>("../../../../plugins/bundle/qwenpaw-openui/frontend/src/actions.ts");
    const { dispatchAction } = await modules[
      "../../../../plugins/bundle/qwenpaw-openui/frontend/src/actions.ts"
    ]();
    let send: Promise<void> | undefined;
    let failure: unknown;
    const extension = chatExtensions.addCodeBlock(
      "openui-probe",
      "openui-lang",
      ({ agentId, sessionId }) => (
        <button
          onClick={() => {
            send = dispatchAction(
              { chat: { submit: submitChat } },
              { agentId, sessionId },
              {
                type: "continue_conversation",
                humanFriendlyMessage: "form action",
                formName: "details",
                formState: {
                  details: { city: { componentType: "Input", value: "杭州" } },
                  unrelated: { secret: "not submitted" },
                },
              },
            ).catch((error: unknown) => {
              failure = error;
            });
          }}
        >
          submit form
        </button>
      ),
    );
    const { factory, transport } = setup([
      {
        id: "code",
        role: "assistant",
        type: "message",
        status: "completed",
        content: "```openui-lang\nform\n```",
      },
    ]);
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "chat", session }}
        createRuntime={factory}
        onOpenReference={vi.fn()}
      />,
    );
    try {
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "keep draft" } });
      const button = await screen.findByRole("button", { name: "submit form" });
      const permit = conversationActivity.tryFreeze(session);
      expect(permit).not.toBeNull();
      try {
        fireEvent.click(button);
        await act(async () => {
          await send;
        });
        expect(failure).toBeInstanceOf(Error);
        expect(transport.send).not.toHaveBeenCalled();
      } finally {
        permit?.release();
      }
      failure = undefined;
      fireEvent.click(button);
      await act(async () => {
        await send;
      });
      expect(transport.send).toHaveBeenCalledTimes(1);
      expect(vi.mocked(transport.send).mock.calls[0][0]).toEqual(session);
      expect(vi.mocked(transport.send).mock.calls[0][1]).toMatchObject({
        input: [
          {
            content: [
              {
                type: "text",
                text: 'form action\n\n{\n  "form": {\n    "city": "杭州"\n  }\n}',
              },
            ],
          },
        ],
      });
      expect(failure).toBeUndefined();
      expect(input).toHaveValue("keep draft");
    } finally {
      view.unmount();
      extension.dispose();
    }
  });

  it("routes plugin submissions through canonical scope and switching admission without consuming composer state", async () => {
    const { factory, transport } = setup();
    const upload = vi
      .spyOn(chatApi, "uploadFile")
      .mockResolvedValue({ url: "stored-keep.txt", file_name: "keep.txt" });
    const view = await renderWithComposer(
      <ConfigProvider theme={{ token: { motion: false } }}>
        <ChatNext
          target={{ kind: "chat", session }}
          createRuntime={factory}
          onOpenReference={vi.fn()}
        />
      </ConfigProvider>,
    );
    try {
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "keep draft" } });
      fireEvent.change(screen.getByLabelText(/添加附件|add attachment/i), {
        target: { files: [new File(["x"], "keep.txt")] },
      });
      await waitFor(() =>
        expect(
          screen.getByRole("button", { name: /send|发送/i }),
        ).not.toBeDisabled(),
      );
      const submit = {
        agentId: "A",
        sessionId: "chat",
        query: "plugin message",
      };
      await expect(
        submitChat("plugin", { ...submit, agentId: "B" }),
      ).rejects.toThrow();
      await expect(
        submitChat("plugin", { ...submit, sessionId: "runtime" }),
      ).rejects.toThrow();
      fireEvent.change(input, { target: { value: "@ /src/keep.ts" } });
      fireEvent.click(await screen.findByRole("button", { name: "keep.ts" }));
      const referenceDialog = await screen.findByRole("dialog");
      await expect(submitChat("plugin", submit)).rejects.toThrow(
        i18n.t("chat.pluginSubmission.notReady"),
      );
      expect(transport.send).not.toHaveBeenCalled();
      fireEvent.click(
        within(referenceDialog).getByRole("button", { name: /cancel|取消/i }),
      );
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      fireEvent.change(input, { target: { value: "keep draft" } });
      const editor = screen.getByRole("textbox");
      fireEvent.paste(editor, {
        clipboardData: { files: [], getData: () => "x".repeat(10001) },
      });
      const pasteDialog = await screen.findByRole("dialog");
      await expect(submitChat("plugin", submit)).rejects.toThrow(
        i18n.t("chat.pluginSubmission.notReady"),
      );
      expect(transport.send).not.toHaveBeenCalled();
      fireEvent.click(
        within(pasteDialog).getByRole("button", { name: /cancel|取消/i }),
      );
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      fireEvent.compositionStart(editor);
      await act(async () => {
        await expect(submitChat("plugin", submit)).rejects.toThrow();
      });
      expect(transport.send).not.toHaveBeenCalled();
      fireEvent.compositionEnd(editor);
      for (const operation of ["record", "upload"] as const) {
        const lease = conversationActivity.begin(session, operation);
        expect(lease).not.toBeNull();
        try {
          await expect(submitChat("plugin", submit)).rejects.toThrow(
            i18n.t("chat.pluginSubmission.notReady"),
          );
        } finally {
          lease?.release();
        }
      }
      const permit = conversationActivity.tryFreeze(session);
      expect(permit).not.toBeNull();
      try {
        await act(async () => {
          await expect(submitChat("plugin", submit)).rejects.toThrow();
        });
        expect(transport.send).not.toHaveBeenCalled();
      } finally {
        permit?.release();
      }
      await act(async () => {
        await submitChat("plugin", submit);
      });
      expect(transport.send).toHaveBeenCalledTimes(1);
      expect(vi.mocked(transport.send).mock.calls[0][0]).toEqual(session);
      expect(vi.mocked(transport.send).mock.calls[0][1]).toMatchObject({
        input: [{ content: [{ type: "text", text: "plugin message" }] }],
      });
      expect(input).toHaveValue("keep draft");
      expect(view.container.querySelector("li")).toHaveTextContent("keep.txt");
      await act(async () => {
        await expect(submitChat("plugin", submit)).rejects.toThrow();
      });
      expect(transport.send).toHaveBeenCalledTimes(1);
      view.unmount();
      await expect(submitChat("plugin", submit)).rejects.toThrow();
    } finally {
      view.unmount();
      upload.mockRestore();
    }
  });

  it("retries shortcuts without remounting the draft or submitting it", async () => {
    const { factory, transport } = setup();
    const page = (
      <ChatNext
        target={{ kind: "chat", session }}
        createRuntime={factory}
        onOpenReference={vi.fn()}
      />
    );
    const fetchState = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (url) =>
        String(url).includes("/loops/status")
          ? Response.json({ state: "idle", mode: null })
          : Response.json({ transcription_provider_type: "disabled" }),
      );
    commandCatalog.failed = true;
    try {
      const view = await renderWithComposer(page);
      await waitFor(() =>
        expect(
          screen.getByRole("button", { name: i18n.t("loop.selectorAria") }),
        ).toBeEnabled(),
      );
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "unsent draft" } });
      const alert = screen
        .getByText(i18n.t("chat.commandCatalogFailed"))
        .closest('[role="alert"]')!;
      const button = within(alert as HTMLElement).getByRole("button", {
        name: i18n.t("common.retry"),
      });
      button.focus();
      fireEvent.click(button);
      expect(commandCatalog.retry).toHaveBeenCalledOnce();
      await waitFor(() => expect(screen.getByRole("textbox")).toHaveFocus());
      commandCatalog.retrying = true;
      view.rerender(<ChatNext {...page.props} />);
      expect(button).toBeDisabled();
      commandCatalog.retrying = false;
      view.rerender(<ChatNext {...page.props} />);
      button.focus();
      fireEvent.click(button, { detail: 1 });
      expect(commandCatalog.retry).toHaveBeenCalledTimes(2);
      expect(screen.getByRole("textbox")).toHaveFocus();
      commandCatalog.failed = false;
      view.rerender(<ChatNext {...page.props} />);
      expect(alert).not.toBeInTheDocument();
      expect(screen.getByRole("textbox")).toHaveFocus();
      expect(view.container.querySelector("textarea")).toBe(input);
      expect(input).toHaveValue("unsent draft");
      expect(transport.send).not.toHaveBeenCalled();
      view.unmount();
    } finally {
      fetchState.mockRestore();
      commandCatalog.failed = false;
      commandCatalog.retrying = false;
    }
  });

  it.each(["/new", "/clear", "/compact preserve decisions", "/skills"])(
    "dispatches %s as a scoped backend command, not a frontend route action",
    async (command) => {
      const { factory, transport, source } = setup();
      const onCreated = vi.fn();
      const view = await renderWithComposer(
        <ChatNext
          target={{ kind: "chat", session }}
          createRuntime={factory}
          onCreated={onCreated}
          onOpenReference={vi.fn()}
        />,
      );
      fireEvent.change(view.container.querySelector("textarea")!, {
        target: { value: command },
      });
      fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
      await waitFor(() => expect(transport.send).toHaveBeenCalledTimes(1));
      const [target, payload] = vi.mocked(transport.send).mock.calls[0];
      expect(target).toEqual(session);
      expect(payload).toMatchObject({
        input: [{ role: "user", content: [{ type: "text", text: command }] }],
      });
      expect(onCreated).not.toHaveBeenCalled();
      await act(async () => {
        source.enqueue(
          new TextEncoder().encode(
            'data: {"object":"response","status":"completed","output":[{"id":"command-result","type":"message","role":"system","content":[{"type":"text","text":"Command completed"}]}]}\n\n',
          ),
        );
        source.close();
      });
      expect(await screen.findByText("Command completed")).toBeInTheDocument();
      view.unmount();
    },
  );

  it("recovers composer capabilities without mounting the sidebar", async () => {
    const { agents, refreshAgents } = useAgentStore.getState();
    const refresh = vi
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockImplementationOnce(async () => useAgentStore.setState({ agents }));
    useAgentStore.setState({ agents: [], refreshAgents: refresh });
    try {
      const { factory } = setup();
      const view = await renderWithComposer(
        <ChatNext
          target={{ kind: "chat", session }}
          createRuntime={factory}
          onOpenReference={vi.fn()}
        />,
      );
      expect(screen.queryByLabelText(/添加附件|add attachment/i)).toBeNull();
      fireEvent.click(
        await screen.findByRole("button", { name: /重试|retry/i }),
      );
      expect(
        await screen.findByLabelText(/添加附件|add attachment/i),
      ).toBeInTheDocument();
      expect(refresh).toHaveBeenCalledTimes(2);
      view.unmount();
    } finally {
      useAgentStore.setState({ agents, refreshAgents });
    }
  });

  it("does not expose attachment uploads for an unavailable external backend", async () => {
    useAgentStore.setState({
      agents: [
        {
          id: "A",
          name: "A",
          backend: "unavailable-harness",
          description: "",
          enabled: true,
          workspace_dir: "",
        },
      ],
    });
    const { factory } = setup();
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "chat", session }}
        createRuntime={factory}
        onOpenReference={vi.fn()}
      />,
    );
    expect(
      screen.queryByLabelText(/添加附件|add attachment/i),
    ).not.toBeInTheDocument();
    view.unmount();
  });

  it("preserves drafts when the backend loses attachment support", async () => {
    const { factory, transport } = setup();
    const upload = vi
      .spyOn(chatApi, "uploadFile")
      .mockResolvedValue({ url: "stored-note", file_name: "note.txt" });
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "chat", session }}
        createRuntime={factory}
        onOpenReference={vi.fn()}
      />,
    );
    try {
      fireEvent.change(view.container.querySelector("textarea")!, {
        target: { value: "Keep draft" },
      });
      fireEvent.change(screen.getByLabelText(/添加附件|add attachment/i), {
        target: { files: [new File(["a"], "note.txt")] },
      });
      await screen.findByText(i18n.t("chat.attachments.status.ready"));
      act(() =>
        useAgentStore.setState(({ agents }) => ({
          agents: agents.map((a) => ({ ...a, backend: "unavailable-harness" })),
        })),
      );
      expect(
        await screen.findByText(i18n.t("chat.attachments.unsupported")),
      ).toBeVisible();
      const send = screen.getByRole("button", { name: /发送|send/i });
      expect(send).toBeDisabled();
      fireEvent.click(send);
      expect(transport.send).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: /note\.txt/ }));
      expect(screen.getByRole("textbox")).toHaveTextContent("Keep draft");
      expect(
        screen.queryByText(i18n.t("chat.attachments.unsupported")),
      ).toBeNull();
      expect(send).toBeEnabled();
    } finally {
      view.unmount();
      upload.mockRestore();
    }
  });

  it("keeps ready files in place and waits for explicit submission after a retry", async () => {
    const { factory, transport } = setup();
    const upload = vi
      .spyOn(chatApi, "uploadFile")
      .mockRejectedValueOnce(new Error("offline"))
      .mockImplementation(async (file) => ({
        url: "stored-" + file.name,
        file_name: file.name,
      }));
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "chat", session }}
        createRuntime={factory}
        onOpenReference={vi.fn()}
      />,
    );
    try {
      const first = new File(["a"], "first.txt");
      const second = new File(["b"], "second.txt");
      fireEvent.change(screen.getByLabelText(/添加附件|add attachment/i), {
        target: { files: [first, second] },
      });
      const retry = await screen.findByRole("button", {
        name: i18n.t("chat.attachments.retry", { name: first.name }),
      });
      const send = screen.getByRole("button", { name: /发送|send/i });
      expect(send).toBeDisabled();
      expect(screen.getByText("offline")).toBeInTheDocument();
      const locate = screen.getByRole("button", {
        name: i18n.t("chat.attachments.locateFailure", { total: 1 }),
      });
      fireEvent.click(locate);
      expect(retry).toHaveFocus();
      const row = retry.closest("li");
      fireEvent.click(retry);
      expect(locate).not.toBeInTheDocument();
      await waitFor(() => expect(send).not.toBeDisabled());
      expect(row).toHaveFocus();
      expect(upload.mock.calls.map(([file]) => file.name)).toEqual([
        "first.txt",
        "second.txt",
        "first.txt",
      ]);
      expect(transport.send).not.toHaveBeenCalled();
      fireEvent.click(send);
      await waitFor(() => expect(transport.send).toHaveBeenCalledTimes(1));
      expect(vi.mocked(transport.send).mock.calls[0][1]).toMatchObject({
        input: [
          {
            role: "user",
            content: [
              { file_url: "stored-first.txt" },
              { file_url: "stored-second.txt" },
            ],
          },
        ],
      });
    } finally {
      view.unmount();
      upload.mockRestore();
    }
  });
  it("submits uploaded attachments and preserves files added while acceptance is pending", async () => {
    const { factory, transport, source } = setup();
    const initialLimit = useUploadLimitStore.getState().uploadMaxSizeMb;
    const upload = vi
      .spyOn(chatApi, "uploadFile")
      .mockImplementation(async (file) => ({
        url: `stored-${file.name}`,
        file_name: file.name,
      }));
    let accept!: (response: Response) => void;
    vi.mocked(transport.send).mockReturnValue(
      new Promise((resolve) => {
        accept = resolve;
      }),
    );
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "chat", session }}
        createRuntime={factory}
        onOpenReference={vi.fn()}
      />,
    );
    try {
      const picker = screen.getByLabelText(/添加附件|add attachment/i);
      act(() => useUploadLimitStore.setState({ uploadMaxSizeMb: 25 }));
      expect(picker).toHaveAttribute(
        "title",
        i18n.t("chat.attachments.fileSizeLimit", { limit: 25 }),
      );
      act(() => useUploadLimitStore.setState({ uploadMaxSizeMb: null }));
      expect(picker).not.toHaveAttribute("title");
      fireEvent.change(picker, {
        target: { files: [new File(["你好"], "first.txt")] },
      });
      const send = screen.getByRole("button", { name: /发送|send/i });
      await waitFor(() => expect(send).not.toBeDisabled());
      fireEvent.click(send);
      await waitFor(() => expect(transport.send).toHaveBeenCalledTimes(1));
      expect(vi.mocked(transport.send).mock.calls[0][1]).toMatchObject({
        input: [
          {
            role: "user",
            content: [
              {
                type: "file",
                file_url: "stored-first.txt",
                file_name: "first.txt",
                file_size: 6,
              },
            ],
          },
        ],
      });
      fireEvent.change(picker, {
        target: { files: [new File(["x"], "later.txt")] },
      });
      await act(async () =>
        accept(new Response(new ReadableStream({ start() {} }))),
      );
      await waitFor(() =>
        expect(view.container.querySelector("li")?.textContent).toContain(
          "later.txt",
        ),
      );
      expect(view.container.querySelectorAll("li")).toHaveLength(1);
      expect(upload.mock.calls[0][1]).toMatchObject({ agentId: "A" });
    } finally {
      view.unmount();
      useUploadLimitStore.setState({ uploadMaxSizeMb: initialLimit });
      upload.mockRestore();
      source.close();
    }
  });

  it("creates before sending and preserves later edits while adopting the confirmed route", async () => {
    const { factory, transport } = setup();
    let resolve!: (chat: ChatSpec) => void;
    const create = vi.fn().mockReturnValue(
      new Promise<ChatSpec>((done) => {
        resolve = done;
      }),
    );
    const draft = (agentId: string) => createConversationDraft(agentId, create);
    const onCreated = vi.fn();
    const props = {
      createRuntime: factory,
      createDraft: draft,
      onOpenReference: vi.fn(),
      onCreated,
    };
    const resolveRoute = vi.spyOn(chatApi, "resolveChat");
    function Route() {
      const location = useLocation();
      const navigate = useNavigate();
      const route = useConversationRoute(
        getSessionIdFromPath(location.pathname),
        "A",
      );
      return route.target ? (
        <ChatNext
          {...props}
          target={route.target}
          onCreated={(chat) => {
            onCreated(chat);
            if (route.adoptCreated(chat))
              navigate(`/chat/${chat.id}`, { replace: true });
          }}
        />
      ) : (
        <div>resolving</div>
      );
    }
    const view = await renderWithComposer(
      <MemoryRouter initialEntries={["/chat"]}>
        <Route />
      </MemoryRouter>,
    );
    const draftScope = terminalScopes.mock.lastCall![0];
    const terminalBeforeCreation = terminalGroup("A", draftScope.sessionId);
    act(() =>
      useTerminalSurfaceStore
        .getState()
        .setSessionOpen(`session:A:${draftScope.sessionId}`, true),
    );
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "first question" } });
    fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    expect(create).toHaveBeenCalledTimes(1);
    expect(transport.send).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "next draft" } });
    const chat: ChatSpec = {
      id: "created-chat",
      session_id: "confirmed-runtime",
      user_id: "default",
      channel: "console",
      created_at: null,
      updated_at: null,
    };
    await act(async () => resolve(chat));
    await waitFor(() => expect(transport.send).toHaveBeenCalledTimes(1));
    expect(vi.mocked(transport.send).mock.calls[0][0]).toMatchObject({
      agentId: "A",
      chatId: "created-chat",
      runtimeSessionId: "confirmed-runtime",
    });
    expect(vi.mocked(transport.send).mock.calls[0][1]).toMatchObject({
      input: [{ content: [{ text: "first question" }] }],
    });
    expect(input).toHaveValue("next draft");
    expect(terminalScopes.mock.lastCall![0]).toMatchObject({
      sessionId: "conversation-next:created-chat",
      chatId: "created-chat",
    });
    expect(terminalGroup("A", "conversation-next:created-chat")).toBe(
      terminalBeforeCreation,
    );
    expect(
      useTerminalSurfaceStore.getState().openSessions[
        "session:A:conversation-next:created-chat"
      ],
    ).toBe(true);
    expect(onCreated).toHaveBeenCalledExactlyOnceWith(chat);
    expect(resolveRoute).not.toHaveBeenCalled();
    expect(screen.queryByText("resolving")).toBeNull();
    expect(view.container.querySelector("textarea")).toBe(input);
    expect(input).toHaveValue("next draft");
    expect(transport.resume).not.toHaveBeenCalled();
    view.unmount();
    resolveRoute.mockRestore();
  });

  it("shows the active background count during the first response of a newly created chat", async () => {
    const { transport } = setup();
    const list = vi.fn(async () => ({
      items: [
        {
          tool_call_id: "first-call",
          tool_name: "shell",
          session_id: "first-run-runtime",
          chat_id: "first-run-chat",
          agent_id: "A",
          status: "offloaded" as const,
          elapsed: 30,
          offload_remaining: null,
          kill_remaining: 90,
        },
      ],
      unassignedCount: 0,
    }));
    const create = vi.fn().mockResolvedValue({
      id: "first-run-chat",
      session_id: "first-run-runtime",
      user_id: "default",
      channel: "console",
    });
    const createRuntime = (target: ConversationSession) =>
      createConversationRuntime(target, {
        history: { readPage: () => new Promise(() => {}) },
        execution: transport,
        backgroundTasks: {
          list,
          getOutput: vi.fn(),
          readStream: vi.fn(),
          cancel: vi.fn(),
        },
      });
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "new", agentId: "A", draftId: "first-run" }}
        createRuntime={createRuntime}
        createDraft={(agentId) => createConversationDraft(agentId, create)}
        onOpenReference={vi.fn()}
      />,
    );
    try {
      expect(list).not.toHaveBeenCalled();
      fireEvent.change(view.container.querySelector("textarea")!, {
        target: { value: "first question" },
      });
      fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
      await screen.findByRole("button", { name: i18n.t("chat.stop") });
      const title = i18n.t("tool.control.bgQueue.title");
      const queue = await screen.findByRole("button", { name: `${title} · 1` });
      expect(queue.closest("header")).not.toBeNull();
      fireEvent.click(queue);
      expect(screen.getByRole("button", { name: "shell" })).toBeVisible();
    } finally {
      view.unmount();
    }
  });

  it("keeps the draft and blocks dispatch after creation returns an invalid chat identity", async () => {
    const { factory, transport } = setup();
    const create = vi.fn().mockResolvedValue({
      id: "   ",
      session_id: "shared",
      user_id: "default",
      channel: "console",
    });
    const onCreated = vi.fn();
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "new", agentId: "A", draftId: "invalid" }}
        createRuntime={factory}
        createDraft={(agentId) => createConversationDraft(agentId, create)}
        onCreated={onCreated}
        onOpenReference={vi.fn()}
      />,
    );
    try {
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "keep my question" } });
      fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
      await screen.findByText(i18n.t("chat.creationUnconfirmed"));
      expect(input).toHaveValue("keep my question");
      expect(create).toHaveBeenCalledOnce();
      expect(onCreated).not.toHaveBeenCalled();
      expect(transport.status).not.toHaveBeenCalled();
      expect(transport.send).not.toHaveBeenCalled();
    } finally {
      view.unmount();
    }
  });

  it("never dispatches from a creation that resolves after leaving the page", async () => {
    const { factory, transport } = setup();
    let resolve!: (chat: ChatSpec) => void;
    const create = vi.fn().mockReturnValue(
      new Promise<ChatSpec>((done) => {
        resolve = done;
      }),
    );
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "new", agentId: "A", draftId: "visit" }}
        createRuntime={factory}
        createDraft={(agentId) => createConversationDraft(agentId, create)}
        onOpenReference={vi.fn()}
      />,
    );
    fireEvent.change(view.container.querySelector("textarea")!, {
      target: { value: "question" },
    });
    fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    view.unmount();
    await act(async () =>
      resolve({
        id: "late-chat",
        session_id: "runtime",
        user_id: "default",
        channel: "console",
        created_at: null,
        updated_at: null,
      }),
    );
    expect(transport.send).not.toHaveBeenCalled();
  });
  it("releases the composer on acceptance and continues rendering the stream", async () => {
    const { factory, transport, source } = setup();
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "chat", session }}
        title="New chat"
        createRuntime={factory}
        onOpenReference={vi.fn()}
      />,
    );
    await screen.findByRole("textbox");
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "question" } });
    fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    await waitFor(() => expect(input).toHaveValue(""));
    expect(transport.send).toHaveBeenCalledTimes(1);
    expect(
      screen.getByRole("button", { name: /stop|停止/i }),
    ).toBeInTheDocument();
    await act(async () => {
      source.enqueue(
        new TextEncoder().encode(
          'data: {"object":"message","id":"answer","role":"assistant","content":[{"type":"text","text":"Live answer"}]}\n\n',
        ),
      );
    });
    expect(await screen.findByText("Live answer")).toBeInTheDocument();
    view.unmount();
    expect(vi.mocked(transport.send).mock.calls[0][2].aborted).toBe(true);
    expect(transport.stop).not.toHaveBeenCalled();
  });

  it("keeps stop details collapsed and retries the same turn without another send", async () => {
    const { factory, transport, source } = setup();
    vi.mocked(transport.stop)
      .mockRejectedValueOnce(new Error("network-probe"))
      .mockResolvedValueOnce({ stopped: true, tool_scope_incomplete: true });
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "chat", session }}
        createRuntime={factory}
        onOpenReference={vi.fn()}
      />,
    );
    try {
      fireEvent.change(view.container.querySelector("textarea")!, {
        target: { value: "question" },
      });
      fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
      const stopAction = { name: i18n.t("chat.stop") };
      const input = view.container.querySelector("textarea")!;
      const send = () =>
        screen.queryByRole("button", { name: i18n.t("chat.send") });
      await waitFor(() => {
        expect(input).toHaveValue("");
        expect(send()).toBeNull();
      });
      const initialStop = screen.getByRole("button", stopAction);
      expect(initialStop.closest("header")).toBeNull();
      const slot = initialStop.parentElement;
      fireEvent.change(input, { target: { value: "follow up" } });
      expect(send()?.parentElement).toBe(slot);
      expect(screen.getByRole("button", stopAction)).toBeEnabled();
      fireEvent.change(input, { target: { value: " " } });
      expect(send()).toBeNull();
      expect(screen.getByRole("button", stopAction).parentElement).toBe(slot);
      fireEvent.change(input, { target: { value: "follow up" } });
      fireEvent.click(screen.getByRole("button", stopAction));
      const details = await screen.findByText(
        i18n.t("chat.composer.stopDetails"),
      );
      expect(details.closest("details")).not.toHaveAttribute("open");
      fireEvent.click(details);
      expect(screen.getByText("network-probe")).toBeVisible();
      fireEvent.click(screen.getByRole("button", stopAction));
      await waitFor(() => expect(transport.stop).toHaveBeenCalledTimes(2));
      expect(screen.queryByText("network-probe")).toBeNull();
      expect(
        await screen.findByText(i18n.t("chat.composer.toolScopeIncomplete")),
      ).toBeVisible();
      expect(transport.send).toHaveBeenCalledOnce();
      expect(input).toHaveValue("follow up");
      expect(screen.getByRole("button", stopAction)).toBeInTheDocument();
      await act(async () => {
        source.enqueue(
          new TextEncoder().encode(
            'data: {"object":"response","status":"completed","output":[]}\n\n',
          ),
        );
        source.close();
      });
      await waitFor(() =>
        expect(screen.queryByRole("button", stopAction)).toBeNull(),
      );
    } finally {
      view.unmount();
    }
  });
  it("returns unknown without resending when response headers are lost", async () => {
    const { factory, transport } = setup();
    vi.mocked(transport.send).mockRejectedValue(new TypeError("offline"));
    const runtime = factory(session);
    expect(
      await submitForComposer(runtime, {
        input: [
          { role: "user", content: [{ type: "text", text: "question" }] },
        ],
      }),
    ).toEqual({ outcome: "unknown" });
    expect(transport.send).toHaveBeenCalledTimes(1);
    runtime.dispose();
  });
});

it("keeps the send accepted when local settings cleanup fails", async () => {
  const settings = await import(
    "../../features/conversation/runtime/submissionSettings"
  );
  const capture = vi
    .spyOn(settings, "captureSubmissionPreparation")
    .mockReturnValueOnce({
      prepare: async ({ payload }) => payload,
      settle: () => {
        throw new Error("storage unavailable");
      },
    });
  const { factory, transport } = setup();
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "send only once" } });
    fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    await waitFor(() => expect(transport.send).toHaveBeenCalledOnce());
    await waitFor(() => expect(input).toHaveValue(""));
    expect(screen.getByText(i18n.t("chat.receiptCleanupFailed"))).toBeVisible();
    expect(transport.send).toHaveBeenCalledOnce();
  } finally {
    view.unmount();
    capture.mockRestore();
  }
});

it("consumes the selected mode only after matching history confirms a lost response", async () => {
  const settings = await import(
    "../../features/conversation/runtime/submissionSettings"
  );
  const actual = await vi.importActual<typeof settings>(
    "../../features/conversation/runtime/submissionSettings",
  );
  const capture = vi
    .spyOn(settings, "captureSubmissionPreparation")
    .mockImplementation(actual.captureSubmissionPreparation);
  const thinking = "qwenpaw-thinking:A:conversation-next:chat";
  const directory = "qwenpaw-session-project-dir:A:conversation-next:chat";
  sessionStorage.setItem(thinking, JSON.stringify({ "": { level: "high" } }));
  sessionStorage.setItem(directory, "/original");
  const fetchState = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(async (url) =>
      String(url).includes("/loops/status")
        ? Response.json({ state: "idle", mode: null })
        : Response.json({
            transcription_provider_type: "disabled",
            provider_id: "host",
            model: "default",
          }),
    );
  const { transport, steer } = setup();
  vi.mocked(transport.send).mockRejectedValueOnce(new TypeError("offline"));
  const readPage = vi.fn().mockResolvedValue({ messages: [], has_more: false });
  const runtime = createConversationRuntime(session, {
    execution: transport,
    steer,
    history: { readPage },
  });
  const view = await renderWithComposer(
    <ChatNext
      target={{ kind: "chat", session }}
      createRuntime={() => runtime}
    />,
  );
  try {
    const selector = await screen.findByRole("button", {
      name: i18n.t("loop.selectorAria"),
    });
    await waitFor(() => expect(selector).toBeEnabled());
    fireEvent.click(selector);
    fireEvent.click(await screen.findByRole("option", { name: "Goal" }));
    const send = (value: string) => {
      fireEvent.change(view.container.querySelector("textarea")!, {
        target: { value },
      });
      fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    };
    send("solve this");
    await waitFor(() =>
      expect(runtime.read.getSnapshot().execution.submission?.outcome).toBe(
        "unknown",
      ),
    );
    const receipt = runtime.read.getSnapshot().execution.submission!.requestId;
    const refresh = async (id: string) => {
      readPage.mockResolvedValueOnce({
        messages: [
          {
            role: "user",
            id: "stored",
            content: "/goal solve this",
            metadata: {
              qwenpaw_client_message_id: id,
              qwenpaw_turn_state: { status: "completed" },
            },
          },
        ],
        has_more: false,
      });
      await act(async () => {
        await runtime.read.refresh();
      });
    };
    expect(vi.mocked(transport.send).mock.calls[0][1]).toMatchObject({
      request_context: {
        session_thinking: { level: "high" },
        session_project_dirs: [{ path: "/original", label: null }],
      },
    });
    sessionStorage.setItem(directory, "/later");
    expect(
      screen.getByRole("button", { name: i18n.t("chat.reconnect") }),
    ).toBeEnabled();
    expect(
      screen.queryByRole("button", { name: i18n.t("chat.refreshLoop") }),
    ).toBeNull();
    await refresh("other");
    expect(sessionStorage.getItem(thinking)).toContain("high");
    expect(runtime.read.getSnapshot().execution.submission?.outcome).toBe(
      "unknown",
    );
    expect(transport.send).toHaveBeenCalledOnce();
    await refresh(receipt);
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: i18n.t("loop.selectorAria") }),
      ).toBeEnabled(),
    );
    expect(
      screen.getByRole("button", { name: i18n.t("loop.selectorAria") }),
    ).toHaveValue("default");
    expect(transport.send).toHaveBeenCalledOnce();
    expect(sessionStorage.getItem(thinking)).toBe("{}");
    expect(sessionStorage.getItem(directory)).toBe("/later");
    send("follow up");
    await waitFor(() => expect(transport.send).toHaveBeenCalledTimes(2));
    expect(vi.mocked(transport.send).mock.calls[1][1]).toMatchObject({
      input: [{ role: "user", content: [{ type: "text", text: "follow up" }] }],
    });
  } finally {
    view.unmount();
    fetchState.mockRestore();
    capture.mockRestore();
    sessionStorage.removeItem(thinking);
    sessionStorage.removeItem(thinking + ":active");
    sessionStorage.removeItem(directory);
  }
});

it.each(["composer", "plugin"])(
  "applies the selected mode to the %s send path",
  async (source) => {
    const fetchState = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (url) =>
        String(url).includes("/loops/status")
          ? Response.json({ state: "idle", mode: null })
          : Response.json({ transcription_provider_type: "disabled" }),
      );
    const { factory, transport } = setup();
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    try {
      const selector = screen.getByRole("button", {
        name: i18n.t("loop.selectorAria"),
      });
      await waitFor(() => expect(selector).not.toBeDisabled());
      fireEvent.click(selector);
      fireEvent.click(await screen.findByRole("option", { name: "Goal" }));
      if (source === "composer") {
        fireEvent.change(view.container.querySelector("textarea")!, {
          target: { value: "solve this" },
        });
        fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
      } else {
        await act(async () => {
          await submitChat("test", {
            agentId: "A",
            sessionId: "chat",
            query: "solve this",
          });
        });
      }
      await waitFor(() => expect(transport.send).toHaveBeenCalledOnce());
      expect(vi.mocked(transport.send).mock.calls[0][1]).toMatchObject({
        input: [
          {
            role: "user",
            content: [{ type: "text", text: "/goal solve this" }],
          },
        ],
      });
      expect(
        screen.queryByRole("button", { name: i18n.t("loop.selectorAria") }),
      ).toBeNull();
    } finally {
      view.unmount();
      fetchState.mockRestore();
    }
  },
);

it.each(["composer", "plugin"])(
  "routes a running %s input to steer without starting another execution",
  async (source) => {
    const { factory, transport, steer } = setup();
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    try {
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "/goal first" } });
      fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
      await waitFor(() => expect(transport.send).toHaveBeenCalledOnce());
      await waitFor(() => expect(input).toHaveValue(""));
      steer.status.mockResolvedValue({
        scope: "steer-scope",
        turn_id: "active-turn",
        can_steer: true,
        needs_sync: true,
        receipts: [],
      });
      if (source === "composer") {
        fireEvent.change(input, { target: { value: "additional direction" } });
        fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
      } else {
        await act(async () => {
          await submitChat("plugin", {
            agentId: "A",
            sessionId: "chat",
            query: "additional direction",
          });
        });
      }
      await waitFor(() => expect(steer.submit).toHaveBeenCalledOnce());
      expect(steer.submit).toHaveBeenCalledWith(
        session,
        expect.objectContaining({
          turn_id: "active-turn",
          content: [{ type: "text", text: "additional direction" }],
        }),
        expect.any(AbortSignal),
      );
      expect(transport.send).toHaveBeenCalledOnce();
      await screen.findByRole("complementary", {
        name: i18n.t("chat.steer.receipts"),
      });
      expect(input).toHaveValue("");
    } finally {
      view.unmount();
    }
  },
);

it.each(["composer", "plugin"])(
  "rejects a %s steer when the active turn changes and preserves editor content",
  async (source) => {
    const { factory, transport, steer } = setup();
    const active = {
      scope: "steer-scope",
      turn_id: "A",
      can_steer: true,
      needs_sync: true,
      receipts: [],
    };
    steer.status.mockResolvedValue(active);
    const upload = vi
      .spyOn(chatApi, "uploadFile")
      .mockResolvedValue({ url: "stored-image", file_name: "diagram.png" });
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    try {
      await waitFor(() => expect(steer.status).toHaveBeenCalled());
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "for A" } });
      fireEvent.change(screen.getByLabelText(/添加附件|add attachment/i), {
        target: {
          files: [new File(["image"], "diagram.png", { type: "image/png" })],
        },
      });
      const send = screen.getByRole("button", { name: /send|发送/i });
      await waitFor(() => expect(send).not.toBeDisabled());
      vi.mocked(transport.status).mockResolvedValue({ status: "running" });
      steer.status.mockResolvedValue({ ...active, turn_id: "B" });
      // A focus refresh can observe B while execution admission is still pending.
      vi.mocked(transport.status).mockImplementationOnce(async () => {
        window.dispatchEvent(new Event("focus"));
        await Promise.resolve();
        return { status: "running" };
      });
      const retained =
        source === "composer" ? "edited for A\n/tmp/app.ts:7-9" : "for A";
      if (source === "composer") {
        fireEvent.click(send);
        expect(input).not.toBeDisabled();
        fireEvent.change(input, { target: { value: retained } });
      } else {
        await act(async () => {
          await expect(
            submitChat("plugin", {
              agentId: "A",
              sessionId: "chat",
              query: "plugin for A",
            }),
          ).rejects.toThrow();
        });
      }
      await screen.findByText(i18n.t("chat.steer.targetChanged"));
      expect(steer.submit).not.toHaveBeenCalled();
      expect(transport.send).not.toHaveBeenCalled();
      expect(input).toHaveValue(retained);
      if (source === "composer")
        await screen.findByRole("button", { name: "app.ts · 7–9" });
      await waitFor(() => expect(send).not.toBeDisabled());
      fireEvent.click(send);
      await waitFor(() => expect(steer.submit).toHaveBeenCalledOnce());
      expect(steer.submit.mock.calls[0][1]).toMatchObject({
        turn_id: "B",
        content: [
          { type: "text", text: retained },
          { type: "image", image_url: "stored-image" },
        ],
      });
      expect(upload).toHaveBeenCalledOnce();
    } finally {
      view.unmount();
      upload.mockRestore();
    }
  },
);

it("discovers a backend run during admission and resumes its display after an accepted steer", async () => {
  const { factory, transport, steer } = setup();
  const upload = vi
    .spyOn(chatApi, "uploadFile")
    .mockResolvedValue({ url: "stored-image", file_name: "diagram.png" });
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    vi.mocked(transport.status).mockResolvedValue({ status: "running" });
    vi.mocked(transport.resume).mockResolvedValue(
      new Response('data: {"object":"response","status":"completed"}\n\n'),
    );
    steer.status.mockResolvedValue({
      scope: "steer-scope",
      turn_id: "active-turn",
      can_steer: true,
      needs_sync: true,
      receipts: [],
    });
    fireEvent.change(view.container.querySelector("textarea")!, {
      target: { value: "continue this run" },
    });
    fireEvent.change(screen.getByLabelText(/添加附件|add attachment/i), {
      target: {
        files: [new File(["image"], "diagram.png", { type: "image/png" })],
      },
    });
    const send = screen.getByRole("button", { name: /send|发送/i });
    await waitFor(() => expect(send).not.toBeDisabled());
    fireEvent.click(send);
    await waitFor(() => expect(steer.submit).toHaveBeenCalledOnce());
    await waitFor(() => expect(transport.resume).toHaveBeenCalledOnce());
    expect(transport.send).not.toHaveBeenCalled();
    expect(steer.submit.mock.calls[0][1].content).toEqual([
      { type: "text", text: "continue this run" },
      { type: "image", image_url: "stored-image" },
    ]);
  } finally {
    view.unmount();
    upload.mockRestore();
  }
});

it("reuses the queue id when the receipt lookup returns no admission", async () => {
  const { factory } = setup();
  const submit = vi
    .spyOn(chatApi, "submitChatInput")
    .mockRejectedValueOnce(new Error("connection interrupted"))
    .mockResolvedValue({ disposition: "followup_queued", status: "pending" });
  const receipts = vi
    .spyOn(chatApi, "getInputReceipts")
    .mockRejectedValueOnce(new Error("lookup unavailable"))
    .mockResolvedValueOnce([null])
    .mockResolvedValue([{ disposition: "followup_queued", status: "pending" }]);
  const queue = vi.spyOn(chatApi, "getChatQueue").mockImplementation(async () =>
    submit.mock.calls.slice(1).map(([, id]) => ({
      input_id: id,
      status: "pending" as const,
      text: "Next task",
      attachments: [],
      received_at: "2026-12-28T10:00:00Z",
    })),
  );
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "Next task" } });
    const add = () =>
      fireEvent.keyDown(
        view.container.querySelector("[data-lexical-editor]")!,
        { key: "Enter", ctrlKey: true },
      );
    for (const message of ["connection interrupted", "lookup unavailable"]) {
      add();
      await screen.findByText(message);
      expect(submit).toHaveBeenCalledTimes(1);
      expect(input).toHaveValue("Next task");
    }
    add();
    await waitFor(() => expect(input).toHaveValue(""));
    expect(submit).toHaveBeenCalledTimes(2);
    expect(submit.mock.calls[1][1]).toBe(submit.mock.calls[0][1]);
    expect(screen.queryByText("lookup unavailable")).toBeNull();
    await act(async () => {
      await import("../Chat/components/ChatSenderTabsPanel");
    });
    await screen.findByRole("button", {
      name: i18n.t("chat.queue.title") + " 1",
    });
    fireEvent.change(input, { target: { value: "Next task" } });
    await waitFor(() => expect(input).toHaveValue("Next task"));
    add();
    await waitFor(() => expect(submit).toHaveBeenCalledTimes(3));
    expect(submit.mock.calls[2][1]).not.toBe(submit.mock.calls[0][1]);
  } finally {
    view.unmount();
    useMessageQueueStore.getState().clear(session.chatId);
    submit.mockRestore();
    receipts.mockRestore();
    queue.mockRestore();
  }
});

it("checks the original queue receipt before approval settings reload", async () => {
  const { factory } = setup();
  const visit = () =>
    createConversationActivation(
      { kind: "chat", session },
      { createRuntime: factory },
    );
  const submit = vi
    .spyOn(chatApi, "submitChatInput")
    .mockRejectedValue(new Error("lost response"));
  const receipts = vi
    .spyOn(chatApi, "getInputReceipts")
    .mockResolvedValue([{ disposition: "followup_queued", status: "pending" }]);
  let active = visit();
  try {
    await expect(active.enqueueInput("busy", [], "AUTO")).rejects.toThrow(
      "lost response",
    );
    active.dispose();
    active = visit();
    const original = submit.mock.calls[0][1];
    await expect(active.enqueueInput("busy", [])).resolves.toEqual({
      outcome: "accepted",
      queuedId: original,
    });
    expect(receipts).toHaveBeenCalledWith("chat", [original], "A");
    expect(submit).toHaveBeenCalledTimes(1);
  } finally {
    active.dispose();
    submit.mockRestore();
    receipts.mockRestore();
  }
});

it.each(["accepted", "missing", "offline", "late"])(
  "reconciles queue input across chat visits (%s)",
  async (scenario) => {
    const { factory } = setup();
    const accepted = {
      disposition: "followup_queued",
      status: "completed",
    } as const;
    let finish!: () => void;
    const submit = vi
      .spyOn(chatApi, "submitChatInput")
      .mockResolvedValue(accepted);
    if (scenario === "late")
      submit.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = () => resolve(accepted);
          }),
      );
    else submit.mockRejectedValueOnce(new Error("lost response"));
    const receipts = vi
      .spyOn(chatApi, "getInputReceipts")
      .mockResolvedValue([accepted]);
    if (scenario === "missing") receipts.mockResolvedValueOnce([null]);
    if (scenario === "offline")
      receipts.mockRejectedValueOnce(new Error("offline"));
    const queue = vi.spyOn(chatApi, "getChatQueue").mockResolvedValue([]);
    const chat = (chatId: string) => (
      <ChatNext
        draftVisit="queue"
        target={{ kind: "chat", session: { ...session, chatId } }}
        createRuntime={factory}
      />
    );
    const id = "queue-" + scenario;
    const view = await renderWithComposer(chat(id));
    const input = () => view.container.querySelector("textarea")!;
    const type = () => fireEvent.change(input(), { target: { value: id } });
    const add = () =>
      fireEvent.keyDown(
        view.container.querySelector("[data-lexical-editor]")!,
        { key: "Enter", ctrlKey: true },
      );
    const cleared = () => waitFor(() => expect(input()).toHaveValue(""));
    try {
      type();
      add();
      await waitFor(() => expect(submit).toHaveBeenCalledTimes(1));
      const original = submit.mock.calls[0][1];
      if (scenario !== "late") await screen.findByText("lost response");
      view.rerender(chat(id + "-other"));
      await screen.findByRole("textbox");
      if (scenario === "late") await act(async () => finish());
      if (scenario === "accepted") {
        type();
        add();
        await cleared();
        expect(submit.mock.calls[1][1]).not.toBe(original);
        expect(receipts).not.toHaveBeenCalled();
      }
      view.rerender(chat(id));
      await screen.findByRole("textbox");
      expect(input()).toHaveValue(id);
      add();
      if (scenario === "offline") {
        await screen.findByText("offline");
        expect(input()).toHaveValue(id);
        expect(submit).toHaveBeenCalledTimes(1);
        add();
      }
      await cleared();
      expect(receipts).toHaveBeenLastCalledWith(id, [original], "A");
      expect(submit).toHaveBeenCalledTimes(
        ["accepted", "missing"].includes(scenario) ? 2 : 1,
      );
      if (scenario === "missing")
        expect(submit.mock.calls[1][1]).toBe(original);
      if (scenario === "accepted") {
        view.rerender(chat(id + "-other"));
        await screen.findByRole("textbox");
        view.rerender(chat(id));
        await screen.findByRole("textbox");
        expect(input()).toHaveValue("");
        type();
        add();
        await waitFor(() => expect(submit).toHaveBeenCalledTimes(3));
        expect(submit.mock.calls[2][1]).not.toBe(original);
        await cleared();
      }
    } finally {
      view.unmount();
      submit.mockRestore();
      receipts.mockRestore();
      queue.mockRestore();
    }
  },
);

it("reconciles a lost queue response before retrying a fast follow-up", async () => {
  const { factory, transport } = setup();
  const submit = vi
    .spyOn(chatApi, "submitChatInput")
    .mockRejectedValue(new Error("lost response"));
  const receipts = vi
    .spyOn(chatApi, "getInputReceipts")
    .mockResolvedValue([
      { disposition: "followup_queued", status: "completed" },
    ]);
  const queue = vi.spyOn(chatApi, "getChatQueue").mockResolvedValue([]);
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "Next task" } });
    const add = () =>
      fireEvent.keyDown(
        view.container.querySelector("[data-lexical-editor]")!,
        { key: "Enter", ctrlKey: true },
      );
    add();
    await screen.findByText("lost response");
    add();
    await waitFor(() => expect(input).toHaveValue(""));
    expect(submit).toHaveBeenCalledTimes(1);
    expect(receipts).toHaveBeenCalledWith(
      "chat",
      [submit.mock.calls[0][1]],
      "A",
    );
    await waitFor(() => expect(transport.resume).toHaveBeenCalled());
  } finally {
    view.unmount();
    submit.mockRestore();
    receipts.mockRestore();
    queue.mockRestore();
  }
});

it("retains known queue rows on read failure and retries without opening the panel", async () => {
  const { factory } = setup();
  const queue = vi.spyOn(chatApi, "getChatQueue").mockResolvedValue([
    {
      input_id: "parked",
      status: "paused",
      text: "Parked task",
      attachments: [],
      received_at: "2026-12-28T10:00:00Z",
    },
  ]);
  const receipts = vi
    .spyOn(chatApi, "getInputReceipts")
    .mockResolvedValue([{ disposition: "followup_queued", status: "paused" }]);
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    await screen.findByText("Parked task");
    await waitFor(() => expect(receipts).toHaveBeenCalled());
    const toggle = screen.getByRole("button", {
      name: i18n.t("chat.queue.title") + " 1",
    });
    fireEvent.click(toggle);
    queue.mockRejectedValueOnce(new Error("offline"));
    fireEvent(document, new Event("visibilitychange"));
    await screen.findByText(i18n.t("chat.queue.readFailed"));
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText(i18n.t("chat.queue.paused"))).toBeVisible();
    fireEvent.click(
      screen.getByRole("button", {
        name: i18n.t("common.retry") + " · " + i18n.t("chat.queue.title"),
      }),
    );
    await waitFor(() =>
      expect(screen.queryByText(i18n.t("chat.queue.readFailed"))).toBeNull(),
    );
    fireEvent.click(toggle);
    expect(screen.getByText("Parked task")).toBeVisible();
  } finally {
    view.unmount();
    useMessageQueueStore.getState().clear(session.chatId);
    queue.mockRestore();
    receipts.mockRestore();
  }
});

it("queues a follow-up on the host without steering or starting another stream", async () => {
  const { factory, transport, steer } = setup();
  const submit = vi.spyOn(chatApi, "submitChatInput").mockResolvedValue({
    disposition: "followup_queued",
    status: "pending",
  });
  const receipts = vi
    .spyOn(chatApi, "getInputReceipts")
    .mockResolvedValue([{ disposition: "followup_queued", status: "pending" }]);
  const queue = vi
    .spyOn(chatApi, "getChatQueue")
    .mockImplementation(async () =>
      submit.mock.calls.length === 0
        ? []
        : [
            {
              input_id: submit.mock.calls[0][1],
              status: "pending",
              text: "Process the next report",
              attachments: [],
              received_at: "2026-12-28T10:00:00Z",
            },
          ],
    );
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "Process the next report" } });
    expect(
      screen.queryByRole("button", { name: i18n.t("chat.queue.add") }),
    ).toBeNull();
    expect(
      screen.queryByRole("list", { name: i18n.t("chat.queue.waitingList") }),
    ).toBeNull();
    fireEvent.keyDown(view.container.querySelector("[data-lexical-editor]")!, {
      key: "Enter",
      metaKey: true,
    });
    await within(
      await screen.findByRole("list", {
        name: i18n.t("chat.queue.waitingList"),
      }),
    ).findByText("Process the next report");
    expect(transport.resume).not.toHaveBeenCalled();
    queue.mockResolvedValue([]);
    receipts.mockResolvedValue([
      { disposition: "followup_queued", status: "completed" },
    ]);
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.queue.title") + " 1" }),
    );
    await waitFor(() => expect(transport.resume).toHaveBeenCalled(), {
      timeout: 4000,
    });
    expect(input).toHaveValue("");
    expect(submit).toHaveBeenCalledExactlyOnceWith(
      "chat",
      expect.any(String),
      [{ type: "text", text: "Process the next report" }],
      "A",
      expect.objectContaining({ intent: "follow_up" }),
    );
    expect(steer.submit).not.toHaveBeenCalled();
    expect(transport.send).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("button", { name: i18n.t("chat.queue.title") + " 1" }),
    ).toBeNull();
  } finally {
    view.unmount();
    receipts.mockRestore();
    submit.mockRestore();
    queue.mockRestore();
  }
});

it("sends only the body of /queue as an explicit follow-up", async () => {
  const { factory, steer, transport } = setup();
  const parse = vi.spyOn(chatApi, "parseSessionCommand").mockResolvedValue({
    action: "follow_up",
    text: "Queue this report",
  });
  const submit = vi.spyOn(chatApi, "submitChatInput").mockResolvedValue({
    disposition: "followup_queued",
    status: "pending",
  });
  const queue = vi.spyOn(chatApi, "getChatQueue").mockResolvedValue([]);
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "/queue Queue this report" } });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("chat.send") }));
    await waitFor(() => expect(submit).toHaveBeenCalledOnce());
    expect(submit).toHaveBeenCalledWith(
      "chat",
      expect.any(String),
      [{ type: "text", text: "Queue this report" }],
      "A",
      expect.objectContaining({ intent: "follow_up" }),
    );
    expect(transport.send).not.toHaveBeenCalled();
    expect(steer.submit).not.toHaveBeenCalled();
    await waitFor(() => expect(input).toHaveValue(""));
  } finally {
    view.unmount();
    queue.mockRestore();
    submit.mockRestore();
    parse.mockRestore();
  }
});

it("hides context management while typing in an empty conversation", async () => {
  const { factory } = setup([]);
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    expect(view.container.querySelector("[data-usage-compact]")).toBeNull();
    fireEvent.change(view.container.querySelector("textarea")!, {
      target: { value: "draft" },
    });
    expect(view.container.querySelector("[data-usage-compact]")).toBeNull();
  } finally {
    view.unmount();
  }
});

function openUsagePanel() {
  const trigger = screen.getByTitle(
    i18n.t("chat.turnUsagePopover.manageContext"),
  );
  fireEvent.click(trigger);
  return screen.getByRole("dialog", {
    name: i18n.t("chat.turnUsagePopover.manageContext"),
  });
}

it("shows the selected conversation's historical context and cache usage beside the input", async () => {
  const { factory } = setup([
    {
      id: "usage-answer",
      role: "assistant",
      content: "answer with usage",
      metadata: {
        qwenpaw_turn_usage: {
          usage: {
            model_name: "usage-model",
            total_tokens: 42,
            prompt_tokens: 30,
            completion_tokens: 12,
            session_cache_observed: true,
            session_cache_read_tokens: 50,
            session_cache_eligible_input_tokens: 100,
          },
          context_usage: {
            estimated_tokens: 200,
            max_input_length: 1000,
            context_usage_ratio: 20,
          },
        },
      },
    },
  ]);
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  await screen.findByText("answer with usage");
  const summary = screen.getByTitle(
    i18n.t("chat.turnUsagePopover.manageContext"),
  );
  expect(summary).toHaveTextContent("20%");
  expect(summary).toHaveTextContent("42 tokens");
  const panel = openUsagePanel();
  expect(panel).toHaveTextContent("usage-model");
  expect(panel).toHaveTextContent("50%");
  expect(within(panel).getByRole("progressbar")).toHaveAttribute("value", "20");
  view.unmount();
});

it.each(["/compact", "/new"] as const)(
  "sends %s through the conversation owner while retaining the editor draft",
  async (command) => {
    const { factory, transport } = setup([
      {
        id: "usage",
        role: "assistant",
        content: "existing answer",
        metadata: { qwenpaw_turn_usage: { usage: { total_tokens: 10 } } },
      },
    ]);
    vi.mocked(transport.send).mockResolvedValue(
      new Response('data: {"object":"response","status":"completed"}\n\n'),
    );
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "unfinished draft" } });
    const button = within(openUsagePanel()).getByRole("button", {
      name: i18n.t(
        command === "/compact"
          ? "chat.turnUsagePopover.compact"
          : "chat.turnUsagePopover.new",
      ),
    });
    await waitFor(() => expect(button).not.toBeDisabled());
    fireEvent.click(button);
    await waitFor(() => expect(transport.send).toHaveBeenCalledOnce());
    expect(vi.mocked(transport.send).mock.calls[0][0]).toMatchObject(session);
    expect(vi.mocked(transport.send).mock.calls[0][1]).toMatchObject({
      input: [{ role: "user", content: [{ type: "text", text: command }] }],
    });
    expect(input).toHaveValue("unfinished draft");
    view.unmount();
  },
);

it.each(["idle", "running", "offline"])(
  "rechecks context commands after a resumed stream ends (%s)",
  async (outcome) => {
    const { factory, transport, steer } = setup([
      {
        id: "usage",
        role: "assistant",
        content: "saved reply",
        metadata: { qwenpaw_turn_usage: { usage: { total_tokens: 10 } } },
      },
    ]);
    const status = vi.mocked(transport.status);
    status.mockResolvedValueOnce({ status: "running" });
    if (outcome === "offline")
      status.mockRejectedValueOnce(new Error("offline"));
    else
      status.mockResolvedValueOnce({
        status: outcome === "running" ? "running" : "idle",
      });
    vi.mocked(transport.resume).mockResolvedValueOnce(
      new Response('data: {"object":"response","status":"completed"}\n\n'),
    );
    const view = await renderWithComposer(
      <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
    );
    try {
      await waitFor(() => expect(transport.resume).toHaveBeenCalledOnce());
      await waitFor(() => expect(status).toHaveBeenCalledTimes(2));
      const button = within(openUsagePanel()).getByRole("button", {
        name: i18n.t("chat.turnUsagePopover.compact"),
      });
      if (outcome === "idle") await waitFor(() => expect(button).toBeEnabled());
      else {
        expect(button).toBeDisabled();
        fireEvent.click(
          screen.getByRole("button", { name: i18n.t("common.refresh") }),
        );
        await waitFor(() => expect(status).toHaveBeenCalledTimes(3));
        await waitFor(() => expect(button).toBeEnabled());
      }
      expect(transport.resume).toHaveBeenCalledOnce();
      expect(transport.send).not.toHaveBeenCalled();
      expect(steer.submit).not.toHaveBeenCalled();
    } finally {
      view.unmount();
    }
  },
);

it("rejects a context command when a new backend run is discovered instead of steering it", async () => {
  const { factory, transport, steer } = setup([
    {
      id: "usage",
      role: "assistant",
      content: "existing answer",
      metadata: { qwenpaw_turn_usage: { usage: { total_tokens: 10 } } },
    },
  ]);
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  const compact = () =>
    within(openUsagePanel()).getByRole("button", {
      name: i18n.t("chat.turnUsagePopover.compact"),
    });
  const button = compact();
  await waitFor(() => expect(button).not.toBeDisabled());
  vi.mocked(transport.status).mockResolvedValue({ status: "running" });
  fireEvent.click(button);
  await screen.findByText(i18n.t("chat.contextCommandRejected"));
  expect(transport.send).not.toHaveBeenCalled();
  expect(steer.submit).not.toHaveBeenCalled();
  expect(compact()).toBeDisabled();
  vi.mocked(transport.status).mockResolvedValue({ status: "idle" });
  fireEvent.click(
    screen.getByRole("button", { name: i18n.t("common.refresh") }),
  );
  await waitFor(() => expect(transport.status).toHaveBeenCalledTimes(3));
  expect(
    screen.getByRole("button", {
      name: i18n.t("chat.turnUsagePopover.compact"),
    }),
  ).toBeEnabled();
  expect(transport.send).not.toHaveBeenCalled();
  expect(steer.submit).not.toHaveBeenCalled();
  view.unmount();
});

it("renders response-level fallback and omitted-media notices without adding historical messages", async () => {
  const { factory, transport } = setup();
  vi.mocked(transport.send).mockResolvedValue(
    new Response(
      `data: ${JSON.stringify({
        object: "response",
        id: "notice-response",
        status: "completed",
        metadata: {
          qwenpaw_model_fallbacks: [
            {
              type: "model_fallback",
              from_provider_id: "provider-A",
              from_model_id: "model-A",
              to_provider_id: "provider-B",
              to_model_id: "model-B",
              reason_kind: "capacity",
            },
          ],
          qwenpaw_media_omitted: { count: 2, reason: "provider limit" },
        },
      })}\n\n`,
    ),
  );
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  fireEvent.change(view.container.querySelector("textarea")!, {
    target: { value: "question" },
  });
  fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
  await screen.findByText(/provider-B:model-B/);
  expect(screen.getByText(/provider limit/)).toBeVisible();
  expect(
    view.container.querySelectorAll('article[data-role="system"]'),
  ).toHaveLength(0);
  view.unmount();
});

it.each([
  "unknown",
  "confirmed",
  "confirmed-in-dialog",
  "accepted-in-dialog",
  "ambiguous",
])(
  "handles idle abandonment with a %s submission without stop or resend",
  async (outcome) => {
    localStorage.removeItem("qwenpaw_conversation_version");
    const { transport, steer } = setup();
    vi.mocked(transport.send).mockRejectedValue(new TypeError("lost headers"));
    const readPage = vi
      .fn()
      .mockResolvedValue({ messages: [], has_more: false });
    const runtime = createConversationRuntime(session, {
      execution: transport,
      steer,
      history: { readPage },
    });
    await submitForComposer(runtime, {
      input: [{ role: "user", content: "question" }],
    });
    const existingRuntime = () => runtime;
    const readStatus = vi.fn().mockResolvedValue("idle");
    const resolveHistory = async (running = false) => {
      const statuses = running
        ? ["running"]
        : outcome === "ambiguous"
        ? ["completed", "running"]
        : ["completed"];
      readPage.mockResolvedValueOnce({
        messages: statuses.map((status, index) => ({
          id: `persisted-${index}`,
          role: "user",
          content: "question",
          metadata: {
            qwenpaw_client_message_id:
              runtime.read.getSnapshot().execution.submission?.requestId,
            qwenpaw_turn_state: { status },
          },
        })),
        has_more: false,
      });
      await runtime.read.refresh();
      return "idle";
    };
    if (outcome === "confirmed" || outcome === "ambiguous") {
      readStatus.mockImplementationOnce(() => resolveHistory());
    }
    const view = await renderWithComposer(
      <ConversationVersionHost scope={session} readStatus={readStatus}>
        {(version) =>
          version === "next" ? (
            <ChatNext
              target={{ kind: "chat", session }}
              createRuntime={existingRuntime}
            />
          ) : (
            <div>legacy after explicit abandonment</div>
          )
        }
      </ConversationVersionHost>,
    );
    try {
      fireEvent.click(
        screen.getByRole("button", { name: i18n.t("chat.switchLegacy") }),
      );
      fireEvent.click(
        await screen.findByRole("button", {
          name: i18n.t("chat.versionAbandon"),
        }),
      );
      if (outcome === "accepted-in-dialog") {
        await screen.findByRole("button", { name: i18n.t("common.confirm") });
        await act(async () => {
          await resolveHistory(true);
        });
        await waitFor(() =>
          expect(conversationActivity.isFrozen()).toBe(false),
        );
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
        expect(runtime.read.getSnapshot().execution).toMatchObject({
          submission: { outcome: "accepted" },
          tracking: "unresolved",
        });
        const change = screen.getByRole("button", {
          name: i18n.t("chat.switchLegacy"),
        });
        fireEvent.click(change);
        await screen.findByText(
          i18n.t("chat.versionSwitch.unresolved-submission"),
        );
        expect(
          screen.queryByRole("button", { name: i18n.t("chat.versionAbandon") }),
        ).toBeNull();
        expect(readStatus).toHaveBeenCalledOnce();
        await act(async () => {
          await resolveHistory();
        });
        fireEvent.click(change);
        await screen.findByText("legacy after explicit abandonment");
        expect(readStatus).toHaveBeenCalledTimes(2);
        expect(transport.send).toHaveBeenCalledOnce();
        expect(transport.stop).not.toHaveBeenCalled();
        expect(transport.resume).not.toHaveBeenCalled();
        return;
      }
      if (outcome === "confirmed-in-dialog") {
        await screen.findByRole("button", { name: i18n.t("common.confirm") });
        await act(async () => {
          await resolveHistory();
        });
      }
      if (outcome === "confirmed" || outcome === "confirmed-in-dialog") {
        await waitFor(() =>
          expect(conversationActivity.isFrozen()).toBe(false),
        );
        expect(readStatus).toHaveBeenCalledOnce();
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
        expect(
          screen.queryByText("legacy after explicit abandonment"),
        ).toBeNull();
        expect(screen.getByRole("textbox")).toBeInTheDocument();
        expect(runtime.read.getSnapshot().execution).toMatchObject({
          submission: { outcome: "accepted" },
          tracking: "settled",
        });
      } else {
        fireEvent.click(
          await screen.findByRole("button", { name: i18n.t("common.confirm") }),
        );
        await screen.findByText("legacy after explicit abandonment");
        expect(readStatus).toHaveBeenCalledTimes(2);
        expect(runtime.read.getSnapshot().execution.submission?.outcome).toBe(
          "unknown",
        );
      }
      expect(transport.send).toHaveBeenCalledOnce();
      expect(transport.stop).not.toHaveBeenCalled();
      expect(transport.resume).not.toHaveBeenCalled();
    } finally {
      view.unmount();
      localStorage.removeItem("qwenpaw_conversation_version");
    }
  },
);

it("keeps welcome hidden during pending and failed history, then reveals it only after an empty retry", async () => {
  let rejectHistory!: (error: Error) => void;
  const pending = new Promise<never>((_, reject) => {
    rejectHistory = reject;
  });
  const readPage = vi
    .fn()
    .mockReturnValueOnce(pending)
    .mockResolvedValue({ messages: [], has_more: false });
  const { transport, steer } = setup();
  const welcome = vi.fn(() => <button>Verified empty welcome</button>);
  const registration = chatExtensions.setScalar(
    "empty-check",
    "welcome.render",
    welcome,
  );
  const factory = (target: ConversationSession) =>
    createConversationRuntime(target, {
      history: { readPage },
      execution: transport,
      steer,
    });
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    expect(welcome).not.toHaveBeenCalled();
    await act(async () => rejectHistory(new Error("History unavailable")));
    const error = await screen.findByText(i18n.t("chat.historyUnavailable"));
    expect(welcome).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("button", { name: "Verified empty welcome" }),
    ).toBeNull();
    fireEvent.click(
      within(error.closest('[role="alert"]') as HTMLElement).getByRole(
        "button",
        {
          name: i18n.t("chat.historyReload"),
        },
      ),
    );
    await screen.findByRole("button", { name: "Verified empty welcome" });
    expect(readPage).toHaveBeenCalledTimes(2);
    expect(transport.send).not.toHaveBeenCalled();
  } finally {
    view.unmount();
    registration.dispose();
  }
});

it("ignores a late history retry after switching agents", async () => {
  const { transport, steer } = setup();
  const page = (content: string) => ({
    messages: [{ id: "same-id", role: "user", content }],
    has_more: false,
  });
  let finish!: (result: ReturnType<typeof page>) => void;
  const retry = new Promise<ReturnType<typeof page>>((resolve) => {
    finish = resolve;
  });
  const readPage = vi
    .fn()
    .mockRejectedValueOnce(new Error("503"))
    .mockReturnValueOnce(retry)
    .mockResolvedValue(page("Agent B history"));
  const factory = (target: ConversationSession) =>
    createConversationRuntime(target, {
      history: { readPage },
      execution: transport,
      steer,
    });
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    fireEvent.click(
      await screen.findByRole("button", { name: i18n.t("chat.historyReload") }),
    );
    await waitFor(() => expect(readPage).toHaveBeenCalledTimes(2));
    view.rerender(
      <ChatNext
        target={{ kind: "chat", session: { ...session, agentId: "B" } }}
        createRuntime={factory}
      />,
    );
    await screen.findByText("Agent B history");
    await act(async () => finish(page("Late agent A history")));
    expect(screen.queryByText("Late agent A history")).toBeNull();
    expect(screen.getByText("Agent B history")).toBeVisible();
    expect(transport.send).not.toHaveBeenCalled();
  } finally {
    view.unmount();
  }
});

it("shows terminal response errors without retrying and clears them for the next response", async () => {
  const { factory, transport } = setup();
  const failed = {
    object: "response",
    id: "failed-video",
    status: "failed",
    error: {
      code: "MODEL_EXECUTION_ERROR",
      message: "The video file is too short. <video> is plain text.",
    },
  };
  vi.mocked(transport.send).mockResolvedValueOnce(
    new Response(`data: ${JSON.stringify(failed)}\n\n`),
  );
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    fireEvent.change(view.container.querySelector("textarea")!, {
      target: { value: "inspect video" },
    });
    fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    expect(
      await screen.findByText(/The video file is too short/),
    ).toBeVisible();
    expect(screen.getByText(/MODEL_EXECUTION_ERROR/)).toBeVisible();
    expect(view.container.querySelector("video")).toBeNull();
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: /^(停止|Stop)$/ }),
      ).toBeNull(),
    );
    expect(transport.send).toHaveBeenCalledOnce();
    expect(transport.resume).not.toHaveBeenCalled();
    expect(
      screen.queryByText(/执行结果尚未确认|Execution outcome is not confirmed/),
    ).toBeNull();
    vi.mocked(transport.send).mockResolvedValueOnce(
      new Response(
        'data: {"object":"response","id":"next-run","status":"completed"}\n\n',
      ),
    );
    fireEvent.change(view.container.querySelector("textarea")!, {
      target: { value: "next request" },
    });
    fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    await waitFor(() => expect(transport.send).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(screen.queryByText(/The video file is too short/)).toBeNull(),
    );
    expect(transport.resume).not.toHaveBeenCalled();
  } finally {
    view.unmount();
  }
});

it("shows rate-limit alternatives from the stream without an automatic retry", async () => {
  const { factory, transport } = setup();
  vi.mocked(transport.send).mockResolvedValue(
    new Response(
      `data: ${JSON.stringify({
        type: "rate_limited",
        error: "quota exhausted",
        alternatives: [
          { provider_id: "p", model_id: "m", model_name: "Alternative model" },
        ],
      })}\n\n`,
    ),
  );
  const runtime = factory(session);
  const view = await renderWithComposer(
    <ChatNext
      target={{ kind: "chat", session }}
      createRuntime={() => runtime}
    />,
  );
  fireEvent.change(view.container.querySelector("textarea")!, {
    target: { value: "question" },
  });
  fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
  await waitFor(() =>
    expect(runtime.read.getSnapshot().rateLimit).toMatchObject({
      type: "rate_limited",
    }),
  );
  await act(async () => {
    await vi.dynamicImportSettled();
  });
  expect(
    await screen.findByRole("button", { name: "Alternative model" }),
  ).toBeVisible();
  expect(transport.send).toHaveBeenCalledOnce();
  expect(
    view.container.querySelectorAll('article[data-role="system"]'),
  ).toHaveLength(0);
  view.unmount();
});

it("keeps the actual chat history readable while a header plugin waits for its module", async () => {
  let resolve!: (module: { default: ComponentType }) => void;
  const module = new Promise<{ default: ComponentType }>((done) => {
    resolve = done;
  });
  const PendingHeader = lazy(() => module);
  const registration = chatExtensions.setScalar(
    "pending-header",
    "header.leftHeader.render",
    <PendingHeader />,
  );
  const { factory, transport } = setup([
    {
      id: "readable",
      role: "assistant",
      content: "Readable before plugin readiness",
    },
  ]);
  const view = render(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    expect(
      await screen.findByText("Readable before plugin readiness"),
    ).toBeVisible();
    expect(transport.send).not.toHaveBeenCalled();
    await act(async () => {
      resolve({ default: () => <h1>Ready plugin header</h1> });
      await module;
    });
    expect(
      await screen.findByRole("heading", { name: "Ready plugin header" }),
    ).toBeVisible();
    expect(screen.getByText("Readable before plugin readiness")).toBeVisible();
    act(() => registration.dispose());
    expect(screen.getByText("Readable before plugin readiness")).toBeVisible();
  } finally {
    view.unmount();
    registration.dispose();
  }
});

it("retires cached default buttons across visits sharing the same runtime session", async () => {
  const { factory, transport } = setup();
  let cached: ReactNode;
  const control = chatExtensions.renderComposerControl(
    "cached-send",
    "send",
    ({ defaultControl, disabled }) => {
      if (!disabled && !cached) cached = defaultControl;
      return <>{defaultControl}</>;
    },
  );
  const chat = (chatId: string) => (
    <ChatNext
      target={{ kind: "chat", session: { ...session, chatId } }}
      createRuntime={factory}
    />
  );
  const view = await renderWithComposer(chat(session.chatId));
  const draft = async (value: string) => {
    await screen.findByRole("textbox");
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value } });
    const button = screen.getByRole("button", { name: i18n.t("chat.send") });
    await waitFor(() => expect(button).toBeEnabled());
    return button;
  };
  try {
    await draft("first visit");
    expect(cached).toBeTruthy();
    for (const id of ["other", session.chatId]) {
      view.rerender(chat(id));
      const button = await draft(id);
      const old = render(<>{cached}</>);
      try {
        const stale = within(old.container).getByRole("button");
        expect(stale).toBeEnabled();
        await act(async () => {
          fireEvent.click(stale);
        });
        expect(transport.send).not.toHaveBeenCalled();
        expect(view.container.querySelector("textarea")).toHaveValue(id);
      } finally {
        old.unmount();
      }
      if (id === session.chatId) fireEvent.click(button);
    }
    await waitFor(() => expect(transport.send).toHaveBeenCalledOnce());
    expect(vi.mocked(transport.send).mock.calls[0][0]).toEqual(session);
  } finally {
    view.unmount();
    control.dispose();
  }
});

it("keeps plugin stop controls on the host execution path and retires their callbacks", async () => {
  const { factory, transport } = setup();
  let stop!: () => Promise<void>;
  let finish!: (value: { stopped: boolean }) => void;
  vi.mocked(transport.stop).mockReturnValue(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  const control = chatExtensions.renderComposerControl(
    "stop-control-test",
    "stop",
    (props) => {
      stop = props.activate;
      return (
        <button disabled={props.disabled} onClick={() => void props.activate()}>
          Custom stop
        </button>
      );
    },
  );
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    fireEvent.change(view.container.querySelector("textarea")!, {
      target: { value: "question" },
    });
    fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    await screen.findByRole("button", { name: "Custom stop" });
    const saved = stop;
    let pending!: Promise<void>;
    act(() => {
      pending = saved();
      void saved();
    });
    await waitFor(() => expect(transport.stop).toHaveBeenCalledOnce());
    expect(vi.mocked(transport.stop).mock.calls[0][0]).toMatchObject(session);
    expect(screen.getByRole("button", { name: "Custom stop" })).toBeDisabled();
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      act(() => {
        chatExtensions.renderComposerControl("stop-failure", "stop", () => {
          throw new Error("Intentional stop renderer failure");
        });
      });
      expect(
        screen.getByRole("button", { name: i18n.t("chat.stop") }),
      ).toBeDisabled();
      await act(async () => saved());
      expect(transport.stop).toHaveBeenCalledOnce();
    } finally {
      act(() => chatExtensions.disposeAll("stop-failure"));
      errors.mockRestore();
    }
    act(() => control.dispose());
    expect(
      screen.getByRole("button", { name: /^(停止|Stop)$/i }),
    ).toBeDisabled();
    await act(async () => {
      finish({ stopped: true });
      await pending;
    });
    await saved();
    expect(transport.stop).toHaveBeenCalledOnce();
    expect(transport.send).toHaveBeenCalledOnce();
  } finally {
    finish({ stopped: true });
    view.unmount();
    control.dispose();
  }
});

it("reloads the missing conversation without sending or clearing the draft", async () => {
  const { transport, steer } = setup();
  const readPage = vi
    .fn()
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue({
      messages: [
        { id: "restored", role: "assistant", content: "Restored history" },
      ],
      has_more: false,
    });
  const runtime = createConversationRuntime(session, {
    execution: transport,
    steer,
    history: { readPage },
  });
  const view = await renderWithComposer(
    <ChatNext
      target={{ kind: "chat", session }}
      createRuntime={() => runtime}
    />,
  );
  try {
    const draft = view.container.querySelector("textarea")!;
    fireEvent.change(draft, { target: { value: "Keep my draft" } });
    const action = await screen.findByRole("button", {
      name: i18n.t("chat.historyReload"),
    });
    expect(action.closest('[role="alert"]')).toHaveTextContent(
      i18n.t("chat.historyUnavailable"),
    );
    fireEvent.click(action);
    await screen.findByText("Restored history");
    expect(action).not.toBeInTheDocument();
    expect(readPage).toHaveBeenCalledTimes(2);
    expect(draft).toHaveValue("Keep my draft");
    expect(transport.send).not.toHaveBeenCalled();
    expect(steer.submit).not.toHaveBeenCalled();
  } finally {
    view.unmount();
  }
});

it.each([
  [true, true],
  [true, false],
  [false, true],
  [false, false],
])(
  "rechecks failed reads during replay (history %s, mode %s)",
  async (historyReady, modeReady) => {
    let online = false;
    const mode = vi.fn(async () => {
      if (!online || !modeReady) throw new TypeError("offline");
      return Response.json({ state: "idle", mode: null });
    });
    const fetchState = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (url) =>
        String(url).includes("/loops/status") ? mode() : Response.json({}),
      );
    const { transport, steer } = setup();
    vi.mocked(transport.status).mockResolvedValue({ status: "running" });
    vi.mocked(transport.resume)
      .mockRejectedValueOnce(new TypeError("offline"))
      .mockResolvedValueOnce(new Response(new ReadableStream()));
    const readPage = vi.fn(async () => {
      if (!online || !historyReady) throw new TypeError("offline");
      return { messages: [], has_more: false };
    });
    const runtime = createConversationRuntime(session, {
      execution: transport,
      steer,
      history: { readPage },
    });
    const view = await renderWithComposer(
      <ChatNext
        target={{ kind: "chat", session }}
        createRuntime={() => runtime}
      />,
    );
    try {
      const reconnect = await screen.findByRole("button", {
        name: i18n.t("chat.reconnect"),
      });
      await screen.findByText(i18n.t("chat.historyUnavailable"));
      await screen.findByText(i18n.t("chat.loopUnknown"));
      readPage.mockClear();
      mode.mockClear();
      online = true;
      fireEvent.click(reconnect);
      await waitFor(() => {
        expect(readPage).toHaveBeenCalledOnce();
        expect(mode).toHaveBeenCalledOnce();
        expect(runtime.read.getSnapshot().execution.connection).toBe(
          "connected",
        );
        expect(!!screen.queryByText(i18n.t("chat.historyUnavailable"))).toBe(
          !historyReady,
        );
        expect(!!screen.queryByText(i18n.t("chat.loopUnknown"))).toBe(
          !modeReady,
        );
      });
      expect(transport.send).not.toHaveBeenCalled();
    } finally {
      view.unmount();
      fetchState.mockRestore();
    }
  },
);

it.each([false, true])("reconnect, moved focus: %s", async (moved) => {
  const { factory, transport } = setup([
    {
      id: "prior",
      role: "assistant",
      content: [{ type: "text", text: "Visible history" }],
    },
  ]);
  vi.mocked(transport.status).mockResolvedValue({ status: "running" });
  let finish!: (response: Response) => void;
  const retry = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  vi.mocked(transport.resume)
    .mockRejectedValueOnce(new Error("Network unavailable"))
    .mockReturnValueOnce(retry);
  const view = await renderWithComposer(
    <ChatNext
      target={{ kind: "chat", session }}
      createRuntime={factory}
      initialText="Keep my draft"
    />,
  );
  try {
    const reconnect = await screen.findByRole("button", {
      name: i18n.t("chat.reconnect"),
    });
    expect(screen.getByText("Visible history")).toBeVisible();
    expect(screen.getByText("Network unavailable")).not.toBeVisible();
    const input = view.container.querySelector("textarea")!;
    expect(input).toHaveValue("Keep my draft");
    reconnect.focus();
    fireEvent.click(reconnect);
    await screen.findByText(i18n.t("chat.reconnectingExecution"));
    expect(reconnect).not.toBeInTheDocument();
    const other = view.container;
    other.tabIndex = -1;
    if (moved) other.focus();
    await act(async () =>
      finish(
        new Response(
          'data: {"object":"response","status":"completed","output":[]}\n\n',
        ),
      ),
    );
    await waitFor(() =>
      expect(
        screen.queryByText(i18n.t("chat.reconnectingExecution")),
      ).toBeNull(),
    );
    expect(screen.queryByText("Network unavailable")).toBeNull();
    expect(screen.queryByText(i18n.t("chat.executionUnconfirmed"))).toBeNull();
    expect(input).toHaveValue("Keep my draft");
    await waitFor(() =>
      expect(moved ? other : screen.getByRole("textbox")).toHaveFocus(),
    );
    expect(transport.resume).toHaveBeenCalledTimes(2);
    expect(transport.send).not.toHaveBeenCalled();
    expect(transport.stop).not.toHaveBeenCalled();
  } finally {
    view.unmount();
  }
});

it("tracks settings from a departed page only for the owning agent and chat", async () => {
  const { factory, transport } = setup();
  const runtime = factory(session);
  const view = await renderWithComposer(
    <ChatNext
      target={{ kind: "chat", session }}
      createRuntime={() => runtime}
    />,
  );
  fireEvent.change(view.container.querySelector("textarea")!, {
    target: { value: "retain this question" },
  });
  const send = () => screen.getByRole("button", { name: /send|发送/i });
  await waitFor(() => expect(send()).toBeEnabled());
  const other = { ...session, chatId: "other-chat" };
  const begin = (
    scope: typeof session,
    kind: "settings" | "agent-settings",
  ) => {
    let release!: () => void;
    act(() => {
      release = conversationActivity.begin(scope, kind)!.release;
    });
    return release;
  };
  for (const [scope, kind, blocked] of [
    [other, "settings", false],
    [{ ...session, agentId: "other-agent" }, "agent-settings", false],
    [other, "agent-settings", true],
    [session, "settings", true],
  ] as const) {
    const release = begin(scope, kind);
    try {
      if (blocked) expect(send()).toBeDisabled();
      else expect(send()).toBeEnabled();
    } finally {
      act(release);
    }
    expect(send()).toBeEnabled();
  }
  expect(view.container.querySelector("textarea")).toHaveValue(
    "retain this question",
  );
  expect(transport.send).not.toHaveBeenCalled();
  view.unmount();
});

it("retains plugin content without turning inherited settings into overrides at send time", async () => {
  const { factory, transport } = setup();
  const settingsPath = "../../features/conversation/runtime/submissionSettings";
  const settings = await import(
    "../../features/conversation/runtime/submissionSettings"
  );
  const actual = await vi.importActual<typeof settings>(settingsPath);
  const capture = vi
    .spyOn(settings, "captureSubmissionPreparation")
    .mockImplementation(actual.captureSubmissionPreparation);
  const api = await import("../../api/request");
  const request = vi
    .spyOn(api, "request")
    .mockResolvedValue({ provider_id: "host", model: "default" });
  const registration = chatExtensions.addRequestPayloadTransform(
    "settings-scope",
    {
      id: "override",
      transform: ({ payload }) => ({
        ...payload,
        input: [
          {
            role: "user",
            content: [{ type: "text", text: "changed by extension" }],
          },
        ],
        request_context: {
          session_model: { provider_id: "outside", model: "override" },
          session_thinking: { level: "high" },
          session_project_dir: "/other",
          session_project_dirs: [{ path: "/other" }],
          backend_controls: { model: "wrong" },
          ui_capabilities: { openui: "v1" },
        },
      }),
    },
  );
  const view = await renderWithComposer(
    <ChatNext target={{ kind: "chat", session }} createRuntime={factory} />,
  );
  try {
    fireEvent.change(view.container.querySelector("textarea")!, {
      target: { value: "original" },
    });
    fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    await waitFor(() => expect(transport.send).toHaveBeenCalledOnce());
    const [owner, body] = vi.mocked(transport.send).mock.calls[0];
    expect(owner).toEqual(session);
    expect(capture).toHaveBeenCalledWith(
      expect.objectContaining({ agentId: "A", chatId: "chat" }),
    );
    expect(request).toHaveBeenCalledWith(
      "/chats/chat/thinking",
      expect.objectContaining({ headers: { "X-Agent-Id": "A" } }),
    );
    expect(body.input).toMatchObject([
      {
        role: "user",
        content: [{ type: "text", text: "changed by extension" }],
      },
    ]);
    expect(body.request_context).toMatchObject({
      ui_capabilities: { openui: "v1" },
    });
    for (const key of [
      "session_model",
      "session_thinking",
      "session_project_dir",
      "session_project_dirs",
      "backend_controls",
    ])
      expect(body.request_context).not.toHaveProperty(key);
  } finally {
    view.unmount();
    registration.dispose();
    request.mockRestore();
    capture.mockRestore();
  }
});

it.each(["context", "plugin"] as const)(
  "owns the switch gate from %s command dispatch through a late stop acknowledgement",
  async (origin) => {
    localStorage.removeItem("qwenpaw_conversation_version");
    const { factory, transport, source } = setup([
      {
        id: "usage",
        role: "assistant",
        content: "existing answer",
        metadata: { qwenpaw_turn_usage: { usage: { total_tokens: 10 } } },
      },
    ]);
    const sibling = { ...session, chatId: "another-chat" };
    const readStatus = vi.fn().mockResolvedValue("idle");
    const send = vi.mocked(transport.send);
    const respond = send.getMockImplementation()!;
    let accept!: () => void;
    send.mockImplementationOnce(
      (...args) =>
        new Promise((resolve) => {
          accept = () => resolve(respond(...args));
        }),
    );
    let stopped!: () => void;
    vi.mocked(transport.stop).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          stopped = () => resolve({ stopped: true });
        }),
    );
    const view = await renderWithComposer(
      <ConversationVersionHost scope={session} readStatus={readStatus}>
        {(version) =>
          version === "next" ? (
            <ChatNext
              target={{ kind: "chat", session }}
              createRuntime={factory}
            />
          ) : (
            <div>legacy after acknowledgement</div>
          )
        }
      </ConversationVersionHost>,
    );
    try {
      const toggle = screen.getByRole("button", {
        name: i18n.t("chat.switchLegacy"),
      });
      const blocked = async () => {
        await act(async () => {
          fireEvent.click(toggle);
        });
        await waitFor(() => expect(toggle).toBeEnabled());
        expect(readStatus).not.toHaveBeenCalled();
        expect(screen.getByRole("textbox")).toBeInTheDocument();
        expect(conversationActivity.getOperations(sibling)).toEqual([]);
      };
      let submitted: Promise<void> | undefined;
      const command = origin === "context" ? "/compact" : "/skills";
      if (origin === "context") {
        const compact = within(openUsagePanel()).getByRole("button", {
          name: i18n.t("chat.turnUsagePopover.compact"),
        });
        await waitFor(() => expect(compact).toBeEnabled());
        fireEvent.click(compact);
      } else {
        const input = {
          agentId: session.agentId,
          sessionId: session.chatId,
          query: command,
        };
        await expect(
          submitChat("plugin", { ...input, sessionId: sibling.chatId }),
        ).rejects.toThrow();
        act(() => {
          submitted = submitChat("plugin", input);
        });
      }
      await waitFor(() => expect(send).toHaveBeenCalledOnce());
      expect(send.mock.calls[0][0]).toEqual(session);
      expect(send.mock.calls[0][1]).toMatchObject({
        input: [{ role: "user", content: [{ type: "text", text: command }] }],
      });
      expect(conversationActivity.getOperations(session)).toContain("submit");
      await blocked();
      await act(async () => {
        accept();
        await submitted;
      });
      const stop = await screen.findByRole("button", {
        name: i18n.t("chat.stop"),
      });
      await blocked();
      expect(transport.stop).not.toHaveBeenCalled();
      fireEvent.click(stop);
      await waitFor(() =>
        expect(transport.stop).toHaveBeenCalledExactlyOnceWith(
          session,
          undefined,
          expect.any(String),
        ),
      );
      await act(async () => {
        source.enqueue(
          new TextEncoder().encode(
            'data: {"object":"response","status":"completed","output":[{"id":"done","type":"message","role":"assistant","content":[{"type":"text","text":"Command settled"}]}]}\n\n',
          ),
        );
        source.close();
      });
      await screen.findByText("Command settled");
      expect(conversationActivity.getOperations(session)).toContain("stop");
      await blocked();
      await act(async () => stopped());
      expect(conversationActivity.getOperations(session)).toEqual([]);
      fireEvent.click(toggle);
      await screen.findByText("legacy after acknowledgement");
      expect(readStatus).toHaveBeenCalledOnce();
      expect(send).toHaveBeenCalledOnce();
      expect(transport.stop).toHaveBeenCalledOnce();
    } finally {
      view.unmount();
      localStorage.removeItem("qwenpaw_conversation_version");
    }
  },
);

it("retires global listeners, pending uploads and preview URLs across repeated visits", async () => {
  const { factory, steer, transport } = setup();
  const chat = (chatId: string) => (
    <StrictMode>
      <ChatNext
        target={{ kind: "chat", session: { ...session, chatId } }}
        createRuntime={factory}
      />
    </StrictMode>
  );
  const urls = new Set<string>();
  let serial = 0;
  const revoke = vi.fn((url: string) => urls.delete(url));
  const upload = vi.spyOn(chatApi, "uploadFile");
  const finish: (() => void)[] = [];
  upload.mockImplementation(
    (file) =>
      new Promise((resolve) => {
        finish.push(() =>
          resolve({ url: "stored-image", file_name: file.name }),
        );
      }),
  );
  const add = vi.spyOn(window, "addEventListener");
  const remove = vi.spyOn(window, "removeEventListener");
  const active = (name: string) =>
    add.mock.calls.filter(([type]) => type === name).length -
    remove.mock.calls.filter(([type]) => type === name).length;
  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL() {
        const url = "blob:preview-" + ++serial;
        urls.add(url);
        return url;
      }
      static revokeObjectURL(url: string) {
        revoke(url);
      }
    },
  );
  let view: ReturnType<typeof render> | undefined;
  try {
    view = await renderWithComposer(chat(session.chatId));
    for (const [index, id] of [
      session.chatId,
      "other",
      session.chatId,
    ].entries()) {
      if (index) {
        view.rerender(chat(id));
        await screen.findByRole("textbox");
        expect(upload.mock.calls[index - 1][1]?.signal?.aborted).toBe(true);
        await act(async () => finish[index - 1]());
        expect(
          conversationActivity.getOperations({
            agentId: session.agentId,
            chatId: index === 1 ? session.chatId : "other",
          }),
        ).toEqual([]);
      }
      expect(urls.size).toBe(0);
      expect(screen.queryByText("draft.png")).toBeNull();
      expect(active(CHAT_WIDE_MODE_CHANGE_EVENT)).toBe(1);
      expect(active("dragend")).toBe(0);
      steer.status.mockClear();
      await act(async () => {
        window.dispatchEvent(new Event("focus"));
      });
      expect(steer.status).toHaveBeenCalledOnce();
      expect(steer.status.mock.calls[0][0]).toEqual({ ...session, chatId: id });
      fireEvent.change(screen.getByLabelText(/添加附件|add attachment/i), {
        target: {
          files: [new File(["image"], "draft.png", { type: "image/png" })],
        },
      });
      await waitFor(() => expect(urls.size).toBe(1));
      expect(upload).toHaveBeenCalledTimes(index + 1);
      fireEvent.dragOver(screen.getByRole("textbox"), {
        dataTransfer: { types: ["Files"] },
      });
      expect(active("dragend")).toBe(1);
    }
    view.unmount();
    view = undefined;
    steer.status.mockClear();
    await act(async () => {
      finish[2]();
      window.dispatchEvent(new Event("focus"));
    });
    expect(steer.status).not.toHaveBeenCalled();
    expect(active(CHAT_WIDE_MODE_CHANGE_EVENT)).toBe(0);
    expect(active("dragend")).toBe(0);
    for (const args of add.mock.calls) {
      if (args[0] === CHAT_WIDE_MODE_CHANGE_EVENT || args[0] === "dragend")
        expect(remove).toHaveBeenCalledWith(...args);
    }
    expect(upload.mock.calls[2][1]?.signal?.aborted).toBe(true);
    expect(urls.size).toBe(0);
    expect(revoke).toHaveBeenCalledTimes(serial);
    expect(conversationActivity.getOperations(session)).toEqual([]);
    expect(transport.send).not.toHaveBeenCalled();
    expect(transport.stop).not.toHaveBeenCalled();
  } finally {
    view?.unmount();
    add.mockRestore();
    remove.mockRestore();
    upload.mockRestore();
    vi.unstubAllGlobals();
  }
});
