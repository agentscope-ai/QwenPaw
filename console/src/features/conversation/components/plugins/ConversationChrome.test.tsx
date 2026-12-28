import {
  useContext,
  lazy,
  Suspense,
  useEffect,
  useState,
  type ComponentType,
} from "react";
import {
  ConversationActionSlot,
  ConversationMessagePlugins,
  ConversationPluginActions,
} from "./ConversationMessagePlugins";
import type { ExecutionRecord } from "../../domain/executionRecord";
import { ReadOnlyExecutionContent } from "../ReadOnlyExecutionContent";
import { projectInboxTrace } from "../../domain/inboxTrace";
import type { ChatToolSnapshotProps } from "../../../../plugins/types/qwenpaw";
import { ExecutionViewer } from "../ExecutionViewer";
import { ConversationTimeline } from "../ConversationTimeline";
import { readHistoryRecords } from "../../domain/history";
import { projectConversationRows } from "../../domain/conversationRows";
import { useConversationPlaceholder } from "../../hooks/useConversationPlaceholder";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import i18n from "../../../../i18n";
import { chatExtensions } from "../../../../plugins/registry/chatExtensions";
import {
  ConversationPluginHeader,
  ConversationPluginNodes,
  ConversationPluginDisclaimer,
} from "./ConversationChrome";
import { auditStore } from "../../../../plugins/registry/audit";
import { ConversationWelcome } from "./ConversationWelcome";
import type { WelcomeRenderProps } from "../../../../plugins/registry/types";
import { ToolCallControlContext } from "../../../../components/Chat/ToolCards/shared/ToolCallControlContext";
import { adaptCardForV1 } from "../../../../components/Chat/ToolCards/adapters/v1Adapter";
import SendFileCard from "../../../../components/Chat/ToolCards/cards/SendFileCard";
import ToolCardShell from "../../../../components/Chat/ToolCards/shared/ToolCardShell";
import { createConversationRuntime } from "../../runtime/conversation";
import { useToolCallSessionId } from "../../../../components/Chat/ToolCards/shared/ToolCallSessionContext";
import { useToolCallControl } from "../../../../hooks/useToolCallControl";
import { toolCallsApi } from "../../../../api/modules/toolCalls";
import { createToolCardOwner } from "./toolControlOwner";
import { ConversationBackgroundTasks } from "../ConversationBackgroundTasks";
import * as apiRequest from "../../../../api/request";
import type { ToolCallInfo } from "../../../../api/modules/toolCalls";
import { PluginProvider } from "../../../../plugins/PluginContext";
import { pluginSystem } from "../../../../plugins/hostExternals";

