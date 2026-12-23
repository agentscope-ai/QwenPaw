vi.mock("../../features/terminal/useTerminalEnabled", () => ({
  useTerminalEnabled: vi.fn(() => ({
    enabled: false,
    confirmed: false,
    reason: "unavailable",
  })),
}));
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { expect, it, vi } from "vitest";
import i18n from "../../i18n";
import { useAgentStore } from "../../stores/agentStore";
import { createConversationRuntime } from "../../features/conversation/runtime/conversation";
import type {
  ConversationSession,
  ExecutionTransport,
} from "../../features/conversation/transport/execution";
import { submitChat } from "../../plugins/hostSdk/chatSubmit";
import ChatNext from "./index";
import "./ActiveConversation";

const tasksChunk = vi.hoisted(() => {
  let resolve!: () => void;
  const pending = new Promise<void>((done) => {
    resolve = done;
  });
  return { pending, resolve };
});
vi.mock(
  "../../features/conversation/components/ConversationBackgroundTasks",
  async (original) => {
    await tasksChunk.pending;
    return original();
  },
);

const downloadChunk = vi.hoisted(() => vi.fn());
const copyChunk = vi.hoisted(() => vi.fn());
const legacyToolChunk = vi.hoisted(() => vi.fn());
vi.mock(
  "../../features/conversation/components/plugins/ConversationLegacyToolRenderer",
  async (original) => {
    legacyToolChunk();
    return original();
  },
);
vi.mock(
  "../../features/conversation/transport/copyHistory",
  async (original) => {
    copyChunk();
    return original();
  },
);
vi.mock("../../utils/downloadFileFromUrl", async (original) => {
  downloadChunk();
  return original();
});

const recallChunk = vi.hoisted(() => {
  let resolve!: () => void;
  const pending = new Promise<void>((done) => {
    resolve = done;
  });
  return { pending, resolve, requested: vi.fn(), create: vi.fn() };
});
vi.mock("../../features/conversation/transport/inputRecall", async () => {
  recallChunk.requested();
  await recallChunk.pending;
  return { createInputRecall: recallChunk.create };
});

const displayChunk = vi.hoisted(() => {
  let resolve!: () => void;
  const pending = new Promise<void>((done) => {
    resolve = done;
  });
  return { pending, resolve, ready: false };
});
vi.mock("./ActiveConversation", async (original) => {
  const module = await original<typeof import("./ActiveConversation")>();

  return {
    default: (props: Parameters<typeof module.default>[0]) => {
      if (!displayChunk.ready) throw displayChunk.pending;
      return <module.default {...props} />;
    },
  };
});

const markdownChunk = vi.hoisted(() => {
  let resolve!: () => void;
  const pending = new Promise<void>((done) => {
    resolve = done;
  });
  let loaded!: () => void;
  const ready = new Promise<void>((done) => {
    loaded = done;
  });
  return { pending, resolve, ready, loaded };
});
vi.mock(
  "../../features/conversation/components/plugins/ConversationRichMarkdown",
  async (original) => {
    await markdownChunk.pending;
    const renderer = await original();
    markdownChunk.loaded();
    return renderer;
  },
);

const editorChunk = vi.hoisted(() => {
  let resolve!: () => void;
  const pending = new Promise<void>((done) => {
    resolve = done;
  });
  return { pending, resolve };
});
const mathChunk = vi.hoisted(() => {
  let reject!: (error: Error) => void;
  const pending = new Promise<never>((_, fail) => {
    reject = fail;
  });
  return { pending, reject, requested: vi.fn() };
});
vi.mock(
  "../../features/conversation/components/plugins/ConversationMath",
  () => {
    mathChunk.requested();
    return mathChunk.pending;
  },
);
const workspaceChunk = vi.hoisted(() => vi.fn());
const welcomeChunk = vi.hoisted(() => vi.fn());
const codeChunk = vi.hoisted(() => {
  let reject!: (error: Error) => void;
  const pending = new Promise<never>((_, fail) => {
    reject = fail;
  });
  return { pending, reject, requested: vi.fn() };
});
vi.mock(
  "../../components/RenderableCodeBlock/RenderableCodeBlock",
  async () => {
    codeChunk.requested();
    return codeChunk.pending;
  },
);
vi.mock(
  "../../features/conversation/components/plugins/ConversationWelcome",
  () => {
    welcomeChunk();
    return { ConversationWelcome: () => <div>Unexpected welcome</div> };
  },
);