const legacyPluginId = "conversation-legacy-test";
function registerLegacyTool(
  renderer: Parameters<typeof pluginSystem.addToolRenderers>[1][string],
) {
  // Exercise real context updates without starting unrelated plugin discovery.
  vi.stubGlobal("requestIdleCallback", () => 1);
  vi.stubGlobal("cancelIdleCallback", () => {});
  pluginSystem.addToolRenderers(legacyPluginId, { lookup: renderer });
}
beforeEach(() => {
  chatExtensions.__resetForTests();
  auditStore.clear();
});
afterEach(() => {
  pluginSystem.removePlugin(legacyPluginId);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
function Input() {
  return (
    <input
      aria-label="input"
      placeholder={useConversationPlaceholder() ?? "host default"}
    />
  );
}
it("passes resolved welcome props to the existing renderer and restores fields after disposal", () => {
  const greeting = vi.fn(() => "Welcome from plugin");
  chatExtensions.setScalar("welcome", "welcome.greeting", greeting);
  chatExtensions.setScalar("welcome", "welcome.prompts", [
    { label: "Start here", value: "real query" },
  ]);
  const onSubmit = vi.fn();
  const files = [{ uid: "file", url: "/file" }];
  const renderer = vi.fn((props: WelcomeRenderProps) => (
    <button
      onClick={() => props.onSubmit({ query: "plugin query", fileList: files })}
    >
      {props.greeting}
    </button>
  ));
  const registration = chatExtensions.setScalar(
    "welcome",
    "welcome.render",
    renderer,
  );
  render(<ConversationWelcome onSubmit={onSubmit} />);
  fireEvent.click(screen.getByRole("button", { name: "Welcome from plugin" }));
  expect(onSubmit).toHaveBeenCalledWith({
    query: "plugin query",
    fileList: files,
  });
  expect(renderer.mock.lastCall![0].prompts).toEqual([
    { label: "Start here", value: "real query" },
  ]);
  expect(greeting).toHaveBeenCalledWith(expect.any(String));
  const saved = renderer.mock.lastCall![0].onSubmit;
  act(() => {
    registration.dispose();
    saved({ query: "after disposal" });
  });
  expect(onSubmit).toHaveBeenCalledOnce();
  expect(screen.getByRole("heading")).toHaveTextContent("Welcome from plugin");
  fireEvent.click(screen.getByRole("button", { name: "Start here" }));
  expect(onSubmit).toHaveBeenLastCalledWith({ query: "real query" });
});

it("isolates welcome localization and renderer failures and recovers on replacement", () => {
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  vi.spyOn(console, "warn").mockImplementation(() => undefined);
  chatExtensions.setScalar("bad", "welcome.description", () => {
    throw new Error("broken description");
  });
  chatExtensions.setScalar("bad", "welcome.render", () => {
    throw new Error("broken renderer");
  });
  render(<ConversationWelcome onSubmit={vi.fn()} />);
  expect(screen.getByRole("heading")).toBeInTheDocument();
  expect(auditStore.overrides()).toEqual(
    expect.arrayContaining([
      expect.objectContaining({
        kind: "chat.error",
        pluginId: "bad",
        field: "welcome.description",
      }),
      expect.objectContaining({
        kind: "chat.error",
        pluginId: "bad",
        field: "welcome.render",
      }),
    ]),
  );
  expect(JSON.stringify(auditStore.overrides())).not.toMatch(
    /broken description|broken renderer/,
  );
  act(() => {
    chatExtensions.setScalar("bad", "welcome.render", () => (
      <div>Recovered welcome</div>
    ));
  });
  expect(screen.getByText("Recovered welcome")).toBeInTheDocument();
});
it.each(["sender.prefix", "header.rightHeader"] as const)(
  "isolates broken node and ordering fields in %s",
  (field) => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const register =
      field === "sender.prefix"
        ? chatExtensions.addSenderPrefix.bind(chatExtensions)
        : chatExtensions.addRightHeader.bind(chatExtensions);
    register("last", { id: "last", node: "last" });
    register("invalid", {
      id: "invalid",
      order: Symbol("bad order") as unknown as number,
      node: "invalid",
    });
    register("broken-order", {
      id: "broken-order",
      get order(): number {
        throw new Error("order unavailable");
      },
      node: "broken",
    });
    const broken = register("broken-node", {
      id: "broken-node",
      get node(): never {
        throw new Error("node unavailable");
      },
    });
    register("first", { id: "first", node: "first", order: 0 });
    const view = render(<ConversationPluginNodes field={field} />);
    expect(view.container.textContent).toBe("firstlast");
    for (const pluginId of ["invalid", "broken-order", "broken-node"]) {
      expect(auditStore.overrides()).toContainEqual(
        expect.objectContaining({ kind: "chat.error", pluginId, field }),
      );
    }
    act(() => {
      broken.dispose();
      register("broken-node", {
        id: "broken-node",
        node: "restored",
        order: 1,
      });
    });
    expect(view.container.textContent).toBe("firstrestoredlast");
  },
);
it("consumes existing registrations in order and removes disposed plugin nodes", () => {
  const later = chatExtensions.addSenderPrefix("later", {
    id: "same",
    node: <span>later</span>,
    order: 20,
  });
  chatExtensions.addSenderPrefix("first", {
    id: "same",
    node: <span>first</span>,
    order: 1,
  });
  chatExtensions.addSenderPrefix("default", {
    id: "default",
    node: <span>default</span>,
  });
  const view = render(<ConversationPluginNodes field="sender.prefix" />);
  expect(view.container.textContent).toBe("firstlaterdefault");
  act(() => later.dispose());
  expect(view.container.textContent).toBe("firstdefault");
});
it("uses scalar winner and restores the previous title after disposal", () => {
  chatExtensions.setScalar("first", "header.leftTitle", "first title");
  const winner = chatExtensions.setScalar(
    "second",
    "header.leftTitle",
    () => "localized title",
  );
  render(<ConversationPluginHeader title="host title" />);
  expect(screen.getByRole("heading")).toHaveTextContent("localized title");
  let replacement!: ReturnType<typeof chatExtensions.setScalar>;
  act(() => {
    replacement = chatExtensions.setScalar(
      "replacement",
      "header.leftHeader.render",
      <h1>Complete header</h1>,
    );
  });
  expect(screen.getByRole("heading")).toHaveTextContent("Complete header");
  act(() => replacement.dispose());
  expect(screen.getByRole("heading")).toHaveTextContent("localized title");
  act(() => winner.dispose());
  expect(screen.getByRole("heading")).toHaveTextContent("first title");
});
it("falls back without coercing unprintable localization failures", () => {
  const cause = Object.create(null);
  chatExtensions.setScalar("bad", "sender.placeholder", () => {
    throw cause;
  });
  chatExtensions.setScalar("bad", "welcome.greeting", () => {
    throw cause;
  });
  render(
    <>
      <Input />
      <ConversationWelcome onSubmit={vi.fn()} />
    </>,
  );
  expect(screen.getByRole("textbox")).toHaveAttribute(
    "placeholder",
    "host default",
  );
  expect(screen.getByRole("heading")).toBeVisible();
  expect(
    auditStore
      .overrides()
      .filter(({ kind }) => kind === "chat.error")
      .map(({ field }) => field),
  ).toEqual(expect.arrayContaining(["sender.placeholder", "welcome.greeting"]));
});
it("isolates localized render failures and recovers when the same plugin re-registers", () => {
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  chatExtensions.setScalar("broken", "header.leftTitle", () => {
    throw new Error("bad title");
  });
  chatExtensions.setScalar("broken", "sender.placeholder", () => {
    throw new Error("bad placeholder");
  });
  chatExtensions.setScalar("note", "sender.disclaimer", "plugin note");
  render(
    <>
      <ConversationPluginHeader title="host title" />
      <Input />
      <ConversationPluginDisclaimer />
    </>,
  );
  expect(screen.getByRole("heading")).toHaveTextContent("host title");
  expect(screen.getByRole("textbox")).toHaveAttribute(
    "placeholder",
    "host default",
  );
  expect(screen.getByText("plugin note")).toBeInTheDocument();
  act(() => {
    chatExtensions.setScalar("broken", "header.leftTitle", "recovered title");
    chatExtensions.setScalar("broken", "sender.placeholder", "recovered input");
  });
  expect(screen.getByRole("heading")).toHaveTextContent("recovered title");
  expect(screen.getByRole("textbox")).toHaveAttribute(
    "placeholder",
    "recovered input",
  );
});

const row = () =>
  projectConversationRows(
    readHistoryRecords(
      { agentId: "agent-A", chatId: "chat-A" },
      [
        {
          id: "message",
          role: "assistant",
          type: "message",
          content: "canonical",
        },
      ],
      "page",
    ),
  )[0];
it("keeps response fallback slots ordered and gives each plugin an isolated display copy", () => {
  const target = row();
  chatExtensions.addResponsePrepend("later", {
    id: "duplicate",
    order: 5,
    render: () => <span>later</span>,
  });
  chatExtensions.addResponsePrepend("first", {
    id: "duplicate",
    order: 1,
    render: ({ data }) => {
      expect(
        (data.output as { content: { text: string }[] }[])[0].content[0].text,
      ).toBe("canonical");
      return <span>first</span>;
    },
  });
  chatExtensions.addResponseAppend("end", {
    id: "end",
    render: () => <span>end</span>,
  });
  const replacement = chatExtensions.setScalar(
    "replace",
    "response.render",
    ({ data, fallback, isLast }) => {
      expect(isLast).toBe(true);
      expect(data.conversation).toMatchObject({
        agentId: "agent-A",
        chatId: "chat-A",
        partial: true,
      });
      expect(data).not.toHaveProperty("id");
      (data.output as { content: { text: string }[] }[])[0].content[0].text =
        "local";
      return (
        <>
          <span>replacement</span>
          {fallback()}
        </>
      );
    },
  );
  const view = render(
    <ConversationMessagePlugins
      row={target}
      isLast
      actions={<span>actions</span>}
    >
      <span>host</span>
    </ConversationMessagePlugins>,
  );
  expect(view.container.textContent).toBe(
    "replacementfirstlaterhostendactions",
  );
  expect(target.records[0].message.content).toBe("canonical");
  act(() => replacement.dispose());
  expect(view.container.textContent).toBe("firstlaterhostendactions");
});
it.each([
  ["request", "prepend", "addRequestPrepend"],
  ["request", "append", "addRequestAppend"],
  ["response", "prepend", "addResponsePrepend"],
  ["response", "append", "addResponseAppend"],
] as const)(
  "isolates malformed message slots in %s.%s",
  (kind, side, method) => {
    const register = (id: string, order: number) =>
      chatExtensions[method](id, { id, order, render: () => id });
    register("last", 20);
    register("invalid", Number.NaN);
    const broken = chatExtensions[method]("broken", {
      id: "broken",
      get render(): never {
        throw new Error("missing renderer");
      },
    });
    chatExtensions[method]("priority", {
      id: "priority",
      get order(): never {
        throw new Error("bad order");
      },
      render: () => "unexpected",
    });
    register("first", 1);
    const message = (
      <ConversationMessagePlugins
        row={{ ...row(), kind }}
        isLast
        actions="actions"
      >
        body
      </ConversationMessagePlugins>
    );
    const view = render(
      <>
        {message}
        {message}
      </>,
    );
    const expected = (slots: string) =>
      (side === "prepend"
        ? slots + "bodyactions"
        : kind === "request"
        ? "bodyactions" + slots
        : "body" + slots + "actions"
      ).repeat(2);
    expect(view.container.textContent).toBe(expected("firstlast"));
    for (const pluginId of ["broken", "priority", "invalid"])
      expect(
        auditStore
          .overrides()
          .filter(
            (entry) =>
              entry.kind === "chat.error" &&
              entry.pluginId === pluginId &&
              entry.field === kind + "." + side,
          ),
      ).toHaveLength(1);
    act(() => {
      broken.dispose();
      register("broken", 10);
    });
    expect(view.container.textContent).toBe(expected("firstbrokenlast"));
  },
);

it("separates adjacent message contributions and removes the group on disposal", () => {
  const view = render(
    <ConversationMessagePlugins row={row()} isLast actions="actions">
      body
    </ConversationMessagePlugins>,
  );
  const group = () => view.container.querySelector('[data-side="append"]');
  expect(group()).toBeNull();
  act(() => {
    for (const text of ["Source", null, "Updated"]) {
      chatExtensions.addResponseAppend("labels", {
        id: String(text),
        render: () => text && <small>{text}</small>,
      });
    }
  });
  expect(group()?.children).toHaveLength(3);
  expect(group()?.children[1]).toBeEmptyDOMElement();
  expect(screen.getByText("Source").parentElement).not.toBe(
    screen.getByText("Updated").parentElement,
  );
  act(() => chatExtensions.disposeAll("labels"));
  expect(group()).toBeNull();
  expect(view.container.textContent).toBe("bodyactions");
});

it("keeps request slots outside a replacement and recovers a throwing replacement on re-registration", () => {
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  const target = { ...row(), kind: "request" as const };
  chatExtensions.addRequestPrepend("start", {
    id: "start",
    render: () => <span>before</span>,
  });
  chatExtensions.addRequestAppend("end", {
    id: "end",
    render: () => <span>after</span>,
  });
  chatExtensions.setScalar("replace", "request.render", ({ data }) => {
    expect(data.input).toBeDefined();
    throw new Error("bad card");
  });
  const view = render(
    <ConversationMessagePlugins
      row={target}
      isLast
      actions={<span>actions</span>}
    >
      <span>host</span>
    </ConversationMessagePlugins>,
  );
  expect(view.container.textContent).toBe("beforehostactionsafter");
  expect(
    auditStore
      .overrides()
      .some(
        (record) =>
          record.field === "request.render" && record.kind === "chat.error",
      ),
  ).toBe(true);
  act(() => {
    chatExtensions.setScalar("replace", "request.render", () => (
      <span>replacement</span>
    ));
  });
  expect(view.container.textContent).toBe("beforereplacementafter");
});
it.each(["request", "response"] as const)(
  "ignores a stale action removed during %s activation",
  (kind) => {
    const click = vi.fn();
    const spec = { id: "probe", onClick: click };
    const registration =
      kind === "request"
        ? chatExtensions.addRequestAction("owner", spec)
        : chatExtensions.addAction("owner", spec);
    render(
      <div onClickCapture={() => registration.dispose()}>
        <ConversationPluginActions row={{ ...row(), kind }} />
      </div>,
    );
    fireEvent.click(screen.getByRole("button", { name: "probe" }));
    expect(click).not.toHaveBeenCalled();
  },
);
it("ignores a stale action replaced during activation until the new button is clicked", async () => {
  const original = vi.fn();
  const replacement = vi.fn();
  chatExtensions.addAction("owner", { id: "probe", onClick: original });
  const replace = vi.fn().mockImplementationOnce(() => {
    chatExtensions.overrideAction(
      "other",
      "response",
      { pluginId: "owner", id: "probe" },
      { id: "new", onClick: replacement },
    );
  });
  render(
    <div onClickCapture={replace}>
      <ConversationPluginActions row={row()} />
    </div>,
  );
  fireEvent.click(screen.getByRole("button", { name: "probe" }));
  expect(original).not.toHaveBeenCalled();
  expect(replacement).not.toHaveBeenCalled();
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "new" }));
  });
  expect(replacement).toHaveBeenCalledTimes(1);
});
it("ignores a stale action overriding copy after disposal", () => {
  const click = vi.fn();
  const registration = chatExtensions.overrideAction(
    "other",
    "response",
    { builtin: "copy" },
    { id: "probe", onClick: click },
  );
  render(
    <div onClickCapture={() => registration.dispose()}>
      <ConversationActionSlot row={row()} target={{ builtin: "copy" }}>
        <button>original</button>
      </ConversationActionSlot>
    </div>,
  );
  fireEvent.click(screen.getByRole("button", { name: "probe" }));
  expect(click).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "original" })).toBeEnabled();
});
it("prefers action render, isolates action mutation and catches asynchronous callback failures", async () => {
  const target = row();
  const ignored = vi.fn();
  const custom = chatExtensions.addAction("custom", {
    id: "custom",
    onClick: ignored,
    render: () => <button>custom-render</button>,
  });
  let rejectAction!: (cause: Error) => void;
  const pendingAction = new Promise<never>((_, reject) => {
    rejectAction = reject;
  });
  const click = vi.fn(async ({ data }: { data: unknown }) => {
    const output = (data as { output: { content: { text: string }[] }[] })
      .output;
    output[0].content[0].text = "local mutation";
    await pendingAction;
  });
  chatExtensions.addAction("bad", { id: "bad-action", onClick: click });
  render(<ConversationPluginActions row={target} />);
  fireEvent.click(screen.getByRole("button", { name: "custom-render" }));
  expect(ignored).not.toHaveBeenCalled();
  const badAction = screen.getByRole("button", { name: "bad-action" });
  badAction.focus();
  fireEvent.click(badAction);
  expect(badAction).toHaveAttribute("aria-busy", "true");
  expect(badAction).toHaveAttribute("aria-disabled", "true");
  expect(badAction).toHaveFocus();
  expect(badAction).toBeEnabled();
  fireEvent.click(badAction);
  await act(async () => rejectAction(new Error("action rejected")));
  await screen.findByRole("alert");
  expect(badAction).toHaveAttribute("aria-busy", "false");
  expect(badAction).not.toHaveAttribute("aria-disabled");
  expect(badAction).toHaveFocus();
  expect(click).toHaveBeenCalledTimes(1);
  const previousLanguage = i18n.language;
  try {
    await act(async () => {
      await i18n.changeLanguage("en");
    });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Plugin action could not be completed",
    );
    await act(async () => {
      await i18n.changeLanguage("zh");
    });
    expect(screen.getByRole("alert")).toHaveTextContent("插件操作未完成");
  } finally {
    await act(async () => {
      await i18n.changeLanguage(previousLanguage);
    });
  }
  expect(target.records[0].message.content).toBe("canonical");
  expect(
    auditStore
      .overrides()
      .some(
        (record) => record.pluginId === "bad" && record.kind === "chat.error",
      ),
  ).toBe(true);
  expect(JSON.stringify(auditStore.overrides())).not.toContain(
    "action rejected",
  );
  act(() => custom.dispose());
  expect(screen.queryByText("custom-render")).not.toBeInTheDocument();
});
it("mounts a message action once across pointer and touch layouts, and never sends it to the read-only viewer", async () => {
  const renderAction = vi.fn(() => <button>extension-action</button>);
  const entry = chatExtensions.addAction("custom", {
    id: "custom",
    render: renderAction,
  });
  const target = row();
  render(<ConversationTimeline records={target.records} />);
  expect(
    screen.getAllByRole("button", { name: "extension-action" }),
  ).toHaveLength(1);
  expect(renderAction).toHaveBeenCalledTimes(1);
  render(<ExecutionViewer records={target.records} />);
  expect(
    screen.getAllByRole("button", { name: "extension-action" }),
  ).toHaveLength(1);
  expect(renderAction).toHaveBeenCalledTimes(1);
  act(() => entry.dispose());
  await waitFor(() =>
    expect(screen.queryByText("extension-action")).not.toBeInTheDocument(),
  );
});