vi.mock("../../features/conversation/components/ConversationWorkspace", () => {
  workspaceChunk();
  return { ConversationWorkspace: () => null };
});
vi.mock(
  "../../features/conversation/components/composer/ConversationComposer",
  async (original) => {
    await editorChunk.pending;
    return original();
  },
);
vi.mock(
  "../../features/conversation/components/composer/ConversationSettings",
  () => ({ ConversationSettings: () => null }),
);
vi.mock("../../features/conversation/hooks/useCommandTrigger", () => ({
  useCommandTrigger: () => ({
    trigger: {
      id: "commands",
      trigger: "/",
      position: "start",
      search: async () => [],
    },
    failed: false,
  }),
}));
it("shows readable history while both the editor chunk and execution status are pending, without permitting an unprepared plugin send", async () => {
  useAgentStore.setState({
    selectedAgent: "A",
    agents: [
      {
        id: "A",
        name: "A",
        description: "",
        enabled: true,
        backend: "qwenpaw",
        workspace_dir: "",
      },
    ],
  });
  const session: ConversationSession = {
    agentId: "A",
    chatId: "chat",
    runtimeSessionId: "runtime",
    userId: "user",
    channel: "console",
  };
  let resolveStatus!: (value: { status: "idle" }) => void;
  const pendingStatus = new Promise<{ status: "idle" }>((resolve) => {
    resolveStatus = resolve;
  });
  const transport: ExecutionTransport = {
    send: vi.fn(),
    resume: vi.fn(),
    stop: vi.fn(),
    status: vi.fn().mockReturnValue(pendingStatus),
  };
  let resolveHistory!: () => void;
  const pendingHistory = new Promise<void>((resolve) => {
    resolveHistory = resolve;
  });
  const backgroundTasks = {
    list: vi.fn().mockReturnValue(new Promise(() => {})),
    getInfo: vi.fn(),
    getOutput: vi.fn(),
    readStream: vi.fn(),
    cancel: vi.fn(),
  };
  const historyRequested = vi.fn();
  const createRuntime = (target: ConversationSession) =>
    createConversationRuntime(target, {
      backgroundTasks,
      history: {
        readPage: vi.fn().mockImplementation(async () => {
          historyRequested();
          await pendingHistory;
          return {
            messages: [
              {
                id: "first-question",
                role: "user",
                content: "First question",
              },
              {
                id: "historical-file",
                role: "user",
                content: [
                  {
                    type: "file",
                    file_url: "https://example.com/report.txt",
                    file_name: "report.txt",
                    file_size: 2048,
                  },
                ],
              },
              {
                id: "quote",
                role: "assistant",
                status: "completed",
                content: "Selected **answer**",
              },
              {
                id: "history",
                role: "assistant",
                status: "completed",
                content:
                  "History is already readable\n\n```python\nprint('readable source')\n```\n\n$E=mc^2$",
              },
            ],
            has_more: false,
          };
        }),
      },
      execution: transport,
    });
  const view = render(
    <ChatNext
      target={{ kind: "chat", session }}
      createRuntime={createRuntime}
    />,
  );
  try {
    await act(async () => {});
    expect(welcomeChunk).not.toHaveBeenCalled();
    expect(backgroundTasks.list).not.toHaveBeenCalled();
    expect(historyRequested).toHaveBeenCalledOnce();
    expect(view.container.querySelector("[data-wide]")).toBeNull();
    await act(async () => resolveHistory());
    await act(async () => {
      displayChunk.ready = true;
      displayChunk.resolve();
    });
    await screen.findByText(/History is already readable/);
    expect(view.container.querySelector("[data-wide]")).toBeInTheDocument();
    const file = screen.getByRole("link", { name: "report.txt" });
    expect(file).toBeVisible();
    expect(file.closest("figcaption")).toHaveTextContent("2 KB");
    expect(downloadChunk).not.toHaveBeenCalled();
    expect(copyChunk).not.toHaveBeenCalled();
    expect(legacyToolChunk).not.toHaveBeenCalled();
    expect(recallChunk.requested).not.toHaveBeenCalled();
    expect(codeChunk.requested).not.toHaveBeenCalled();
    expect(mathChunk.requested).not.toHaveBeenCalled();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(transport.send).not.toHaveBeenCalled();
    // The lazy task control must not take the directory's hit target.
    const directory = screen.getByRole("button", {
      name: i18n.t("chat.userDirectory"),
    });
    directory.focus();
    const parent = directory.parentElement;
    expect(directory.closest('[role="group"]')).toHaveAttribute(
      "aria-label",
      i18n.t("chat.conversationTools"),
    );
    await act(async () => tasksChunk.resolve());
    const tasks = await screen.findByRole("region", {
      name: i18n.t("tool.control.bgQueue.title"),
    });
    expect(tasks.closest("header")).not.toBeNull();
    expect(directory.parentElement).toBe(parent);
    expect(directory).toBeInTheDocument();
    expect(directory).toHaveFocus();
    // Keep a selection made while the answer is still displayed as source.
    // The other answer must still upgrade independently.
    const source = screen.getByText("Selected **answer**");
    const selection = window.getSelection()!;
    const range = document.createRange();
    range.setStart(source.firstChild!, 0);
    range.setEnd(source.firstChild!, 8);
    selection.removeAllRanges();
    selection.addRange(range);
    // Wait for Vitest to import the real renderer before measuring the DOM
    // update. The editor, code and math imports must remain blocked here.
    await act(async () => {
      markdownChunk.resolve();
      await markdownChunk.ready;
    });
    await screen.findByText("History is already readable");
    expect(selection.toString()).toBe("Selected");
    expect(source).toBeInTheDocument();
    selection.removeAllRanges();
    fireEvent(document, new Event("selectionchange"));
    expect(await screen.findByText("answer")).toHaveProperty(
      "tagName",
      "STRONG",
    );
    expect(screen.getByText("print('readable source')")).toBeInTheDocument();
    expect(codeChunk.requested).toHaveBeenCalledOnce();
    expect(mathChunk.requested).toHaveBeenCalledOnce();
    expect(screen.getByText("E=mc^2")).toBeInTheDocument();
    expect(workspaceChunk).not.toHaveBeenCalled();
    expect(welcomeChunk).not.toHaveBeenCalled();
    expect(transport.status).toHaveBeenCalledTimes(1);
    expect(
      screen.getByText(i18n.t("chat.composerLoading")),
    ).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).toBeNull();
    await expect(
      submitChat("test", {
        agentId: "A",
        sessionId: "chat",
        query: "premature",
      }),
    ).rejects.toThrow();
    expect(transport.send).not.toHaveBeenCalled();
    await act(async () =>
      codeChunk.reject(new Error("Code chunk unavailable")),
    );
    await act(async () =>
      mathChunk.reject(new Error("Math chunk unavailable")),
    );
    expect(screen.getByText("E=mc^2")).toBeInTheDocument();
    expect(screen.getByText("History is already readable")).toBeInTheDocument();
    expect(screen.getByText("print('readable source')")).toBeInTheDocument();
    await act(async () => editorChunk.resolve());
    await screen.findByRole("textbox");
    expect(screen.getByText("History is already readable")).toBeInTheDocument();
    expect(transport.send).not.toHaveBeenCalled();
    await act(async () => resolveStatus({ status: "idle" }));
    expect(screen.getByText("History is already readable")).toBeInTheDocument();
    expect(workspaceChunk).not.toHaveBeenCalled();
    expect(welcomeChunk).not.toHaveBeenCalled();
    expect(recallChunk.requested).not.toHaveBeenCalled();
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "ArrowUp" });
    await waitFor(() => expect(recallChunk.requested).toHaveBeenCalledOnce());
    view.unmount();
    await act(async () => recallChunk.resolve());
    expect(recallChunk.create).not.toHaveBeenCalled();
    const move = vi.fn().mockResolvedValue("Recalled input from next chat");
    recallChunk.create.mockReturnValue({ move });
    const nextView = render(
      <ChatNext
        target={{ kind: "chat", session: { ...session, chatId: "next-chat" } }}
        createRuntime={createRuntime}
      />,
    );
    try {
      const nextEditor = await screen.findByRole("textbox");
      fireEvent.keyDown(nextEditor, { key: "ArrowUp" });
      await waitFor(() =>
        expect(nextEditor).toHaveTextContent("Recalled input from next chat"),
      );
      expect(recallChunk.create).toHaveBeenCalledOnce();
      expect(recallChunk.create.mock.calls[0][0]).toEqual({
        agentId: "A",
        chatId: "next-chat",
      });
      expect(recallChunk.create.mock.calls[0][1].aborted).toBe(false);
      expect(move).toHaveBeenCalledExactlyOnceWith(true);
      expect(transport.send).not.toHaveBeenCalled();
    } finally {
      nextView.unmount();
    }
  } finally {
    tasksChunk.resolve();
    recallChunk.resolve();
    displayChunk.resolve();
    markdownChunk.resolve();
    resolveHistory();
    resolveStatus({ status: "idle" });
    editorChunk.resolve();
    // A failed assertion can precede the dynamic imports. No consumer is
    // attached to an unrequested chunk, so rejecting it would mask the failure.
    for (const chunk of [codeChunk, mathChunk]) {
      if (chunk.requested.mock.calls.length)
        chunk.reject(new Error("Test cleanup"));
    }
    view.unmount();
  }
});