it("preserves a code plugin's form and scoped identity across streamed Markdown reparsing, then restores raw code on disposal", async () => {
  let mounts = 0;
  const seen: Array<{
    blockId: string;
    agentId: string;
    sessionId: string;
    isStreaming: boolean;
    source: string;
  }> = [];
  const extension = chatExtensions.addCodeBlock(
    "openui-probe",
    "openui-lang",
    function Probe(props) {
      const [value, setValue] = useState("");
      useEffect(() => {
        mounts++;
      }, []);
      seen.push(props);
      return (
        <>
          <input
            aria-label="plugin form"
            value={value}
            onChange={(event) => setValue(event.target.value)}
          />
          <span>{props.source}</span>
        </>
      );
    },
  );
  const messages = (text: string, status: string) =>
    readHistoryRecords(
      { agentId: "agent-A", chatId: "canonical-chat" },
      [
        {
          id: "message",
          role: "assistant",
          type: "message",
          status,
          content: String.raw`Formula \(x^2\).` + "\n\n" + text,
        },
      ],
      "page",
    );
  const view = render(
    <ConversationTimeline
      records={messages("```openui-lang\ninitial", "in_progress")}
    />,
  );
  // Verify the loaded renderer, not the transient plain-text fallback.
  await act(async () => {
    await vi.dynamicImportSettled();
  });
  const form = await screen.findByRole("textbox", { name: "plugin form" });
  await waitFor(() =>
    expect(view.container.querySelector(".katex")).toBeInTheDocument(),
  );
  fireEvent.change(form, { target: { value: "keep my edits" } });
  const blockId = seen[seen.length - 1]!.blockId;
  view.rerender(
    <ConversationTimeline
      records={messages("```openui-lang\ninitial", "completed")}
    />,
  );
  await waitFor(() =>
    expect(seen[seen.length - 1]).toMatchObject({
      blockId,
      source: "initial",
      isStreaming: false,
    }),
  );
  expect(form).toHaveValue("keep my edits");
  view.rerender(
    <ConversationTimeline
      records={messages(
        "```openui-lang\ninitial extended\n```\nFinal answer",
        "completed",
      )}
    />,
  );
  await waitFor(() =>
    expect(seen[seen.length - 1]).toMatchObject({
      blockId,
      agentId: "agent-A",
      sessionId: "canonical-chat",
      isStreaming: false,
      source: "initial extended",
    }),
  );
  expect(screen.getByRole("textbox", { name: "plugin form" })).toBe(form);
  expect(form).toHaveValue("keep my edits");
  expect(mounts).toBe(1);
  expect(screen.getByText("Final answer")).toBeInTheDocument();
  act(() => extension.dispose());
  await act(async () => {
    await vi.dynamicImportSettled();
  });
  expect(
    screen.queryByRole("textbox", { name: "plugin form" }),
  ).not.toBeInTheDocument();
  expect(view.container.querySelector(".qwenpaw-code-block")).toHaveTextContent(
    "initial extended",
  );
  await waitFor(() =>
    expect(
      view.container.querySelector(".qwenpaw-code-block button"),
    ).toBeInTheDocument(),
  );
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  act(() => {
    chatExtensions.addCodeBlock("broken-code", "openui-lang", () => {
      throw new Error("broken code renderer");
    });
  });
  expect(
    view.container.querySelector(".qwenpaw-code-block"),
  ).toBeInTheDocument();
  expect(
    auditStore
      .overrides()
      .some(
        (record) =>
          record.field === "response.codeBlocks" &&
          record.kind === "chat.error",
      ),
  ).toBe(true);
  act(() => {
    chatExtensions.addCodeBlock("broken-code", "openui-lang", () => (
      <span>recovered code</span>
    ));
  });
  expect(await screen.findByText("recovered code")).toBeInTheDocument();
});
it("does not activate code plugins in user text or a read-only execution viewer", async () => {
  const plugin = vi.fn(() => <button>interactive code</button>);
  chatExtensions.addCodeBlock("plugin", "openui-lang", plugin);
  const records = readHistoryRecords(
    { agentId: "A", chatId: "chat" },
    [{ id: "user", role: "user", content: "```openui-lang\nuser code\n```" }],
    "page",
  );
  const view = render(<ConversationTimeline records={records} />);
  await act(async () => {
    await vi.dynamicImportSettled();
  });
  expect(plugin).not.toHaveBeenCalled();
  view.unmount();
  const readonly = render(
    <ExecutionViewer
      records={records.map((record) => ({
        ...record,
        message: { ...record.message, role: "assistant" },
      }))}
    />,
  );
  await act(async () => {
    await vi.dynamicImportSettled();
  });
  expect(plugin).not.toHaveBeenCalled();
  expect(
    readonly.container.querySelector(".qwenpaw-code-block"),
  ).toHaveTextContent("user code");
});

function openToolProcess(container: HTMLElement, openTool = false) {
  const process = container.querySelector<HTMLDetailsElement>(
    "details[data-turn-process]",
  )!;
  process.open = true;
  fireEvent(process, new Event("toggle"));
  if (openTool) {
    const detail = process.querySelector("details")!;
    detail.open = true;
    fireEvent(detail, new Event("toggle"));
  }
  return process;
}

async function openConflictingTools(container: HTMLElement) {
  const wrappers = [...container.querySelectorAll("details")].filter(
    (detail) => !detail.parentElement?.closest("details"),
  );
  expect(wrappers).toHaveLength(2);
  for (const wrapper of wrappers) {
    wrapper.open = true;
    fireEvent(wrapper, new Event("toggle"));
  }
  await waitFor(() => {
    for (const wrapper of wrappers) {
      expect(wrapper.querySelectorAll("details")).toHaveLength(1);
    }
  });
  const [call, result] = wrappers.map(
    (wrapper) => wrapper.querySelector("details")!,
  );
  expect(call.querySelector("summary")).toHaveTextContent("lookup");
  expect(result.querySelector("summary")).toHaveTextContent("other");
  for (const step of [call, result]) {
    step.open = true;
    fireEvent(step, new Event("toggle"));
  }
}

it.each(["conflict", "missing"])(
  "keeps a snapshot renderer out of a %s tool association",
  async (association) => {
    const records = projectInboxTrace(
      { kind: "inbox-run", agentId: "A", runId: "run" },
      {
        run_id: "run",
        meta: {},
        status: "completed",
        created_at: 0,
        completed_at: 1,
        events: [
          ...(association === "missing"
            ? []
            : [
                {
                  at: 0,
                  event: {
                    role: "assistant",
                    content: [
                      { type: "tool_use", name: "lookup", id: "c", input: {} },
                    ],
                  },
                },
              ]),
          {
            at: 1,
            event: {
              role: "tool",
              content: [
                {
                  type: "tool_result",
                  name: association === "missing" ? "lookup" : "other",
                  tool_use_id: "c",
                  output: "unmatched output",
                },
              ],
            },
          },
        ],
      },
    );
    const snapshot = vi.fn(() => null);
    const registration = chatExtensions.addToolRender(
      "snapshot",
      "lookup",
      () => null,
      { renderSnapshot: snapshot },
    );
    const view = render(<ReadOnlyExecutionContent records={records} />);
    const details = view.container.querySelector("details")!;
    details.open = true;
    fireEvent(details, new Event("toggle"));
    if (association === "conflict") {
      await waitFor(() =>
        expect(details.querySelectorAll("details")).toHaveLength(2),
      );
      const [call, result] = details.querySelectorAll("details");
      expect(call.querySelector("summary")).toHaveTextContent("lookup");
      expect(result.querySelector("summary")).toHaveTextContent("other");
      result.open = true;
      fireEvent(result, new Event("toggle"));
    }
    await screen.findByText(/unmatched output/);
    expect(snapshot).not.toHaveBeenCalled();
    view.unmount();
    registration.dispose();
  },
);

it.each(["chat", "inbox-run"] as const)(
  "isolates the snapshot renderer in %s and keeps raw evidence on failures",
  async (kind) => {
    const args = { query: "original" };
    const source =
      kind === "chat"
        ? { kind, agentId: "A", chatId: "canonical" }
        : { kind, agentId: "A", runId: "run" };
    const records: ExecutionRecord[] =
      source.kind === "chat"
        ? readHistoryRecords(
            { agentId: "A", chatId: "canonical" },
            [
              {
                role: "assistant",
                type: "function_call",
                content: [
                  {
                    type: "data",
                    data: { name: "lookup", call_id: "c", arguments: args },
                  },
                ],
              },
              {
                role: "tool",
                type: "function_call_output",
                status: "completed",
                content: [
                  {
                    type: "data",
                    data: { call_id: "c", output: "raw output" },
                  },
                ],
              },
            ],
            "one",
          )
        : projectInboxTrace(source, {
            run_id: "run",
            meta: {},
            status: "completed",
            created_at: 0,
            completed_at: 1,
            events: [
              {
                at: 0,
                event: {
                  role: "assistant",
                  content: [
                    { type: "tool_use", name: "lookup", id: "c", input: args },
                  ],
                },
              },
              {
                at: 1,
                event: {
                  role: "tool",
                  content: [
                    {
                      type: "tool_result",
                      tool_use_id: "c",
                      output: "raw output",
                    },
                  ],
                },
              },
            ],
          });
    const original = structuredClone(records);
    const interactive = vi.fn(() => <button>Interactive command</button>);
    const seen = vi.fn();
    const getInfo = vi
      .spyOn(toolCallsApi, "getInfo")
      .mockRejectedValue(new Error("unexpected call"));
    const policy = vi
      .spyOn(toolCallsApi, "getOffloadPolicy")
      .mockRejectedValue(new Error("unexpected policy"));
    function Snapshot(props: ChatToolSnapshotProps) {
      const session = useToolCallSessionId();
      const control = useToolCallControl(session || "stale", "c", true);
      seen(
        structuredClone(props),
        useContext(ToolCallControlContext),
        session,
        control.managed,
      );
      (props.input as typeof args).query = "plugin edit";
      return <span>Lookup summary</span>;
    }
    const registration = chatExtensions.addToolRender(
      "safe",
      "lookup",
      interactive,
      { renderSnapshot: Snapshot },
    );
    const view = render(
      <ToolCallControlContext.Provider
        value={
          { runtimeSessionId: "private" } as NonNullable<
            React.ContextType<typeof ToolCallControlContext>
          >
        }
      >
        <ReadOnlyExecutionContent records={records} />
      </ToolCallControlContext.Provider>,
    );
    expect(seen).not.toHaveBeenCalled();
    const details = view.container.querySelector("details")!;
    details.open = true;
    fireEvent(details, new Event("toggle"));
    await screen.findByText("raw output");
    expect(screen.getByText("Lookup summary")).toBeVisible();
    expect(getInfo).not.toHaveBeenCalled();
    expect(policy).not.toHaveBeenCalled();
    expect(seen.mock.calls[0]).toEqual([
      {
        source,
        toolName: "lookup",
        input: { query: "original" },
        output: "raw output",
        status: "completed",
      },
      null,
      "",
      false,
    ]);
    expect(records).toEqual(original);
    let shadow!: ReturnType<typeof chatExtensions.addToolRender>;
    act(() => {
      shadow = chatExtensions.addToolRender("ordinary", "lookup", interactive);
    });
    expect(screen.queryByText("Lookup summary")).toBeNull();
    expect(screen.getByText("raw output")).toBeVisible();
    act(() => shadow.dispose());
    expect(screen.getByText("Lookup summary")).toBeVisible();
    const error = vi
      .spyOn(console, "error")
      .mockImplementation(() => undefined);
    act(() => {
      chatExtensions.addToolRender("broken", "lookup", interactive, {
        renderSnapshot: () => {
          throw new Error("broken snapshot");
        },
      });
    });
    expect(screen.queryByText("Lookup summary")).toBeNull();
    expect(screen.getByText("raw output")).toBeVisible();
    act(() => chatExtensions.disposeAll("broken"));
    expect(screen.getByText("Lookup summary")).toBeVisible();
    act(() => registration.dispose());
    expect(screen.queryByText("Lookup summary")).toBeNull();
    expect(interactive).not.toHaveBeenCalled();
    expect(records).toEqual(original);
    error.mockRestore();
    view.unmount();
  },
);

it("uses registered tool renderers only in main chat, isolates data and restores raw output after disposal", async () => {
  const records = readHistoryRecords(
    { agentId: "A", chatId: "canonical" },
    [
      {
        id: "call",
        role: "assistant",
        type: "plugin_call",
        status: "completed",
        content: [
          {
            type: "data",
            data: {
              name: "lookup",
              call_id: "tool-1",
              arguments: { query: "original" },
            },
          },
        ],
      },
      {
        id: "result",
        role: "tool",
        type: "plugin_call_output",
        status: "completed",
        content: [
          {
            type: "data",
            data: { name: "lookup", call_id: "tool-1", output: "raw output" },
          },
        ],
      },
    ],
    "history",
  );
  const renderer = vi.fn((props: Record<string, unknown>) => {
    const data = props.data as {
      content: { data: { arguments?: { query: string }; output?: string } }[];
    };
    expect(data.content[1].data.output).toBe("raw output");
    data.content[0].data.arguments!.query = "display only";
    return <span>plugin tool result</span>;
  });
  const registration = chatExtensions.addToolRender(
    "tool-plugin",
    "lookup",
    renderer,
  );
  const view = render(<ExecutionViewer records={records} />);
  const openProcess = async () => {
    const details = view.container.querySelector("details")!;
    details.open = true;
    fireEvent(details, new Event("toggle"));
    await act(async () => {});
  };
  await openProcess();
  expect(renderer).not.toHaveBeenCalled();
  view.rerender(<ConversationTimeline records={records} />);
  openToolProcess(view.container, true);
  await screen.findByText("plugin tool result");
  expect(records[0].message.content).toEqual([
    {
      type: "data",
      data: {
        name: "lookup",
        call_id: "tool-1",
        arguments: { query: "original" },
      },
    },
  ]);
  const conflict = structuredClone(records);
  (conflict[1].message.content as { data: { name: string } }[])[0].data.name =
    "other";
  renderer.mockClear();
  view.rerender(<ConversationTimeline records={conflict} />);
  await openConflictingTools(view.container);
  expect(renderer).not.toHaveBeenCalled();
  expect(await screen.findByText(/raw output/)).toBeInTheDocument();
  view.rerender(<ConversationTimeline records={records} />);
  await screen.findByText("plugin tool result");
  act(() => registration.dispose());
  await screen.findByText("raw output");
  expect(screen.queryByText("plugin tool result")).not.toBeInTheDocument();
  const faulty = chatExtensions.addToolRender("tool-plugin", "lookup", () => {
    throw new Error("bad card");
  });
  await act(async () => {});
  expect(screen.getByText("raw output")).toBeInTheDocument();
  act(() => faulty.dispose());
  act(() => {
    chatExtensions.addToolRender("tool-plugin", "lookup", renderer);
  });
  await screen.findByText("plugin tool result");
});

it.each(["request", "response"] as const)(
  "applies registered %s cards with detached data, priority and live recovery only in main chat",
  async (kind) => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const code =
      kind === "request"
        ? "AgentScopeRuntimeRequestCard"
        : "AgentScopeRuntimeResponseCard";
    const field = kind === "request" ? "input" : "output";
    const records = readHistoryRecords(
      { agentId: "A", chatId: "chat" },
      [
        {
          id: "original",
          role: kind === "request" ? "user" : "assistant",
          content: "original text",
        },
      ],
      "card-page",
    );
    const submit = vi.fn();
    const renderer = vi.fn((props: Record<string, unknown>) => {
      const messages = (
        props.data as Record<string, Array<{ content: unknown }>>
      )[field];
      messages[0].content = "display mutation";
      const context = props.context as {
        onInput: { onSubmit(input: { query: string }): void };
      };
      return (
        <button
          onClick={() => context.onInput.onSubmit({ query: "from card" })}
        >
          custom card
        </button>
      );
    });
    const registration = chatExtensions.addCard("card", code, renderer);
    const view = render(<ExecutionViewer records={records} />);
    await screen.findByText("original text");
    expect(renderer).not.toHaveBeenCalled();
    view.rerender(<ConversationTimeline records={records} onSubmit={submit} />);
    fireEvent.click(await screen.findByRole("button", { name: "custom card" }));
    expect(submit).toHaveBeenCalledExactlyOnceWith({ query: "from card" });
    expect(records[0].message.content).toBe("original text");
    expect(renderer.mock.calls[0][0]).toMatchObject({
      code,
      index: 0,
      isLast: true,
    });
    let overlay!: ReturnType<typeof chatExtensions.addCard>;
    act(() => {
      overlay = chatExtensions.addCard("overlay", code, () => (
        <span>overlay card</span>
      ));
    });
    expect(screen.getByText("overlay card")).toBeInTheDocument();
    expect(screen.queryByText("custom card")).not.toBeInTheDocument();
    act(() => overlay.dispose());
    expect(screen.getByText("custom card")).toBeInTheDocument();
    act(() => registration.dispose());
    await screen.findByText("original text");
    act(() => {
      chatExtensions.addCard("broken", code, () => {
        throw new Error("bad card");
      });
    });
    expect(screen.getByText("original text")).toBeInTheDocument();
    act(() => {
      chatExtensions.addCard("broken", code, renderer);
    });
    expect(screen.getByText("custom card")).toBeInTheDocument();
  },
);

it.each([
  "Text",
  "AgentScopeRuntimeRequestCard",
  "AgentScopeRuntimeResponseCard",
])(
  "revokes saved %s submissions across disable, replacement and unmount",
  (code) => {
    const records = readHistoryRecords(
      { agentId: "A", chatId: "chat" },
      [
        {
          id: "one",
          role: code.endsWith("ResponseCard") ? "assistant" : "user",
          content: "input",
        },
      ],
      "card-page",
    );
    type Submit = WelcomeRenderProps["onSubmit"];
    let saved!: Submit;
    const first = vi.fn();
    const latest = vi.fn();
    const input = { query: "card action" };
    chatExtensions.addCard("base", code, ({ context }) => {
      const { onInput } = context as { onInput: { onSubmit?: Submit } };
      if (onInput.onSubmit) saved = onInput.onSubmit;
      return <span>card</span>;
    });
    const timeline = (onSubmit?: Submit) => (
      <ConversationTimeline records={records} onSubmit={onSubmit} />
    );
    const view = render(timeline(first));
    const initial = saved;
    view.rerender(timeline(latest));
    initial(input);
    expect(first).not.toHaveBeenCalled();
    expect(latest).toHaveBeenCalledOnce();
    view.rerender(timeline());
    initial(input);
    view.rerender(timeline(latest));
    initial(input);
    expect(latest).toHaveBeenCalledOnce();
    const active = saved;
    let overlay!: ReturnType<typeof chatExtensions.addCard>;
    act(() => {
      overlay = chatExtensions.addCard("overlay", code, () => (
        <span>overlay</span>
      ));
      active(input);
    });
    act(() => overlay.dispose());
    active(input);
    expect(latest).toHaveBeenCalledOnce();
    saved(input);
    expect(latest).toHaveBeenCalledTimes(2);
    view.unmount();
    saved(input);
    expect(latest).toHaveBeenCalledTimes(2);
  },
);

it("revokes saved file previews on disable, replacement, chat change and unmount", () => {
  type Preview = (file: { url: string; name: string }) => void;
  let saved!: Preview;
  const file = { url: "/media/notes.txt", name: "notes.txt" };
  const preview = vi.fn();
  const latest = vi.fn();
  chatExtensions.addCard("files", "Files", ({ onClick }) => {
    if (onClick) saved = onClick as Preview;
    return <button>preview file</button>;
  });
  const timeline = (chatId: string, onOpenFile?: typeof preview) => (
    <ConversationTimeline
      records={readHistoryRecords(
        { agentId: "A", chatId },
        [
          {
            id: "same",
            role: "user",
            content: [{ type: "file", file_id: file.url }],
          },
        ],
        "files",
      )}
      onOpenFile={onOpenFile}
    />
  );
  const view = render(timeline("one", preview));
  const initial = saved;
  const button = screen.getByRole("button", { name: "preview file" });
  button.focus();
  view.rerender(timeline("one", latest));
  initial(file);
  expect(preview).not.toHaveBeenCalled();
  expect(latest).toHaveBeenCalledExactlyOnceWith(
    { agentId: "A", chatId: "one" },
    expect.objectContaining({ path: file.url }),
    button,
  );
  view.rerender(timeline("one"));
  initial(file);
  view.rerender(timeline("one", latest));
  initial(file);
  expect(latest).toHaveBeenCalledOnce();
  const active = saved;
  let overlay!: ReturnType<typeof chatExtensions.addCard>;
  act(() => {
    overlay = chatExtensions.addCard("replacement", "Files", () => null);
    active(file);
  });
  act(() => overlay.dispose());
  active(file);
  expect(latest).toHaveBeenCalledOnce();
  const restored = saved;
  restored(file);
  view.rerender(timeline("two", latest));
  restored(file);
  expect(latest).toHaveBeenCalledTimes(2);
  saved(file);
  expect(latest.mock.lastCall?.[0]).toEqual({ agentId: "A", chatId: "two" });
  view.unmount();
  saved(file);
  expect(latest).toHaveBeenCalledTimes(3);
});

it("provides playable local and inline media to request cards and isolates invalid sources", async () => {
  const content = [
    { type: "text", text: "Media request" },
    { type: "image", image_url: "/media/photo #1.png" },
    { type: "image", image_url: "javascript:invalid", filename: "bad.png" },
    { type: "audio", data: "/media/voice.wav", format: "wav" },
    { type: "video", video_url: "C:\\media\\demo.mp4" },
    {
      type: "image",
      source: { type: "base64", media_type: "image/png", data: "AA==" },
    },
    {
      type: "audio",
      source: { type: "url", url: "https://example.org/a.wav" },
    },
    {
      type: "audio",
      format: "wav",
      audio_url: "/media/voice",
      data: "/media/voice",
    },
    {
      type: "audio",
      format: "wav",
      source: { type: "url", url: "/media/speech" },
    },
    { type: "audio", format: "wav", url: "/media/clip" },
    { type: "audio", format: "wav", data: "UklGRg==" },
  ];
  const records = readHistoryRecords(
    { agentId: "A", chatId: "canonical" },
    [{ id: "request", role: "user", content }],
    "local-media",
  );
  const original = structuredClone(records);
  const view = render(<ConversationTimeline records={records} />);
  await screen.findByText("Media request");
  const sources = (selector: string) =>
    Array.from(view.container.querySelectorAll(selector), (el) =>
      el.getAttribute("src"),
    );
  const images = sources("img");
  const audio = sources("audio");
  const videos = sources("video");
  expect(images[0]).toContain("media/photo%20%231.png");
  expect(images[1]).toBe("data:image/png;base64,AA==");
  expect(audio[0]).toContain("media/voice.wav");
  expect(audio[1]).toBe("https://example.org/a.wav");
  expect(audio[2]).toContain("/files/preview/media/voice");
  expect(audio[3]).toContain("/files/preview/media/speech");
  expect(audio[4]).toContain("/files/preview/media/clip");
  expect(audio[5]).toBe("data:audio/wav;base64,UklGRg==");
  expect(videos[0]).toContain("C%3A/media/demo.mp4");
  const data = new Map<string, unknown>();
  act(() => {
    for (const name of ["Images", "Audios", "Videos"]) {
      chatExtensions.addCard("local-media", name, (props) => {
        data.set(name, props.data);
        return <span>{name}</span>;
      });
    }
  });
  try {
    await screen.findByText("Images");
    expect(data.get("Images")).toEqual(images.map((url) => ({ url })));
    expect(data.get("Audios")).toEqual(audio.map((src) => ({ src })));
    expect(data.get("Videos")).toEqual(videos.map((src) => ({ src })));
    expect(
      screen.getByText(/bad\.png/).closest("[data-user-attachments]"),
    ).not.toBeNull();
    expect(
      screen.getByText("Media request").closest("[data-user-text]"),
    ).not.toBeNull();
    expect(records).toEqual(original);
  } finally {
    view.unmount();
    chatExtensions.disposeAll("local-media");
  }
});

it("consumes grouped user content cards without changing assistant or read-only rendering", async () => {
  const content = [
    { type: "text", text: "user text" },
    { type: "image", image_url: "https://example.com/a.png" },
    { type: "audio", audio_url: "https://example.com/a.mp3" },
    { type: "image", image_url: "https://example.com/b.png" },
    {
      type: "video",
      video_url: "https://example.com/a.mp4",
      video_poster: "poster.png",
    },
    {
      type: "file",
      file_url: "https://example.com/report.txt",
      file_name: "report.txt",
      file_size: 10,
    },
    {
      type: "file",
      file_id: "/media/old.txt",
      file_name: "  ",
      fileName: "archive.txt",
      file_size: 7,
    },
  ];
  const original = structuredClone(content);
  const records = readHistoryRecords(
    { agentId: "A", chatId: "canonical" },
    [
      { id: "request", role: "user", content },
      { id: "reply", role: "assistant", content: "assistant text" },
    ],
    "content-cards",
  );
  const data = new Map<string, unknown>();
  const renderer = vi.fn((props: Record<string, unknown>) => {
    const code = String(props.code);
    data.set(code, structuredClone(props.data));
    if (code === "Files")
      return (
        <button
          onClick={() =>
            (props.onClick as (file: unknown) => void)(
              (props.data as unknown[])[0],
            )
          }
        >
          plugin file preview
        </button>
      );
    if (code === "Text")
      (props.data as { content: string }).content = "display only";
    return <span>{`registered ${code}`}</span>;
  });
  const registrations = ["Text", "Images", "Audios", "Videos", "Files"].map(
    (name) => chatExtensions.addCard("media-plugin", name, renderer),
  );
  const view = render(<ExecutionViewer records={records} />);
  await screen.findByText("user text");
  expect(renderer).not.toHaveBeenCalled();
  const open = vi.fn();
  view.rerender(<ConversationTimeline records={records} onOpenFile={open} />);
  await screen.findByText("registered Text");
  expect(
    screen.getByText("registered Text").closest("[data-user-text]"),
  ).not.toBeNull();
  expect(
    screen.getByText("registered Videos").closest("[data-user-attachments]"),
  ).not.toBeNull();
  expect(screen.getByText("assistant text")).toBeInTheDocument();
  expect(data.get("Text")).toEqual({ content: "user text", raw: true });
  expect(data.get("Images")).toEqual([
    { url: "https://example.com/a.png" },
    { url: "https://example.com/b.png" },
  ]);
  expect(data.get("Audios")).toEqual([{ src: "https://example.com/a.mp3" }]);
  expect(data.get("Videos")).toEqual([
    { src: "https://example.com/a.mp4", poster: "poster.png" },
  ]);
  expect(data.get("Files")).toEqual([
    { url: "https://example.com/report.txt", name: "report.txt", size: 10 },
    { url: "/media/old.txt", name: "archive.txt", size: 7 },
  ]);
  expect(content).toEqual(original);
  fireEvent.click(screen.getByRole("button", { name: "plugin file preview" }));
  expect(open).toHaveBeenCalledExactlyOnceWith(
    { agentId: "A", chatId: "canonical" },
    {
      url: "https://example.com/report.txt",
      path: "https://example.com/report.txt",
      name: "report.txt",
    },
    expect.any(HTMLElement),
  );
  let broken!: ReturnType<typeof chatExtensions.addCard>;
  act(() => {
    broken = chatExtensions.addCard("broken-media", "Images", () => {
      throw new Error("broken media renderer");
    });
  });
  expect(
    view.container.querySelector(
      'article[data-role="user"] img[src="https://example.com/a.png"]',
    ),
  ).toBeInTheDocument();
  expect(screen.getByText("registered Text")).toBeInTheDocument();
  act(() => broken.dispose());
  expect(screen.getByText("registered Images")).toBeInTheDocument();
  act(() => registrations.forEach((entry) => entry.dispose()));
  await screen.findByText("user text");
  expect(screen.queryByText("registered Text")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "plugin file preview" }),
  ).not.toBeInTheDocument();
});

it("opens a tool file in its own conversation with the original trigger", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("ok"));
  const scope = { agentId: "A", chatId: "canonical" };
  const call = { name: "lookup", call_id: "c" };
  const records = readHistoryRecords(
    scope,
    [
      {
        role: "assistant",
        type: "function_call",
        status: "completed",
        content: [
          {
            type: "data",
            data: { ...call, arguments: { file_path: "/focus.txt" } },
          },
        ],
      },
      {
        role: "tool",
        type: "function_call_output",
        status: "completed",
        content: [
          { type: "data", data: { ...call, state: "success", output: "ok" } },
        ],
      },
    ],
    "history",
  );
  registerLegacyTool(adaptCardForV1(SendFileCard));
  const runtime = createConversationRuntime({
    ...scope,
    runtimeSessionId: "runtime",
    userId: "user",
    channel: "console",
  });
  const owner = createToolCardOwner(
    runtime.toolControl,
    runtime.backgroundTasks,
  );
  const open = vi.fn();
  const view = render(
    <ToolCallControlContext.Provider value={owner}>
      <ConversationTimeline records={records} onOpenFile={open} />
    </ToolCallControlContext.Provider>,
    { wrapper: PluginProvider },
  );
  try {
    openToolProcess(view.container, true);
    await act(async () => {
      await vi.dynamicImportSettled();
    });
    const trigger = await screen.findByRole("button", { name: "focus.txt" });
    fireEvent.click(trigger);
    expect(open).toHaveBeenCalledWith(
      scope,
      {
        name: "focus.txt",
        path: "/focus.txt",
        url: expect.stringContaining("focus.txt"),
      },
      trigger,
    );
  } finally {
    view.unmount();
    runtime.dispose();
  }
});

it.each([
  { result: { is_error: true }, expected: "error" },
  {
    result: { provider_type: "commandExecution", status: "failed" },
    expected: "error",
  },
  { result: { state: "cancelled" }, expected: "interrupted" },
  { result: { state: "success" }, expected: "done" },
  { result: { state: "running" }, expected: "fallback" },
  { result: {}, expected: "fallback", historical: true },
  { result: { name: "other" }, expected: "fallback" },
])(
  "keeps legacy cards consistent with tool evidence: %j",
  async ({ result, expected, historical }) => {
    const scope = { agentId: "agent", chatId: "chat" };
    const records = readHistoryRecords(
      scope,
      [
        {
          id: "call",
          role: "assistant",
          type: "plugin_call",
          status: "completed",
          content: [
            {
              type: "data",
              data: { name: "lookup", call_id: "id", arguments: "{}" },
            },
          ],
        },
        {
          id: "result",
          role: "tool",
          type: "plugin_call_output",
          status: "completed",
          metadata: historical
            ? { metadata: { third_party_backend: "codex" } }
            : undefined,
          content: [
            {
              type: "data",
              data: {
                name: "lookup",
                call_id: "id",
                output: "raw evidence",
                ...result,
              },
            },
          ],
        },
      ],
      "history",
    );
    const original = JSON.stringify(records);
    const card = vi.fn(({ content }) => (
      <span>Card {content.interrupted ? "interrupted" : content.status}</span>
    ));
    registerLegacyTool(adaptCardForV1(card));
    const runtime = createConversationRuntime({
      ...scope,
      runtimeSessionId: "runtime",
      userId: "user",
      channel: "console",
    });
    const owner = createToolCardOwner(
      runtime.toolControl,
      runtime.backgroundTasks,
    );
    const view = render(
      <ToolCallControlContext.Provider value={owner}>
        <ConversationTimeline records={records} />
      </ToolCallControlContext.Provider>,
      { wrapper: PluginProvider },
    );
    try {
      if (!("name" in result)) openToolProcess(view.container, true);
      await act(async () => {
        await vi.dynamicImportSettled();
      });
      if (expected === "fallback") {
        if ("name" in result) await openConflictingTools(view.container);
        expect(await screen.findByText(/raw evidence/)).toBeInTheDocument();
        expect(card).not.toHaveBeenCalled();
      } else
        expect(await screen.findByText("Card " + expected)).toBeInTheDocument();
      expect(JSON.stringify(records)).toBe(original);
    } finally {
      view.unmount();
      runtime.dispose();
    }
  },
);

it("loads legacy tool renderers only on expansion with an owner and restores them after override, failure and unload", async () => {
  const scope = { agentId: "agent", chatId: "chat" };
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "request",
        role: "user",
        content: "Run lookup",
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "turn",
            turn_seq: 1,
            ordinal: 0,
          },
          qwenpaw_turn_state: { status: "canceled" },
        },
      },
      {
        id: "call",
        role: "assistant",
        type: "function_call",
        status: "completed",
        content: [
          {
            type: "data",
            data: {
              call_id: "owned",
              name: "lookup",
              arguments: { query: "original" },
            },
          },
        ],
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "turn",
            turn_seq: 1,
            ordinal: 1,
          },
        },
      },
    ],
    "history",
  );
  const original = JSON.stringify(records);
  const renderCard = vi.fn(({ content }) => (
    <span>Legacy status: {content.status}</span>
  ));
  const adapted = adaptCardForV1(renderCard);
  registerLegacyTool(adapted);
  const runtime = createConversationRuntime({
    ...scope,
    runtimeSessionId: "runtime",
    userId: "user",
    channel: "console",
  });
  const owner = createToolCardOwner(
    runtime.toolControl,
    runtime.backgroundTasks,
  );
  const timeline = () => (
    <ToolCallControlContext.Provider value={owner}>
      <ConversationTimeline
        records={records}
        historyHasNewer={historyHasNewer}
      />
    </ToolCallControlContext.Provider>
  );
  let historyHasNewer = false;
  const view = render(timeline(), { wrapper: PluginProvider });
  let override: ReturnType<typeof chatExtensions.addToolRender> | undefined;
  try {
    expect(renderCard).not.toHaveBeenCalled();
    const process = openToolProcess(view.container);
    expect(renderCard).not.toHaveBeenCalled();
    const detail = process.querySelector("details")!;
    detail.open = true;
    fireEvent(detail, new Event("toggle"));
    await act(async () => {
      await vi.dynamicImportSettled();
    });
    await screen.findByText("Legacy status: error");
    expect(JSON.stringify(records)).toBe(original);
    historyHasNewer = true;
    view.rerender(timeline());
    expect(screen.queryByText("Legacy status: error")).toBeNull();
    expect(view.container.textContent).toContain("original");
    historyHasNewer = false;
    view.rerender(timeline());
    await screen.findByText("Legacy status: error");
    act(() => {
      override = chatExtensions.addToolRender("override", "lookup", () => (
        <span>New override</span>
      ));
    });
    await screen.findByText("New override");
    expect(screen.queryByText("Legacy status: error")).toBeNull();
    act(() => override!.dispose());
    await screen.findByText("Legacy status: error");
    vi.spyOn(console, "error").mockImplementation(() => {});
    act(() =>
      pluginSystem.addToolRenderers(legacyPluginId, {
        lookup: () => {
          throw new Error("legacy card failed");
        },
      }),
    );
    expect(screen.queryByText("Legacy status: error")).toBeNull();
    expect(view.container.textContent).toContain("original");
    act(() =>
      pluginSystem.addToolRenderers(legacyPluginId, { lookup: adapted }),
    );
    await screen.findByText("Legacy status: error");
    act(() => pluginSystem.removePlugin(legacyPluginId));
    expect(screen.queryByText("Legacy status: error")).toBeNull();
    expect(view.container.textContent).toContain("original");
  } finally {
    override?.dispose();
    view.unmount();
    runtime.dispose();
  }
});

function runningToolRecords(status = "in_progress") {
  return readHistoryRecords(
    { agentId: "agent", chatId: "chat" },
    [
      {
        id: "call",
        role: "assistant",
        type: "function_call",
        status: "completed",
        content: [{ type: "data", data: { call_id: "owned", name: "lookup" } }],
      },
      {
        id: "output",
        role: "tool",
        type: "function_call_output",
        status,
        content: [{ type: "data", data: { call_id: "owned", name: "lookup" } }],
      },
    ],
    "live",
  );
}

function toolControlFixture() {
  type Owner = NonNullable<React.ContextType<typeof ToolCallControlContext>>;
  const offload = vi.fn<Owner["api"]["offload"]>();
  const getInfo = vi.fn<Owner["api"]["getInfo"]>().mockResolvedValue({
    tool_call_id: "owned",
    tool_name: "lookup",
    session_id: "runtime",
    chat_id: "chat",
    agent_id: "agent",
    instance_id: "instance",
    status: "running",
    elapsed: 20,
    offload_remaining: 28,
    kill_remaining: 120,
  });
  const owner: Owner = {
    runtimeSessionId: "runtime",
    api: {
      getInfo,
      offload,
      getOffloadPolicy: vi
        .fn()
        .mockResolvedValue({ default_action: "offload" }),
      cancel: vi.fn(),
      preventOffload: vi.fn(),
      extendOffload: vi.fn(),
      extendKill: vi.fn(),
    },
    hasBackgroundTask: () => false,
    registerBackgroundTask: vi.fn(),
  };
  return { getInfo, offload, owner };
}

it("keeps one execution-row control and one polling lifecycle across detail toggles", async () => {
  vi.useFakeTimers();
  registerLegacyTool(
    adaptCardForV1(({ content, isStreaming }) => (
      <ToolCardShell
        content={content}
        isStreaming={isStreaming}
        icon={null}
        title="Lookup"
      >
        <span>Lookup detail</span>
      </ToolCardShell>
    )),
  );
  const { getInfo, owner } = toolControlFixture();
  const view = render(
    <ToolCallControlContext.Provider value={owner}>
      <ConversationTimeline records={runningToolRecords()} />
    </ToolCallControlContext.Provider>,
    { wrapper: PluginProvider },
  );
  try {
    const process = view.container.querySelector<HTMLDetailsElement>(
      "details[data-turn-process]",
    )!;
    expect(process.open).toBe(false);
    await act(async () => vi.dynamicImportSettled());
    const quick = screen.getByRole("button", {
      name: i18n.t("tool.control.row.offload"),
    });
    expect(quick).not.toBeVisible();
    expect(getInfo).toHaveBeenCalledTimes(1);
    await act(async () => vi.advanceTimersByTimeAsync(1000));
    openToolProcess(view.container);
    expect(quick).toBeVisible();
    const details = process.querySelector("details")!;
    const toggle = async (open: boolean) => {
      details.open = open;
      fireEvent(details, new Event("toggle"));
      await act(async () => vi.dynamicImportSettled());
    };
    expect(
      screen.getByLabelText(
        i18n.t("tool.control.row.reminder", { seconds: 27 }),
      ),
    ).toBeVisible();
    await toggle(true);
    expect(screen.getByText("Lookup detail")).toBeVisible();
    expect(
      screen.getAllByRole("button", {
        name: i18n.t("tool.control.row.offload"),
      }),
    ).toEqual([quick]);
    expect(
      screen.queryByTitle(i18n.t("tool.control.manage")),
    ).not.toBeInTheDocument();
    await toggle(false);
    expect(screen.queryByText("Lookup detail")).toBeNull();
    expect(
      screen.getByLabelText(
        i18n.t("tool.control.row.reminder", { seconds: 27 }),
      ),
    ).toBeVisible();
    expect(getInfo).toHaveBeenCalledTimes(1);
    await act(async () => vi.advanceTimersByTimeAsync(1000));
    expect(getInfo).toHaveBeenCalledTimes(2);
    expect(owner.api.getOffloadPolicy).toHaveBeenCalledOnce();
  } finally {
    view.unmount();
    vi.useRealTimers();
  }
});

it("submits the collapsed shortcut once without changing disclosure or claiming success on acceptance", async () => {
  const { owner, offload } = toolControlFixture();
  let accept!: (result: unknown) => void;
  offload.mockImplementation(
    () =>
      new Promise((resolve) => {
        accept = resolve;
      }),
  );
  const view = render(
    <ToolCallControlContext.Provider value={owner}>
      <ConversationTimeline records={runningToolRecords()} />
    </ToolCallControlContext.Provider>,
  );
  const quick = await screen.findByRole("button", {
    name: i18n.t("tool.control.row.offload"),
  });
  const details = view.container.querySelector("details")!;
  act(() => {
    quick.click();
    quick.click();
  });
  expect(details.open).toBe(false);
  expect(offload).toHaveBeenCalledExactlyOnceWith("runtime", "owned");
  expect(quick).toHaveAccessibleName("Moving to background…");
  expect(quick).toHaveAttribute("aria-disabled", "true");
  await act(async () => accept({ status: "accepted", tool_call_id: "owned" }));
  expect(owner.registerBackgroundTask).not.toHaveBeenCalled();
  expect(quick).toHaveAccessibleName("Moving to background…");
  expect(quick).toHaveAttribute("aria-disabled", "true");
  view.rerender(
    <ToolCallControlContext.Provider value={owner}>
      <ConversationTimeline records={runningToolRecords("completed")} />
    </ToolCallControlContext.Provider>,
  );
  await waitFor(() => expect(quick).not.toBeInTheDocument());
  expect(
    screen.queryByRole("button", { name: "Running in background" }),
  ).toBeNull();
});

it("shows the reason for a rejected offload and allows retry while the tool is running", async () => {
  const { owner, offload } = toolControlFixture();
  offload.mockRejectedValueOnce(new Error("HTTP 409: cannot offload"));
  offload.mockResolvedValueOnce({ status: "accepted", tool_call_id: "owned" });
  render(
    <ToolCallControlContext.Provider value={owner}>
      <ConversationTimeline records={runningToolRecords()} />
    </ToolCallControlContext.Provider>,
  );
  const quick = await screen.findByRole("button", {
    name: "Move to background",
  });
  fireEvent.click(quick);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    i18n.t("tool.control.toast.conflict"),
  );
  expect(quick).toHaveAccessibleName("Move to background");
  expect(quick).not.toHaveAttribute("aria-disabled");
  fireEvent.click(quick);
  expect(quick).toHaveAccessibleName("Moving to background…");
  expect(screen.queryByRole("alert")).toBeNull();
  expect(offload).toHaveBeenCalledTimes(2);
});

it("does not treat an offload receipt as a successful tool result", async () => {
  const { owner } = toolControlFixture();
  const records = (source: "live" | "history") =>
    readHistoryRecords(
      { agentId: "agent", chatId: "chat" },
      [
        ["detached", "completed"],
        ["finished", "completed"],
        ["foreground", "in_progress"],
      ].flatMap(([id, status]) => {
        const position = { qwenpaw_transcript_position: { turn_id: "turn" } };
        const tool = { call_id: id, name: "execute_shell_command" };
        return [
          {
            id: `${id}-call`,
            role: "assistant" as const,
            type: "plugin_call",
            status: "completed",
            metadata: position,
            content: [
              { type: "data", data: { ...tool, arguments: { title: id } } },
            ],
          },
          {
            id: `${id}-result`,
            role: "tool" as const,
            type: "plugin_call_output",
            status,
            metadata:
              id === "detached"
                ? {
                    ...position,
                    qwenpaw_offload_instance_id: "offloaded-instance",
                  }
                : position,
            content: [{ type: "data", data: { ...tool, state: "success" } }],
          },
        ];
      }),
      source,
    );
  let task: ReturnType<NonNullable<typeof owner.background>["getTask"]>;
  const listeners = new Set<() => void>();
  owner.background = {
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    getTask: (id) => (id === "detached" ? task : undefined),
    openOutput: async () => {},
  };
  const timeline = (source: "live" | "history") => (
    <ToolCallControlContext.Provider value={owner}>
      <ConversationTimeline key={source} records={records(source)} />
    </ToolCallControlContext.Provider>
  );
  const view = render(timeline("live"));
  const summaries = () => [
    ...view.container.querySelectorAll(
      "details[data-turn-process] details > summary",
    ),
  ];
  openToolProcess(view.container);
  const detached = () =>
    summaries().find((node) => node.textContent?.includes("detached"));
  const info: ToolCallInfo = {
    tool_call_id: "detached",
    tool_name: "execute_shell_command",
    agent_id: "agent",
    session_id: "runtime",
    chat_id: "chat",
    instance_id: "offloaded-instance",
    status: "offloaded",
    elapsed: 2,
    offload_remaining: null,
    kill_remaining: 80,
    offload_reason: "user",
  };
  const publish = (value: ToolCallInfo) =>
    act(() => {
      task = { info: value, available: true };
      listeners.forEach((listener) => listener());
    });

  expect(summaries()).toHaveLength(3);
  expect(detached()).toHaveAttribute("data-status", "unknown");
  expect(
    summaries().find((node) => node.textContent?.includes("foreground")),
  ).toHaveAttribute("data-status", "running");
  publish({
    ...info,
    instance_id: "another-instance",
    status: "completed",
    end_state: "success",
  });
  view.rerender(timeline("history"));
  const process = openToolProcess(view.container);
  expect(detached()).toHaveAttribute("data-status", "unknown");
  expect(
    screen.queryByRole("button", { name: /background task completed/i }),
  ).toBeNull();
  publish(info);
  expect(detached()).toHaveAttribute("data-status", "running");
  expect(
    await screen.findByRole("button", { name: /running in background/i }),
  ).toBeVisible();

  for (const [end_state, expected] of [
    ["error", "failed"],
    ["interrupted", "cancelled"],
    ["success", "completed"],
  ] as const) {
    publish({
      ...info,
      status: "completed",
      end_state,
      started_at: 10,
      elapsed: 32.4,
    });
    expect(detached()).toHaveAttribute("data-status", expected);
    expect(summaries()).toHaveLength(3);
    expect(detached()).not.toHaveTextContent("32.4 s");
    if (end_state === "success") {
      const trace = detached()!.closest("details")!;
      trace.open = true;
      fireEvent(trace, new Event("toggle"));
      expect(within(trace).getByText("32.4 s")).toBeVisible();
    } else expect(within(process).queryByText("32.4 s")).toBeNull();
  }
});

it("locates only the verified background instance in the existing panel and keeps its real terminal status", async () => {
  const records = runningToolRecords();
  const session = {
    agentId: "agent",
    chatId: "chat",
    runtimeSessionId: "runtime",
    userId: "user",
    channel: "console",
  };
  const runtime = createConversationRuntime(session, {
    history: {
      readPage: async () => ({
        messages: records.map((r) => r.message),
        has_more: false,
      }),
    },
  });
  const owner = createToolCardOwner(
    runtime.toolControl,
    runtime.backgroundTasks,
  );
  let info: ToolCallInfo = {
    tool_call_id: "owned",
    tool_name: "lookup",
    session_id: "runtime",
    chat_id: "chat",
    agent_id: "agent",
    instance_id: "matched-instance",
    started_at: 10,
    status: "running",
    elapsed: 20,
    offload_remaining: null,
    kill_remaining: 120,
  };
  const request = vi
    .spyOn(apiRequest, "request")
    .mockImplementation(async (path) => {
      if (path.startsWith("/settings/"))
        return { default_action: "keep_foreground" };
      if (path.startsWith("/tool-calls/runtime?"))
        return {
          items: [
            {
              ...info,
              chat_id: "other-chat",
              instance_id: "wrong-instance",
              status: "offloaded",
            },
            ...(info.status === "completed" ? [] : [info]),
          ],
        };
      if (path.startsWith("/tool-calls/runtime/owned/output?"))
        return {
          tool_call_id: "owned",
          is_closed: true,
          content: [{ text: "Exact tool output" }],
        };
      if (path.startsWith("/tool-calls/runtime/owned?")) return info;
      throw new Error(`Unexpected path: ${path}`);
    });
  const timeline = (finished: boolean) => (
    <ToolCallControlContext.Provider value={owner}>
      <ConversationBackgroundTasks owner={runtime.backgroundTasks} />
      <ConversationTimeline
        key={finished ? "restored" : "live"}
        records={finished ? runningToolRecords("completed") : records}
      />
    </ToolCallControlContext.Provider>
  );
  const panelTitle = i18n.t("tool.control.bgQueue.title");
  const stream = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(async () => new Response('data: {"type":"done"}\n\n'));
  await runtime.read.refresh();
  const view = render(timeline(false));
  try {
    const process = openToolProcess(view.container);
    await screen.findByRole("button", {
      name: i18n.t("tool.control.row.offload"),
    });
    expect(screen.getByRole("button", { name: panelTitle })).toBeVisible();
    info = { ...info, status: "offloaded", offload_reason: "timeout" };
    await act(async () => runtime.backgroundTasks.refresh());
    const locate = await screen.findByRole("button", {
      name: "Running in background · lookup",
    });
    expect(
      screen.getByRole("button", { name: `${panelTitle} · 1` }),
    ).toBeVisible();
    locate.focus();
    fireEvent.click(locate);
    const task = screen.getByRole("button", { name: "lookup", expanded: true });
    expect(task).toHaveFocus();
    fireEvent.keyDown(task, { key: "Escape" });
    expect(locate).toHaveFocus();
    fireEvent.click(locate);
    process.open = false;
    fireEvent(process, new Event("toggle"));
    const reopened = screen.getByRole("button", {
      name: "lookup",
      expanded: true,
    });
    fireEvent.keyDown(reopened, { key: "Escape" });
    expect(process.querySelector("summary")).toHaveFocus();
    info = { ...info, status: "completed", end_state: "error" };
    await act(async () => runtime.backgroundTasks.refresh());
    view.rerender(timeline(true));
    expect(screen.getByRole("button", { name: panelTitle })).toBeVisible();
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Background task failed · lookup",
      }),
    );
    expect(await screen.findByText("Exact tool output")).toBeVisible();
    expect(request).toHaveBeenCalledWith(
      "/tool-calls/runtime/owned/output?chat_id=chat&instance_id=matched-instance",
      expect.objectContaining({ headers: { "X-Agent-Id": "agent" } }),
    );
    expect(stream).not.toHaveBeenCalledWith(
      expect.stringContaining("wrong-instance"),
      expect.anything(),
    );
  } finally {
    view.unmount();
    runtime.dispose();
    stream.mockRestore();
  }
});

it("locates both same-tool instances from a collapsed success group using their own titles", async () => {
  const name = "execute_shell_command";
  const messages = [
    { id: "alpha", title: "First report" },
    { id: "beta", title: "Second report" },
    { id: "fallback", title: "   " },
  ].flatMap(({ id, title }) => {
    const shared = {
      status: "completed",
      metadata: { qwenpaw_transcript_position: { turn_id: "same" } },
    };
    return [
      {
        ...shared,
        id: `${id}-call`,
        role: "assistant" as const,
        type: "function_call",
        content: [
          {
            type: "data",
            data: {
              call_id: id,
              name,
              arguments: JSON.stringify({
                title,
                command: "private arguments",
              }),
            },
          },
        ],
      },
      {
        ...shared,
        id: `${id}-result`,
        role: "tool" as const,
        type: "function_call_output",
        content: [
          { type: "data", data: { call_id: id, name, state: "success" } },
        ],
      },
    ];
  });
  const session = {
    agentId: "agent",
    chatId: "chat",
    runtimeSessionId: "runtime",
    userId: "user",
    channel: "console",
  };
  const runtime = createConversationRuntime(session, {
    history: { readPage: async () => ({ messages, has_more: false }) },
  });
  const owner = createToolCardOwner(
    runtime.toolControl,
    runtime.backgroundTasks,
  );
  const info = (id: string) => ({
    tool_call_id: id,
    tool_name: name,
    instance_id: `${id}-instance`,
    chat_id: "chat",
    session_id: "runtime",
    agent_id: "agent",
    status: "completed",
    end_state: "success",
    offload_reason: "timeout",
  });
  const request = vi
    .spyOn(apiRequest, "request")
    .mockImplementation(async (path) => {
      if (path.startsWith("/tool-calls/runtime?"))
        return { items: [info("alpha"), info("beta"), info("fallback")] };
      const id = path.split("/")[3].split("?")[0];
      if (path.includes("/output?"))
        return {
          tool_call_id: id,
          is_closed: true,
          content: [{ text: `Output ${id}` }],
        };
      return info(id);
    });
  await runtime.read.refresh();
  const view = render(
    <ToolCallControlContext.Provider value={owner}>
      <ConversationBackgroundTasks owner={runtime.backgroundTasks} />
      <ConversationTimeline records={runtime.read.getSnapshot().records} />
    </ToolCallControlContext.Provider>,
  );
  try {
    const group = view.container.querySelector("details")!;
    expect(group.open).toBe(false);
    expect(group.querySelector("summary")).not.toHaveTextContent(
      /report|lookup/,
    );
    openToolProcess(view.container);
    for (const [id, title] of [
      ["alpha", "First report"],
      ["beta", "Second report"],
      ["fallback", name],
    ]) {
      const locate = await screen.findByRole("button", {
        name: `Background task completed · ${title}`,
      });
      expect(locate).toBeVisible();
      expect(group).toContainElement(locate);
      await act(async () => fireEvent.click(locate));
      const selected = screen.getByRole("button", {
        name: title,
        expanded: true,
      });
      expect(selected).toHaveFocus();
      expect(await screen.findByText(`Output ${id}`)).toBeVisible();
      expect(request).toHaveBeenCalledWith(
        `/tool-calls/runtime/${id}/output?chat_id=chat&instance_id=${id}-instance`,
        expect.anything(),
      );
      fireEvent.keyDown(selected, { key: "Escape" });
      expect(locate).toHaveFocus();
      expect(group.open).toBe(true);
    }
    expect(view.container).not.toHaveTextContent("private arguments");
    const betaLocator = () =>
      screen.getByRole("button", {
        name: "Background task completed · Second report",
      });
    await waitFor(() => expect(group).toContainElement(betaLocator()));
    const expandedLocators = screen.getAllByRole("button", {
      name: /^Background task completed · /,
    });
    expect(expandedLocators).toHaveLength(3);
    for (const locate of expandedLocators) {
      expect(group).toContainElement(locate);
      expect(locate).not.toHaveTextContent("Background task completed");
    }
    betaLocator().focus();
    await act(async () => fireEvent.click(betaLocator()));
    expect(await screen.findByText("Output beta")).toBeVisible();
    fireEvent.keyDown(screen.getByRole("button", { name: "Second report" }), {
      key: "Escape",
    });
    expect(betaLocator()).toHaveFocus();
  } finally {
    view.unmount();
    runtime.dispose();
  }
});

it("opens foreground execution settings only on request and closes with Escape without changing the tool", async () => {
  const { owner, getInfo } = toolControlFixture();
  vi.mocked(owner.api.getOffloadPolicy).mockResolvedValue({
    default_action: "keep_foreground",
  });
  getInfo.mockImplementation(async () => ({
    tool_call_id: "owned",
    tool_name: "lookup",
    status: "running",
    elapsed: 20,
    offload_remaining: 28,
    kill_remaining: 120,
    max_internal_timeout_secs: 150,
  }));
  const view = render(
    <ToolCallControlContext.Provider value={owner}>
      <ConversationTimeline records={runningToolRecords()} />
    </ToolCallControlContext.Provider>,
  );
  const process = openToolProcess(view.container);
  const more = await screen.findByRole("button", {
    name: i18n.t("common.more"),
  });
  expect(more).toHaveAttribute("aria-expanded", "false");
  more.focus();
  fireEvent.click(more);
  const dialog = screen.getByRole("dialog");
  expect(dialog).toHaveTextContent(i18n.t("tool.control.row.keepForeground"));
  expect(dialog).toHaveTextContent(
    i18n.t("tool.control.row.elapsed", {
      seconds: 20,
      defaultValue: "{{seconds}}s",
    }),
  );
  const settings = screen.getByRole("link", {
    name: i18n.t("tool.control.row.settings"),
  });
  expect(settings).toHaveAttribute("href", "/offload-policy");
  expect(
    screen.queryByText(i18n.t("tool.control.keepMode.countdownCaption")),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", {
      name: new RegExp(`^${i18n.t("tool.control.row.extendKill")}`),
    }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: i18n.t("tool.control.row.cancel") }),
  ).toBeEnabled();
  fireEvent.keyDown(more, { key: "Tab" });
  expect(settings).toHaveFocus();
  fireEvent.keyDown(settings, { key: "Escape" });
  expect(more).toHaveFocus();
  expect(more).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(process.querySelector("details")!.open).toBe(false);
  expect(owner.api.cancel).not.toHaveBeenCalled();
  expect(owner.api.offload).not.toHaveBeenCalled();
});

it("keeps the automatic reminder independent and uses separate scoped deadline operations", async () => {
  const { owner, getInfo } = toolControlFixture();
  const response = (
    offload_remaining: number | null,
    kill_remaining: number,
  ) => ({
    status: "running" as const,
    tool_call_id: "owned",
    offload_remaining,
    kill_remaining,
  });
  vi.mocked(owner.api.extendOffload).mockResolvedValue(response(57, 119));
  vi.mocked(owner.api.extendKill).mockResolvedValue(response(57, 149));
  let confirmKeep!: (result: ReturnType<typeof response>) => void;
  vi.mocked(owner.api.preventOffload).mockImplementation(
    () =>
      new Promise((resolve) => {
        confirmKeep = resolve;
      }),
  );
  const view = render(
    <ToolCallControlContext.Provider value={owner}>
      <Input />
      <ConversationTimeline records={runningToolRecords()} />
    </ToolCallControlContext.Provider>,
  );
  const input = screen.getByRole("textbox");
  input.focus();
  const process = openToolProcess(view.container);
  const timer = await screen.findByRole("timer");
  const reminder = i18n.t("tool.control.row.reminder", { seconds: 28 });
  expect(timer).toHaveAccessibleName(reminder);
  expect(timer).toHaveTextContent(reminder);
  expect(screen.queryByText("28", { exact: true })).toBeNull();
  expect(
    screen.queryByRole("button", {
      name: i18n.t("tool.control.offloadMode.offloadNow"),
    }),
  ).not.toBeInTheDocument();
  const more = screen.getByRole("button", { name: i18n.t("common.more") });
  expect(input).toHaveFocus();
  expect(more).toHaveAttribute("aria-expanded", "false");
  expect(process.querySelector("details")!.open).toBe(false);
  expect(getInfo).toHaveBeenCalledTimes(1);
  const delay = await screen.findByRole("button", {
    name: i18n.t("tool.control.row.delay", { seconds: 30 }),
  });
  await act(async () => fireEvent.click(delay));
  expect(owner.api.extendOffload).toHaveBeenCalledExactlyOnceWith(
    "runtime",
    "owned",
    30,
  );
  expect(owner.api.extendKill).not.toHaveBeenCalled();
  expect(timer).not.toBeInTheDocument();
  fireEvent.click(more);
  await act(async () =>
    fireEvent.click(
      screen.getByRole("button", {
        name: new RegExp(`^${i18n.t("tool.control.row.extendKill")}`),
      }),
    ),
  );
  expect(owner.api.extendKill).toHaveBeenCalledExactlyOnceWith(
    "runtime",
    "owned",
    30,
  );
  const keep = screen.getByRole("button", {
    name: i18n.t("tool.control.keep"),
  });
  act(() => {
    keep.click();
    keep.click();
  });
  expect(owner.api.preventOffload).toHaveBeenCalledExactlyOnceWith(
    "runtime",
    "owned",
  );
  expect(
    screen.queryByText(i18n.t("tool.control.row.kept")),
  ).not.toBeInTheDocument();
  await act(async () => confirmKeep(response(null, 148)));
  expect(screen.getByText(i18n.t("tool.control.row.kept"))).toBeVisible();
  expect(
    screen.queryByRole("button", { name: i18n.t("tool.control.row.delay") }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: i18n.t("tool.control.row.offload") }),
  ).toBeEnabled();
  expect(process.querySelector("details")!.open).toBe(false);
});

it("does not offer writes for terminal, read-only or unconfirmed coordinator entries", async () => {
  const { owner, getInfo } = toolControlFixture();
  getInfo.mockRejectedValue(new Error("404 tool call not found"));
  const timeline = (status: string) => (
    <ToolCallControlContext.Provider value={owner}>
      <ConversationTimeline records={runningToolRecords(status)} />
    </ToolCallControlContext.Provider>
  );
  const view = render(timeline("completed"));
  const assertNoWrites = () => {
    expect(
      screen.queryByRole("button", {
        name: i18n.t("tool.control.row.offload"),
      }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: i18n.t("common.more") }),
    ).not.toBeInTheDocument();
  };
  assertNoWrites();
  view.rerender(
    <ToolCallControlContext.Provider value={owner}>
      <ReadOnlyExecutionContent records={runningToolRecords()} />
    </ToolCallControlContext.Provider>,
  );
  assertNoWrites();
  expect(getInfo).not.toHaveBeenCalled();
  view.rerender(timeline("in_progress"));
  await act(async () => vi.dynamicImportSettled());
  expect(getInfo).toHaveBeenCalledWith("runtime", "owned");
  assertNoWrites();
});

it.each(["header", "response", "card", "tool"] as const)(
  "keeps history readable while a registered %s plugin is loading",
  async (surface) => {
    let resolve!: (module: { default: ComponentType }) => void;
    const module = new Promise<{ default: ComponentType }>((done) => {
      resolve = done;
    });
    const Deferred = lazy(() => module);
    const registration =
      surface === "header"
        ? chatExtensions.setScalar(
            "deferred",
            "header.leftHeader.render",
            <Deferred />,
          )
        : surface === "card"
        ? chatExtensions.addCard(
            "deferred",
            "AgentScopeRuntimeResponseCard",
            () => <Deferred />,
          )
        : surface === "tool"
        ? chatExtensions.addToolRender("deferred", "lookup", () => <Deferred />)
        : chatExtensions.setScalar("deferred", "response.render", () => (
            <Deferred />
          ));
    const records = readHistoryRecords(
      { agentId: "A", chatId: "history" },
      [
        {
          id: "answer",
          role: "assistant",
          content: "Historical answer remains readable",
        },
        ...(surface === "tool"
          ? [
              {
                id: "deferred-call",
                role: "assistant",
                type: "function_call",
                status: "completed",
                content: [
                  {
                    type: "data",
                    data: {
                      call_id: "deferred-tool",
                      name: "lookup",
                      arguments: { query: "Readable tool input" },
                    },
                  },
                ],
              },
            ]
          : []),
      ],
      "history",
    );
    const original = JSON.stringify(records);
    const view = render(
      <Suspense fallback={<p>Whole page loading</p>}>
        <ConversationPluginHeader title="History title" />
        <ConversationTimeline records={records} />
      </Suspense>,
    );
    try {
      if (surface === "tool") {
        openToolProcess(view.container, true);
        await act(async () => {});
        expect(screen.getByText(/Readable tool input/)).toBeVisible();
      }
      expect(screen.queryByText("Whole page loading")).toBeNull();
      expect(
        screen.getByText("Historical answer remains readable"),
      ).toBeVisible();
      await act(async () => {
        resolve({ default: () => <span>Plugin loaded</span> });
        await module;
      });
      expect(await screen.findByText("Plugin loaded")).toBeVisible();
      expect(JSON.stringify(records)).toBe(original);
      act(() => registration.dispose());
      expect(screen.queryByText("Plugin loaded")).toBeNull();
      expect(
        screen.getByText("Historical answer remains readable"),
      ).toBeVisible();
    } finally {
      view.unmount();
      registration.dispose();
    }
  },
);

it("preserves references and unclaimed media order through card replacement and fallback", async () => {
  const scope = { agentId: "A", chatId: "canonical" };
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "mixed",
        role: "user",
        content: [
          { type: "text", text: 'Read @ "/project/work notes/a.ts" please' },
          { type: "image", image_url: "https://example.com/a.png" },
          { type: "audio", audio_url: "https://example.com/a.mp3" },
          { type: "image", image_url: "https://example.com/b.png" },
          {
            type: "file",
            file_url: "https://example.com/notes.txt",
            filename: "notes.txt",
          },
        ],
      },
    ],
    "mixed",
  );
  const registration = chatExtensions.addCard("files", "Files", ({ data }) => (
    <span>{(data as { name: string }[])[0].name}</span>
  ));
  const open = vi.fn();
  const view = render(
    <ConversationTimeline records={records} onOpenFile={open} />,
  );
  const chip = () => screen.getByRole("button", { name: "a.ts" });
  expect(chip()).toBeVisible();
  expect(screen.getByText("notes.txt")).toBeVisible();
  expect(
    Array.from(
      view.container.querySelectorAll(
        "[data-user-attachments] img, [data-user-attachments] audio",
      ),
      (node) => node.tagName,
    ),
  ).toEqual(["IMG", "AUDIO", "IMG"]);
  let broken!: ReturnType<typeof chatExtensions.addCard>;
  act(() => {
    broken = chatExtensions.addCard("broken", "Text", () => {
      throw new Error("text failure");
    });
  });
  fireEvent.click(chip());
  await waitFor(() =>
    expect(open).toHaveBeenCalledWith(
      scope,
      expect.objectContaining({ name: "a.ts" }),
      expect.any(HTMLElement),
    ),
  );
  act(() => {
    broken.dispose();
    registration.dispose();
  });
  expect(chip()).toBeVisible();
  expect(screen.getByRole("link", { name: "notes.txt" })).toBeVisible();
});

it("keeps the original audio player when a text card is active and attachments move", () => {
  const card = chatExtensions.addCard("text-demo", "Text", () => (
    <span>Text card</span>
  ));
  const row = (names: string[]) =>
    readHistoryRecords(
      { agentId: "A", chatId: "canonical" },
      [
        {
          id: "q",
          role: "user",
          content: [
            { type: "text", text: "Listen" },
            ...names.map((name) => ({
              type: "audio",
              audio_url: "/media/" + name,
            })),
          ],
        },
      ],
      "mixed",
    );
  const view = render(
    <ConversationTimeline records={row(["one.wav", "two.wav"])} />,
  );
  try {
    expect(screen.getByText("Text card")).toBeVisible();
    const player = screen.getByLabelText("one.wav", { selector: "audio" });
    view.rerender(
      <ConversationTimeline records={row(["two.wav", "one.wav"])} />,
    );
    expect(view.container.querySelectorAll("audio")[1]).toBe(player);
  } finally {
    view.unmount();
    card.dispose();
  }
});

it("does not report a partial tool result as completed to a read-only plugin", async () => {
  const records = readHistoryRecords(
    { agentId: "A", chatId: "canonical" },
    [
      {
        role: "assistant",
        type: "function_call",
        status: "completed",
        content: [
          {
            type: "data",
            data: { name: "lookup", call_id: "c", arguments: {} },
          },
        ],
      },
      {
        role: "tool",
        type: "function_call_output",
        status: "completed",
        content: [
          {
            type: "data",
            data: {
              name: "lookup",
              call_id: "c",
              state: "running",
              output: "Partial evidence",
            },
          },
        ],
      },
    ],
    "page",
  );
  const registration = chatExtensions.addToolRender(
    "safe",
    "lookup",
    () => null,
    {
      renderSnapshot: ({ status }) => <span>Snapshot {status}</span>,
    },
  );
  const view = render(<ReadOnlyExecutionContent records={records} />);
  try {
    const process = view.container.querySelector("details")!;
    process.open = true;
    fireEvent(process, new Event("toggle"));
    await screen.findByText("Partial evidence");
    expect(screen.getByText("Snapshot unknown")).toBeVisible();
    expect(
      process.querySelector("details")?.querySelector("summary"),
    ).toHaveAttribute("data-status", "unknown");
  } finally {
    view.unmount();
    registration.dispose();
  }
});

it("keeps prices outside formulas in a single paragraph", async () => {
  const { ConversationReadonlyMarkdown } = await import(
    "./ConversationRichMarkdown"
  );
  const prices = "价格$5，优惠价$3。 $208-$532, $1.65/M, $5 if ";
  const view = render(
    <ConversationReadonlyMarkdown>
      {prices + "$x = 5$ and $2x + 1 = 7$ and $2 x$"}
    </ConversationReadonlyMarkdown>,
  );
  await waitFor(() =>
    expect(view.container.querySelectorAll(".katex")).toHaveLength(3),
  );
  expect(view.container.textContent).toContain(prices);
});
