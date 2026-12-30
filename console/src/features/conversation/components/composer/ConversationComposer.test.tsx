import { editorCopyScopeKey } from "../../../files-workspace/filesWorkspaceScope";
import { AgentModelDialog } from "./AgentModelDialog";
import { ConversationLoop } from "./ConversationLoop";
import { SettingsFeedback } from "./SettingsFeedback";
import { chatExtensions } from "../../../../plugins/registry/chatExtensions";
import { composer } from "../../../../plugins/hostSdk/composer";
import { ConfigProvider } from "antd";
import { OsDrawer } from "../../../../os/OsOverlay";
import { createRef, useRef, type PropsWithChildren } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeAll, afterAll, describe, expect, it, vi } from "vitest";
import i18n from "../../../../i18n";
import {
  ConversationComposer,
  type ConversationComposerHandle,
} from "./ConversationComposer";
import { formatFileMention } from "../../../../pages/Chat/fileReferenceFormatting";
import { ConversationSpeechInput } from "./ConversationSpeechInput";
import { agentApi } from "../../../../api/modules/agent";
import { conversationActivity } from "../../../conversation-host/activityGate";
import type { BrowserRecognition } from "../../runtime/speech";
import {
  PendingProjectPathError,
  applyComposerSuggestion,
  matchComposerTrigger,
  type ComposerSuggestion,
  type ComposerTrigger,
} from "./triggers";
import { createSlashTrigger } from "./slashTrigger";
import {
  setLastEditorCopy,
  clearLastEditorCopy,
} from "../../../../pages/Coding/lastEditorCopy";

const rangeRect = Object.getOwnPropertyDescriptor(
  Range.prototype,
  "getBoundingClientRect",
);
beforeAll(() =>
  Object.defineProperty(Range.prototype, "getBoundingClientRect", {
    configurable: true,
    value: () => new DOMRect(),
  }),
);
afterAll(() => {
  if (rangeRect)
    Object.defineProperty(Range.prototype, "getBoundingClientRect", rangeRect);
  else Reflect.deleteProperty(Range.prototype, "getBoundingClientRect");
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

it("can directly stop or send a busy draft without a menu", () => {
  const props = {
    onSubmit: vi.fn(),
    onStop: vi.fn(),
    onOpenReference: vi.fn(),
  };
  const view = render(<ConversationComposer {...props} />);
  const stop = () =>
    screen.queryByRole("button", { name: i18n.t("chat.stop") });
  const send = () =>
    screen.queryByRole("button", { name: i18n.t("chat.send") });
  expect(stop()).toBeEnabled();
  expect(send()).toBeNull();
  const input = view.container.querySelector("textarea")!;
  fireEvent.change(input, { target: { value: "follow up" } });
  expect(stop()).toBeEnabled();
  expect(send()).toBeNull();
  fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
  expect(props.onSubmit).not.toHaveBeenCalled();
  view.rerender(<ConversationComposer {...props} allowBusySubmit />);
  expect(stop()).toBeEnabled();
  expect(send()).toBeEnabled();
  fireEvent.click(stop()!);
  expect(props.onStop).toHaveBeenCalledOnce();
  expect(props.onSubmit).not.toHaveBeenCalled();
  expect(input).toHaveValue("follow up");
  view.rerender(<ConversationComposer {...props} allowBusySubmit stopping />);
  expect(stop()).toBeDisabled();
  expect(send()).toBeNull();
  expect(input).toHaveValue("follow up");
});

it("releases editor focus only on history navigation to another path", () => {
  const props = {
    onSubmit: vi.fn(),
    onOpenReference: vi.fn(),
    toolbar: <button type="button">Other control</button>,
  };
  const view = render(<ConversationComposer {...props} />);
  const root = view.container.querySelector<HTMLElement>(
    '[contenteditable="true"]',
  )!;
  const original = window.location.href;
  try {
    root.focus();
    view.rerender(<ConversationComposer {...props} />);
    fireEvent.popState(window);
    expect(root).toHaveFocus();
    history.replaceState(history.state, "", "/skills");
    fireEvent.popState(window);
    expect(root).not.toHaveFocus();
    const button = screen.getByText("Other control");
    button.focus();
    fireEvent.popState(window);
    expect(button).toHaveFocus();
    expect(props.onSubmit).not.toHaveBeenCalled();
  } finally {
    history.replaceState(history.state, "", original);
    view.unmount();
  }
});

it("reveals only a focused caret on resize without scrolling the page or changing the selection", () => {
  const view = render(
    <ConversationComposer onSubmit={vi.fn()} onOpenReference={vi.fn()} />,
  );
  const root = view.container.querySelector<HTMLElement>(
    '[contenteditable="true"]',
  )!;
  const box = root.parentElement!;
  root.focus();
  const selection = document.getSelection()!;
  selection.collapse(root, 0);
  const range = selection.getRangeAt(0);
  Object.defineProperty(range, "getBoundingClientRect", {
    value: () => new DOMRect(0, 160, 0, 16),
  });
  vi.spyOn(box, "getBoundingClientRect").mockReturnValue(
    new DOMRect(0, 100, 100, 54),
  );
  fireEvent.resize(window);
  expect(box.scrollTop).toBe(22);
  expect(selection.anchorNode).toBe(root);
  expect(box.parentElement!.scrollTop).toBe(0);
  range.selectNodeContents(root);
  expect(selection.isCollapsed).toBe(false);
  fireEvent.resize(window);
  expect(box.scrollTop).toBe(22);
  range.collapse(true);
  root.blur();
  fireEvent.resize(window);
  expect(box.scrollTop).toBe(22);
  view.unmount();
});

it.each([
  ["default", "builtin", "circle-dot"],
  ["mission", "builtin", "rocket"],
  ["goal", "builtin", "target"],
  ["advisor", "plugin", "bot"],
  ["custom-mode", "custom", "sparkles"],
  ["plugin-mode", "plugin", "boxes"],
  ["missing", null, "circle-dot"],
] as const)(
  "shows the %s mode icon on the Loop trigger",
  (id, source, icon) => {
    render(
      <ConversationLoop
        disabled={false}
        snapshot={{
          selectedId: id,
          state: "idle",
          modes: source
            ? [{ id, name: id, source, description: "", slash_command: id }]
            : [],
          loading: false,
          switching: false,
        }}
        onSelect={vi.fn()}
        onRefresh={vi.fn()}
        onExitAdvisor={vi.fn()}
      />,
    );
    const trigger = screen.getByRole("button", {
      name: i18n.t("loop.selectorAria"),
    });
    expect(trigger.querySelector(`svg.lucide-${icon}`)).toBeInTheDocument();
  },
);

it("routes a menu choice out of a waiting Advisor without selecting twice", async () => {
  const exit = vi.fn();
  const select = vi.fn();
  render(
    <ConversationLoop
      disabled={false}
      snapshot={{
        selectedId: "default",
        state: "awaiting_user",
        active: {
          id: "advisor",
          name: "Advisor",
          source: "plugin",
          description: "",
          slash_command: "advisor",
        },
        modes: [
          {
            id: "goal",
            name: "Goal",
            source: "plugin",
            description: "",
            slash_command: "goal",
          },
        ],
        loading: false,
        switching: false,
      }}
      onSelect={select}
      onRefresh={vi.fn()}
      onExitAdvisor={exit}
    />,
  );
  const trigger = screen.getByRole("button", {
    name: i18n.t("loop.selectorAria"),
  });
  expect(trigger).toHaveTextContent("Advisor");
  fireEvent.click(trigger);
  fireEvent.click(await screen.findByRole("option", { name: "Goal" }));
  expect(exit).toHaveBeenCalledExactlyOnceWith("goal");
  expect(select).not.toHaveBeenCalled();
  expect(trigger).toHaveAttribute("aria-expanded", "false");
});

it("keeps tool controls mounted and their edits intact when the compact toolbar is toggled", () => {
  const view = render(
    <ConversationComposer
      onSubmit={vi.fn()}
      onOpenReference={vi.fn()}
      attachmentControl={<input type="file" aria-label="Add attachment" />}
      toolbar={<input aria-label="Tool configuration" defaultValue="initial" />}
      attachments={[{ id: "file", name: "sample.mp4", status: "ready" }]}
      attachmentNotice={<div role="status">Attachment capability notice</div>}
    />,
  );
  try {
    const control = screen.getByRole("textbox", { name: "Tool configuration" });
    const trigger = screen.getByLabelText(i18n.t("chat.composer.tools"), {
      selector: "button",
    });
    expect(trigger).not.toBeVisible();
    // jsdom cannot apply the compact container query.
    trigger.style.display = "inline-flex";
    const toggle = screen.getByRole("button", { name: /聊天工具|Chat tools/ });
    const picker = screen.getByLabelText("Add attachment");
    const panel = control.closest("[data-open]");
    expect(panel).toHaveAttribute("data-open", "false");
    expect(picker.closest("[data-open]")).toBeNull();
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(panel).toHaveAttribute("data-open", "true");
    fireEvent.change(control, { target: { value: "keep selection" } });
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("textbox", { name: "Tool configuration" })).toBe(
      control,
    );
    expect(control).toHaveValue("keep selection");
    control.focus();
    fireEvent.keyDown(control, { key: "Escape" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(toggle).toHaveFocus();
    expect(panel).toHaveAttribute("data-open", "false");
    expect(control).toHaveValue("keep selection");
    expect(screen.getByLabelText("Add attachment")).toBe(picker);
    const notice = screen.getByText("Attachment capability notice");
    expect(notice).toBeVisible();
    expect(notice.closest("[data-open]")).toBeNull();
  } finally {
    view.unmount();
  }
});

function WithoutMotion({ children }: PropsWithChildren) {
  return (
    <ConfigProvider theme={{ token: { motion: false } }}>
      {children}
    </ConfigProvider>
  );
}

it.each(["editor", "tools", "other"])(
  "restores focus to %s when the model launcher disappears during selection",
  async (destination) => {
    const submit = vi.fn();
    const view = render(
      <WithoutMotion>
        <button>Other control</button>
        <ConversationComposer
          initialText="keep draft"
          onSubmit={submit}
          onOpenReference={vi.fn()}
          toolbar={
            <>
              <button>Configuration</button>
              <AgentModelDialog
                title="Model settings"
                label="Model launcher"
                hint="Pick a model"
                disabled={false}
                saving={false}
                error=""
                retry={vi.fn()}
              >
                Model picker
              </AgentModelDialog>
            </>
          }
        />
      </WithoutMotion>,
    );
    try {
      const launcher = screen.getByRole("button", { name: "Model launcher" });
      launcher.focus();
      fireEvent.click(launcher);
      const close = await screen.findByRole("button", { name: /close|关闭/i });
      const trigger = screen.getByLabelText(i18n.t("chat.composer.tools"), {
        selector: "button",
      });
      // jsdom does not apply compact container queries.
      if (destination === "tools") trigger.style.display = "inline-flex";
      act(() => {
        chatExtensions.renderComposerControl("hide-model", "model", null);
      });
      expect(launcher).not.toBeInTheDocument();
      close.focus();
      fireEvent.click(close);
      const other = screen.getByRole("button", { name: "Other control" });
      if (destination === "other") other.focus();
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      await act(
        async () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => resolve()),
          ),
      );
      expect(
        destination === "editor"
          ? screen.getByRole("textbox")
          : destination === "tools"
          ? trigger
          : other,
      ).toHaveFocus();
      expect(view.container.querySelector("textarea")).toHaveValue(
        "keep draft",
      );
      expect(submit).not.toHaveBeenCalled();
    } finally {
      view.unmount();
      chatExtensions.disposeAll("hide-model");
    }
  },
);

describe("conversation composer", () => {
  it.each(["outside", "same", "replace"])(
    "respects plugin replacement focus and caret ownership (%s)",
    async (mode) => {
      const submit = vi.fn();
      const { container } = render(
        <>
          <button>Plugin</button>
          <button>Other</button>
          <ConversationComposer
            initialText="original"
            plugin={{
              scope: {
                agentId: "A",
                sessionId: "runtime",
                chatId: "canonical",
              },
              enabled: true,
              model: async () => null,
            }}
            onSubmit={submit}
            onOpenReference={vi.fn()}
          />
        </>,
      );
      const editor = screen.getByRole("textbox");
      const input = container.querySelector("textarea")!;
      const other = screen.getByRole("button", { name: "Other" });
      await act(async () => editor.focus());
      fireEvent.keyDown(editor, { key: "Home", keyCode: 36 });
      input.setSelectionRange(0, 0);
      const next = mode === "same" ? "original" : "updated @ /src/test.ts end";
      act(() => {
        screen.getByRole("button", { name: "Plugin" }).focus();
        expect(composer.replace(composer.read()!, next)).toBe(true);
        if (mode === "outside") other.focus();
      });
      await act(
        async () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => resolve()),
          ),
      );
      expect(input).toHaveValue(next);
      expect(mode === "outside" ? other : editor).toHaveFocus();
      if (mode !== "outside") {
        expect(input.selectionStart).toBe(next.length);
        expect(input.selectionEnd).toBe(next.length);
      }
      expect(submit).not.toHaveBeenCalled();
    },
  );

  it("binds existing plugin snapshots to controlled drafts and rejects stale, frozen and retired replacements", async () => {
    const modelResult = deferred<{ provider_id: string; model_id: string }>();
    const model = vi.fn(() => modelResult.promise);
    const props = {
      initialText: "original",
      plugin: {
        scope: { agentId: "A", sessionId: "runtime", chatId: "canonical" },
        enabled: true,
        model,
      },
      onSubmit: vi.fn(),
      onOpenReference: vi.fn(),
    };
    const view = render(<ConversationComposer {...props} />);
    const read = () => {
      const snapshot = composer.read();
      expect(snapshot).not.toBeNull();
      return snapshot!;
    };
    try {
      const snapshot = read();
      expect(snapshot).toMatchObject({
        ...props.plugin.scope,
        text: "original",
      });
      const pendingModel = composer.model();
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "changed" } });
      fireEvent.change(input, { target: { value: "original" } });
      expect(composer.replace(snapshot, "obsolete async result")).toBe(false);
      modelResult.resolve({ provider_id: "p", model_id: "m" });
      expect(await pendingModel).toBeNull();
      expect(await composer.model()).toEqual({
        provider_id: "p",
        model_id: "m",
      });
      const current = read();
      act(() => {
        expect(composer.replace(current, 'updated @ "/project/a b.ts" ')).toBe(
          true,
        );
      });
      expect(composer.replace(current, "reused")).toBe(false);
      await screen.findByRole("button", { name: "a b.ts" });
      expect(read().text).toBe('updated @ "/project/a b.ts" ');
      const frozen = read();
      const permit = conversationActivity.tryFreeze({
        agentId: "A",
        chatId: "canonical",
      });
      try {
        expect(permit).not.toBeNull();
        expect(composer.read()).toBeNull();
        expect(composer.replace(frozen, "blocked")).toBe(false);
      } finally {
        permit?.release();
      }
      const stale = read();
      view.rerender(<ConversationComposer {...props} disabled />);
      expect(composer.read()).toBeNull();
      view.rerender(<ConversationComposer {...props} />);
      expect(composer.replace(stale, "before disable")).toBe(false);
      const retired = read();
      view.rerender(
        <ConversationComposer
          {...props}
          plugin={{
            ...props.plugin,
            scope: { ...props.plugin.scope, agentId: "B" },
          }}
        />,
      );
      expect(composer.replace(retired, "wrong agent")).toBe(false);
      expect(read().agentId).toBe("B");
      expect(props.onSubmit).not.toHaveBeenCalled();
    } finally {
      view.unmount();
    }
    expect(composer.read()).toBeNull();
  });

  it("keeps the editor ready for retry without stealing later focus", async () => {
    const retry = deferred<{ outcome: "rejected" }>();
    const submit = vi
      .fn()
      .mockResolvedValueOnce({ outcome: "rejected" })
      .mockReturnValueOnce(retry.promise);
    render(
      <>
        <ConversationComposer
          initialText="retry draft"
          onSubmit={submit}
          onOpenReference={vi.fn()}
        />
        <button>Elsewhere</button>
      </>,
    );
    const send = screen.getByRole("button", { name: /Send|发送/ });
    const input = screen.getByRole("textbox");
    const elsewhere = screen.getByText("Elsewhere");
    await waitFor(() => expect(send).toBeEnabled());
    act(() => send.focus());
    fireEvent.click(send);
    await waitFor(() => expect(send).toBeEnabled());
    expect(input).toHaveFocus();
    act(() => send.focus());
    fireEvent.click(send);
    expect(input).toHaveFocus();
    act(() => elsewhere.focus());
    await act(async () => retry.resolve({ outcome: "rejected" }));
    expect(elsewhere).toHaveFocus();
    expect(input).toHaveTextContent("retry draft");
    expect(submit).toHaveBeenCalledTimes(2);
  });

  it("accepts linked initial text once without sending and preserves it when the URL input prop is cleared", async () => {
    const text = `Review this\n${formatFileMention("/project/a b.ts")} `;
    const onSubmit = vi.fn().mockResolvedValue({ outcome: "rejected" });
    const onInitialTextAccepted = vi.fn();
    const onActivity = vi.fn();
    const props = {
      onSubmit,
      onInitialTextAccepted,
      onActivity,
      onOpenReference: vi.fn(),
    };
    const view = render(<ConversationComposer {...props} initialText={text} />);
    try {
      await screen.findByRole("button", { name: "a b.ts" });
      expect(onInitialTextAccepted).toHaveBeenCalledTimes(1);
      expect(onActivity).toHaveBeenLastCalledWith(
        expect.objectContaining({ hasUnsentContent: true }),
      );
      expect(onSubmit).not.toHaveBeenCalled();
      const editor = screen.getByRole("textbox");
      view.rerender(<ConversationComposer {...props} />);
      expect(screen.getByRole("textbox")).toBe(editor);
      expect(
        screen.getByRole("button", { name: "a b.ts" }),
      ).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: /Send|发送/ }));
      await waitFor(() =>
        expect(onSubmit).toHaveBeenCalledWith({ text, attachmentIds: [] }),
      );
      expect(onInitialTextAccepted).toHaveBeenCalledTimes(1);
    } finally {
      view.unmount();
    }
  });
  it("inserts host references as editable capsules and rejects frozen, disabled, composing and retired handles", async () => {
    const ref = createRef<ConversationComposerHandle>();
    const submission = deferred<{ outcome: "accepted" }>();
    const onSubmit = vi.fn(() => submission.promise);
    const props = { onSubmit, onOpenReference: vi.fn() };
    const view = render(<ConversationComposer ref={ref} {...props} />);
    const owner = ref.current!;
    try {
      const reference = `${formatFileMention("/project/a b.ts")} `;
      act(() => {
        expect(owner.insertText(reference)).toBe(true);
      });
      expect(
        await screen.findByRole("button", { name: "a b.ts" }),
      ).toBeInTheDocument();
      act(() => {
        expect(owner.appendQuote("> selected answer\n\n")).toBe(true);
      });
      expect(
        screen.getByRole("button", { name: "a b.ts" }),
      ).toBeInTheDocument();
      await waitFor(() =>
        expect(view.container.querySelector("textarea")).toHaveValue(
          `${reference}\n\n> selected answer\n\n`,
        ),
      );
      fireEvent.click(screen.getByRole("button", { name: /Send|发送/ }));
      expect(owner.insertText("during submission")).toBe(false);
      expect(owner.appendQuote("> during submission\n\n")).toBe(false);
      await act(async () => submission.resolve({ outcome: "accepted" }));
      await waitFor(() =>
        expect(onSubmit).toHaveBeenCalledWith(
          expect.objectContaining({
            text: `${reference}\n\n> selected answer\n\n`,
          }),
        ),
      );
      await waitFor(() =>
        expect(screen.getByRole("textbox").textContent).toBe(""),
      );
      act(() => {
        expect(owner.insertText("@ /project/a.ts")).toBe(true);
      });
      await screen.findByRole("button", { name: "a.ts" });
      act(() => {
        expect(owner.insertText("后")).toBe(true);
      });
      await waitFor(() =>
        expect(view.container.querySelector("textarea")).toHaveValue(
          '@ "/project/a.ts"后',
        ),
      );
      expect(screen.getByRole("button", { name: "a.ts" })).toHaveAttribute(
        "title",
        '@ "/project/a.ts"',
      );
      fireEvent.keyDown(screen.getByRole("textbox"), {
        key: "z",
        code: "KeyZ",
        keyCode: 90,
        ctrlKey: true,
      });
      await waitFor(() =>
        expect(view.container.querySelector("textarea")).toHaveValue(
          "@ /project/a.ts",
        ),
      );
      fireEvent.keyDown(screen.getByRole("textbox"), {
        key: "z",
        code: "KeyZ",
        keyCode: 90,
        ctrlKey: true,
        shiftKey: true,
      });
      await waitFor(() =>
        expect(view.container.querySelector("textarea")).toHaveValue(
          '@ "/project/a.ts"后',
        ),
      );
      fireEvent.click(screen.getByRole("button", { name: /Send|发送/ }));
      await waitFor(() =>
        expect(onSubmit).toHaveBeenLastCalledWith(
          expect.objectContaining({ text: '@ "/project/a.ts"后' }),
        ),
      );
      await waitFor(() =>
        expect(screen.getByRole("textbox").textContent).toBe(""),
      );
      act(() => {
        expect(owner.insertText("/project/app.ts:7")).toBe(true);
      });
      await screen.findByRole("button", { name: "app.ts · 7" });
      act(() => {
        expect(owner.insertText("后")).toBe(true);
      });
      await waitFor(() =>
        expect(view.container.querySelector("textarea")).toHaveValue(
          "/project/app.ts:7\n后",
        ),
      );
      const boundaryInput = view.container.querySelector("textarea")!;
      boundaryInput.setSelectionRange(0, 0);
      fireEvent.select(boundaryInput);
      act(() => {
        expect(owner.insertText("前")).toBe(true);
      });
      await waitFor(() =>
        expect(boundaryInput).toHaveValue("前\n/project/app.ts:7\n后"),
      );
      expect(
        screen.getByRole("button", { name: "app.ts · 7" }),
      ).toHaveAttribute("title", "/project/app.ts:7");
      fireEvent.click(screen.getByRole("button", { name: /Send|发送/ }));
      await waitFor(() =>
        expect(onSubmit).toHaveBeenLastCalledWith(
          expect.objectContaining({ text: "前\n/project/app.ts:7\n后" }),
        ),
      );
      await waitFor(() =>
        expect(screen.getByRole("textbox").textContent).toBe(""),
      );
      const permit = conversationActivity.tryFreeze({
        agentId: "A",
        chatId: "chat",
      });
      expect(permit).not.toBeNull();
      try {
        expect(owner.insertText("blocked")).toBe(false);
        expect(owner.appendQuote("> blocked\n\n")).toBe(false);
      } finally {
        permit?.release();
      }
      view.rerender(<ConversationComposer ref={ref} {...props} disabled />);
      expect(owner.insertText("disabled")).toBe(false);
      expect(owner.appendQuote("> disabled\n\n")).toBe(false);
      view.rerender(<ConversationComposer ref={ref} {...props} />);
      fireEvent.compositionStart(screen.getByRole("textbox"));
      expect(owner.insertText("composing")).toBe(false);
      expect(owner.appendQuote("> composing\n\n")).toBe(false);
      fireEvent.compositionEnd(screen.getByRole("textbox"));
      view.unmount();
      expect(owner.insertText("retired")).toBe(false);
      expect(owner.appendQuote("> retired\n\n")).toBe(false);
    } finally {
      view.unmount();
    }
  });

  it("routes dropped files through attachments, rejects disabled/unsupported uploads, and leaves text drops alone", () => {
    const files = vi.fn();
    const props = {
      onSubmit: vi.fn(),
      onFiles: files,
      onOpenReference: vi.fn(),
    };
    const view = render(<ConversationComposer {...props} />);
    const target = screen.getByRole("textbox");
    const file = new File(["attachment"], "drop.txt");
    expect(
      fireEvent.dragOver(target, {
        dataTransfer: {
          types: ["Files", "text/plain"],
          files: [file],
          getData: () => "file description",
        },
      }),
    ).toBe(false);
    expect(screen.getByRole("status")).toHaveTextContent(/松开|drop/i);
    expect(
      fireEvent.drop(target, {
        dataTransfer: {
          types: ["Files", "text/plain"],
          files: [file],
          getData: () => "file description",
        },
      }),
    ).toBe(false);
    expect(files).toHaveBeenCalledExactlyOnceWith([file]);
    expect(view.container.querySelector("textarea")).toHaveValue("");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    view.rerender(<ConversationComposer {...props} disabled />);
    fireEvent.drop(target, {
      dataTransfer: {
        types: ["Files", "text/plain"],
        files: [file],
        getData: () => "file description",
      },
    });
    expect(files).toHaveBeenCalledTimes(1);
    view.rerender(<ConversationComposer {...props} onFiles={undefined} />);
    expect(
      fireEvent.drop(target, {
        dataTransfer: {
          types: ["Files", "text/plain"],
          files: [file],
          getData: () => "file description",
        },
      }),
    ).toBe(false);
    expect(files).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(
      fireEvent.drop(target, {
        dataTransfer: {
          types: ["text/plain"],
          files: [],
          getData: () => "text",
        },
      }),
    ).toBe(true);
  });

  it.each(["dragend", "drop", "blur"])(
    "clears a cancelled file drag on window %s without changing the draft",
    (type) => {
      const files = vi.fn();
      const view = render(
        <ConversationComposer
          initialText="draft"
          onSubmit={vi.fn()}
          onFiles={files}
          onOpenReference={vi.fn()}
        />,
      );
      const editor = screen.getByRole("textbox");
      act(() => editor.focus());
      fireEvent.dragOver(editor, { dataTransfer: { types: ["Files"] } });
      expect(screen.getByRole("status")).toHaveTextContent(/松开|drop/i);
      fireEvent(window, new Event(type));
      expect(screen.queryByRole("status")).toBeNull();
      expect(view.container.querySelector("textarea")).toHaveValue("draft");
      expect(editor).toHaveFocus();
      expect(files).not.toHaveBeenCalled();
    },
  );

  it("rejects unsupported pasted files without inserting their clipboard text", () => {
    const view = render(
      <ConversationComposer
        initialText="draft"
        onSubmit={vi.fn()}
        onOpenReference={vi.fn()}
      />,
    );
    const editor = screen.getByRole("textbox");
    act(() => editor.focus());
    fireEvent.paste(editor, {
      clipboardData: {
        files: [new File(["sample"], "notes.txt")],
        getData: () => "notes.txt",
      },
    });
    expect(screen.getByRole("alert")).toHaveTextContent(
      i18n.t("chat.attachments.cannotAdd"),
    );
    view.rerender(
      <ConversationComposer
        onSubmit={vi.fn()}
        onFiles={vi.fn()}
        onOpenReference={vi.fn()}
      />,
    );
    expect(screen.queryByRole("alert")).toBeNull();
    expect(view.container.querySelector("textarea")).toHaveValue("draft");
  });

  it("clears the transfer warning only when a new picker attachment arrives", () => {
    const item = {
      id: "first",
      name: "first.txt",
      status: "uploading" as const,
    };
    const props = {
      onFiles: vi.fn(),
      onSubmit: vi.fn(),
      onOpenReference: vi.fn(),
    };
    const view = render(
      <ConversationComposer {...props} attachments={[item]} />,
    );
    fireEvent.drop(screen.getByRole("textbox"), {
      dataTransfer: { types: ["Files"], files: [], items: [] },
    });
    const warning = i18n.t("chat.attachments.readFailed");
    expect(screen.getByRole("alert")).toHaveTextContent(warning);
    const done = { ...item, status: "ready" as const };
    view.rerender(<ConversationComposer {...props} attachments={[done]} />);
    expect(screen.getByRole("alert")).toHaveTextContent(warning);
    view.rerender(
      <ConversationComposer
        {...props}
        attachments={[done, { ...item, id: "second", name: "second.txt" }]}
      />,
    );
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("rejects a mixed folder drop without losing valid empty files on retry", () => {
    const onFiles = vi.fn();
    const view = render(
      <ConversationComposer
        initialText="draft"
        onFiles={onFiles}
        onSubmit={vi.fn()}
        onOpenReference={vi.fn()}
      />,
    );
    const editor = screen.getByRole("textbox");
    const empty = new File([], "empty.txt");
    const folder = new File([], "folder");
    const drop = (files: File[]) =>
      fireEvent.drop(editor, {
        dataTransfer: {
          types: ["Files"],
          files,
          items: files.map((file) => ({
            kind: "file",
            getAsFile: () => file,
            webkitGetAsEntry: () => ({ isDirectory: file === folder }),
          })),
        },
      });
    expect(drop([empty, folder])).toBe(false);
    expect(onFiles).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent(
      i18n.t("chat.attachments.folderUnsupported"),
    );
    expect(drop([empty])).toBe(false);
    expect(onFiles).toHaveBeenCalledExactlyOnceWith([empty]);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(view.container.querySelector("textarea")).toHaveValue("draft");
  });

  it.each(["paste", "drop"])(
    "recovers item-only %s transfers without partial or duplicate uploads",
    (kind) => {
      const onFiles = vi.fn();
      const view = render(
        <ConversationComposer
          initialText="draft"
          onFiles={onFiles}
          onSubmit={vi.fn()}
          onOpenReference={vi.fn()}
        />,
      );
      const editor = screen.getByRole("textbox");
      act(() => editor.focus());
      const a = new File(["a"], "a.txt");
      const b = new File(["b"], "b.txt");
      const transfer = (items: (File | null)[], files: File[] = []) => {
        const data = {
          files,
          types: ["Files", "text/plain"],
          items: items.map((file) => ({ kind: "file", getAsFile: () => file })),
          getData: () => "file description",
        };
        if (kind === "paste") fireEvent.paste(editor, { clipboardData: data });
        else fireEvent.drop(editor, { dataTransfer: data });
      };
      transfer([a, null]);
      expect(screen.getByRole("alert")).toHaveTextContent(
        i18n.t("chat.attachments.readFailed"),
      );
      expect(onFiles).not.toHaveBeenCalled();
      transfer([a, null], [a]);
      expect(onFiles).not.toHaveBeenCalled();
      transfer([a, b]);
      expect(onFiles).toHaveBeenCalledExactlyOnceWith([a, b]);
      expect(screen.queryByRole("alert")).toBeNull();
      transfer([a, b], [a, b]);
      expect(onFiles).toHaveBeenCalledTimes(2);
      expect(onFiles).toHaveBeenLastCalledWith([a, b]);
      expect(view.container.querySelector("textarea")).toHaveValue("draft");
    },
  );

  it("inserts a long paste at the captured range with undo, and appends if the draft changes while choosing", async () => {
    const files = vi.fn();
    const view = render(
      <ConversationComposer
        onSubmit={vi.fn()}
        onFiles={files}
        onOpenReference={vi.fn()}
      />,
      { wrapper: WithoutMotion },
    );
    const input = view.container.querySelector("textarea")!;
    const editor = screen.getByRole("textbox");
    const text = "x".repeat(10_001);
    fireEvent.change(input, { target: { value: "before suffix" } });
    act(() => editor.focus());
    input.setSelectionRange(7, 13);
    fireEvent.paste(editor, {
      clipboardData: { files: [], items: [], getData: () => text },
    });
    let dialog = await screen.findByRole("dialog");
    fireEvent.click(
      within(dialog).getByRole("button", { name: /as text|粘贴为文本/i }),
    );
    await waitFor(() => expect(input).toHaveValue("before " + text));
    fireEvent.keyDown(editor, {
      key: "z",
      code: "KeyZ",
      keyCode: 90,
      ctrlKey: true,
    });
    await waitFor(() => expect(input).toHaveValue("before suffix"));
    fireEvent.paste(editor, {
      clipboardData: { files: [], items: [], getData: () => text },
    });
    dialog = await screen.findByRole("dialog");
    fireEvent.change(input, { target: { value: "new draft" } });
    fireEvent.click(
      within(dialog).getByRole("button", { name: /as text|粘贴为文本/i }),
    );
    await waitFor(() => expect(input).toHaveValue("new draft" + text));
    expect(files).not.toHaveBeenCalled();
  });
  it("uploads a long paste as a text file without changing the draft and cancels pending choices when disabled", async () => {
    const files = vi.fn();
    const props = {
      onSubmit: vi.fn(),
      onFiles: files,
      onOpenReference: vi.fn(),
    };
    const view = render(<ConversationComposer {...props} />, {
      wrapper: WithoutMotion,
    });
    const input = view.container.querySelector("textarea")!;
    const editor = screen.getByRole("textbox");
    const text = "long text\n".repeat(1100);
    fireEvent.change(input, { target: { value: "keep draft" } });
    act(() => editor.focus());
    fireEvent.paste(editor, {
      clipboardData: { files: [], getData: () => text },
    });
    fireEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: /as file|作为附件/i,
      }),
    );
    expect(files).toHaveBeenCalledTimes(1);
    const file = files.mock.calls[0][0][0] as File;
    expect(file.name).toMatch(/^prompt-\d+\.txt$/);
    expect(file.size).toBe(new Blob([text]).size);
    expect(file.type).toBe("text/plain;charset=utf-8");
    const contents = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = () => reject(reader.error);
      reader.readAsText(file);
    });
    expect(contents).toBe(text);
    expect(input).toHaveValue("keep draft");
    fireEvent.paste(editor, {
      clipboardData: { files: [], getData: () => text },
    });
    await screen.findByRole("dialog");
    view.rerender(<ConversationComposer {...props} disabled />);
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(files).toHaveBeenCalledTimes(1);
    expect(input).toHaveValue("keep draft");
  });
  it("preserves a pending long paste as text when attachment support disappears", async () => {
    const files = vi.fn();
    const props = {
      initialText: "draft",
      onSubmit: vi.fn(),
      onOpenReference: vi.fn(),
    };
    const view = render(<ConversationComposer {...props} onFiles={files} />, {
      wrapper: WithoutMotion,
    });
    const editor = screen.getByRole("textbox");
    const text = "x".repeat(10001);
    const input = view.container.querySelector("textarea")!;
    act(() => editor.focus());
    input.setSelectionRange(0, 5);
    fireEvent.paste(editor, {
      clipboardData: { files: [], getData: () => text },
    });
    await screen.findByRole("dialog");
    view.rerender(<ConversationComposer {...props} />);
    const dialog = screen.getByRole("dialog");
    expect(
      within(dialog).getByRole("button", { name: /as file|作为附件/i }),
    ).toBeDisabled();
    expect(dialog).toHaveTextContent(i18n.t("chat.attachments.cannotAdd"));
    fireEvent.click(
      within(dialog).getByRole("button", { name: /as text|粘贴为文本/i }),
    );
    await waitFor(() => expect(input).toHaveValue(text));
    expect(files).not.toHaveBeenCalled();
    expect(props.onSubmit).not.toHaveBeenCalled();
  });

  it("isolates a pending long paste from background submission and portal file drops", async () => {
    const files = vi.fn();
    const submit = vi.fn().mockResolvedValue({ outcome: "accepted" });
    render(
      <ConversationComposer
        initialText="draft"
        onFiles={files}
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />,
      { wrapper: WithoutMotion },
    );
    const editor = screen.getByRole("textbox");
    const send = screen.getByRole("button", { name: /Send|发送/ });
    const dataTransfer = {
      types: ["Files"],
      files: [new File(["x"], "extra.txt")],
    };
    fireEvent.paste(editor, {
      clipboardData: { files: [], getData: () => "x".repeat(10001) },
    });
    const dialog = await screen.findByRole("dialog");
    expect(fireEvent.drop(dialog, { dataTransfer })).toBe(false);
    fireEvent.drop(editor, { dataTransfer });
    fireEvent.paste(editor, { clipboardData: dataTransfer });
    expect(files).not.toHaveBeenCalled();
    expect(send).toBeDisabled();
    fireEvent.keyDown(editor, { key: "Enter" });
    expect(submit).not.toHaveBeenCalled();
    fireEvent.click(
      within(dialog).getByRole("button", { name: /cancel|取消/i }),
    );
    await waitFor(() => expect(send).toBeEnabled());
    fireEvent.drop(editor, { dataTransfer });
    expect(files).toHaveBeenCalledTimes(1);
  });

  it("keeps the existing paste threshold and lets the user cancel without changing text", async () => {
    const view = render(
      <ConversationComposer
        onSubmit={vi.fn()}
        onFiles={vi.fn()}
        onOpenReference={vi.fn()}
      />,
      { wrapper: WithoutMotion },
    );
    const editor = screen.getByRole("textbox");
    const input = view.container.querySelector("textarea")!;
    act(() => editor.focus());
    const text = "x".repeat(10_000);
    fireEvent.paste(editor, {
      clipboardData: { files: [], getData: () => text },
    });
    await waitFor(() => expect(input).toHaveValue(text));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    fireEvent.paste(editor, {
      clipboardData: { files: [], getData: () => text + "x" },
    });
    fireEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: /cancel|取消/i,
      }),
    );
    expect(input).toHaveValue(text);
  });

  it("navigates soft-wrapped rows before recalling history or restoring the draft", async () => {
    const move = vi
      .fn()
      .mockResolvedValueOnce("wrapped history")
      .mockResolvedValueOnce(null);
    const view = render(
      <ConversationComposer
        initialText="wrapped draft"
        onOpenReference={vi.fn()}
        onSubmit={vi.fn()}
        createRecall={() => ({ move })}
      />,
    );
    const editor = screen.getByRole("textbox");
    const input = view.container.querySelector("textarea")!;
    act(() => editor.focus());
    function press(key: string, line: number) {
      const selection = document.getSelection()!;
      selection.collapse(editor.querySelector("p")!.firstChild!, 0);
      const caret = selection.getRangeAt(0);
      Object.defineProperty(caret, "getBoundingClientRect", {
        configurable: true,
        value: () => new DOMRect(20, -30 + line * 24, 0, 16),
      });
      const paragraph = editor.querySelector("p")!;
      vi.spyOn(paragraph, "getBoundingClientRect").mockReturnValue(
        new DOMRect(0, -34, 240, 72),
      );
      paragraph.style.lineHeight = "24px";
      return fireEvent.keyDown(editor, { key });
    }
    expect(press("ArrowUp", 2)).toBe(true);
    expect(press("ArrowUp", 1)).toBe(true);
    expect(move).not.toHaveBeenCalled();
    press("ArrowUp", 0);
    await waitFor(() => expect(input).toHaveValue("wrapped history"));
    expect(press("ArrowDown", 0)).toBe(true);
    expect(press("ArrowDown", 1)).toBe(true);
    expect(move).toHaveBeenCalledTimes(1);
    press("ArrowDown", 2);
    await waitFor(() => expect(input).toHaveValue("wrapped draft"));
    expect(move.mock.calls).toEqual([[true], [false]]);
  });

  it("recalls full inputs at line boundaries and restores the unsent draft", async () => {
    const move = vi
      .fn()
      .mockResolvedValueOnce("older input")
      .mockResolvedValueOnce(null);
    const createRecall = vi.fn(() => ({ move }));
    const view = render(
      <ConversationComposer
        onSubmit={vi.fn()}
        onOpenReference={vi.fn()}
        createRecall={createRecall}
      />,
    );
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "unsent draft" } });
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "ArrowUp" });
    await waitFor(() => expect(input).toHaveValue("older input"));
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "ArrowDown" });
    await waitFor(() => expect(input).toHaveValue("unsent draft"));
    expect(move.mock.calls).toEqual([[true], [false]]);
    expect(createRecall).toHaveBeenCalledTimes(1);
  });
  it.each(["/goal check", "/skills", "see @file"])(
    "keeps history navigation through recalled %s until the user edits",
    async (text) => {
      const move = vi
        .fn()
        .mockResolvedValueOnce(text)
        .mockResolvedValueOnce(null)
        .mockResolvedValueOnce(text);
      const submit = vi.fn();
      const search = vi
        .fn()
        .mockResolvedValue([
          { id: "skills", label: "Skills", insertText: "/skills " },
        ]);
      const view = render(
        <ConversationComposer
          onSubmit={submit}
          onOpenReference={vi.fn()}
          createRecall={() => ({ move })}
          triggers={[
            { id: "commands", trigger: "/", position: "start", search },
            { id: "files", trigger: "@", position: "word", search },
          ]}
        />,
      );
      const input = view.container.querySelector("textarea")!;
      const editor = screen.getByRole("textbox");
      fireEvent.change(input, { target: { value: "unsent draft" } });
      fireEvent.keyDown(editor, { key: "ArrowUp" });
      await waitFor(() => expect(input).toHaveValue(text));
      expect(search).not.toHaveBeenCalled();
      fireEvent.keyDown(editor, { key: "ArrowDown" });
      await waitFor(() => expect(input).toHaveValue("unsent draft"));
      fireEvent.keyDown(editor, { key: "ArrowUp" });
      await waitFor(() => expect(input).toHaveValue(text));
      fireEvent.change(input, { target: { value: "/sk", selectionStart: 3 } });
      await screen.findByRole("button", { name: "Skills" });
      fireEvent.keyDown(editor, { key: "ArrowDown" });
      fireEvent.keyDown(editor, { key: "Tab" });
      expect(input).toHaveValue("/skills ");
      expect(move.mock.calls).toEqual([[true], [false], [true]]);
      expect(submit).not.toHaveBeenCalled();
    },
  );
  it("suppresses the trailing IME Enter without swallowing later sends", async () => {
    const submit = vi.fn().mockResolvedValue({ outcome: "rejected" });
    render(
      <ConversationComposer
        initialText="中文"
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />,
    );
    const editor = screen.getByRole("textbox");
    const clock = vi.spyOn(performance, "now").mockReturnValue(100);
    try {
      fireEvent.compositionStart(editor);
      fireEvent.compositionEnd(editor, { data: "文" });
      clock.mockReturnValue(110);
      expect(fireEvent.keyDown(editor, { key: "Enter", keyCode: 13 })).toBe(
        false,
      );
      expect(submit).not.toHaveBeenCalled();
      clock.mockReturnValue(160);
      fireEvent.keyDown(editor, { key: "Enter", keyCode: 13 });
      await waitFor(() =>
        expect(submit).toHaveBeenCalledExactlyOnceWith({
          text: "中文",
          attachmentIds: [],
        }),
      );
    } finally {
      clock.mockRestore();
    }
  });

  it("does not submit a non-empty draft during a second composition after the first grace period", async () => {
    const submit = vi.fn().mockResolvedValue({ outcome: "rejected" });
    render(
      <ConversationComposer
        initialText="中文"
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />,
    );
    const editor = screen.getByRole("textbox");
    const clock = vi.spyOn(performance, "now").mockReturnValue(100);
    try {
      fireEvent.compositionStart(editor);
      fireEvent.compositionEnd(editor, { data: "文" });
      clock.mockReturnValue(120);
      fireEvent.compositionStart(editor);
      clock.mockReturnValue(200);
      await act(async () => {
        fireEvent.keyDown(editor, { key: "Enter", keyCode: 13 });
      });
      fireEvent.compositionEnd(editor, { data: "文" });
      expect(submit).not.toHaveBeenCalled();
      clock.mockReturnValue(260);
      fireEvent.keyDown(editor, { key: "Enter", keyCode: 13 });
      await waitFor(() =>
        expect(submit).toHaveBeenCalledExactlyOnceWith({
          text: "中文",
          attachmentIds: [],
        }),
      );
    } finally {
      clock.mockRestore();
    }
  });

  it.each(["text", "file", "cancel", "disabled"] as const)(
    "protects the draft against pending recall when input is reserved for %s",
    async (mode) => {
      const old = deferred<string>();
      const createRecall = vi.fn((signal: AbortSignal) => ({
        move: () => (signal.aborted ? Promise.resolve(undefined) : old.promise),
      }));
      const props = {
        initialText: "keep selected end",
        createRecall,
        onFiles: vi.fn(),
        onSubmit: vi.fn(),
        onOpenReference: vi.fn(),
      };
      const view = render(<ConversationComposer {...props} />, {
        wrapper: WithoutMotion,
      });
      const editor = screen.getByRole("textbox");
      const input = view.container.querySelector("textarea")!;
      act(() => editor.focus());
      fireEvent.keyDown(editor, { key: "ArrowUp" });
      const signal = createRecall.mock.calls[0][0];
      const text = "x".repeat(10001);
      if (mode === "disabled")
        view.rerender(<ConversationComposer {...props} disabled />);
      else {
        input.setSelectionRange(5, 13);
        fireEvent.paste(editor, {
          clipboardData: { files: [], getData: () => text },
        });
        await screen.findByRole("dialog");
      }
      await act(async () => old.resolve("obsolete history"));
      expect(input).toHaveValue(props.initialText);
      expect(signal.aborted).toBe(true);
      input.setSelectionRange(0, 0);
      fireEvent.keyDown(editor, { key: "ArrowUp" });
      expect(createRecall).toHaveBeenCalledTimes(1);
      if (mode === "disabled")
        view.rerender(<ConversationComposer {...props} />);
      else {
        const dialog = screen.getByRole("dialog");
        fireEvent.click(
          within(dialog).getByRole("button", {
            name:
              mode === "file"
                ? /as file|作为附件/i
                : mode === "cancel"
                ? /cancel|取\s*消/i
                : /as text|粘贴为文本/i,
          }),
        );
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      }
      await waitFor(() =>
        expect(input).toHaveValue(
          mode === "text" ? "keep " + text + " end" : props.initialText,
        ),
      );
      expect(props.onFiles).toHaveBeenCalledTimes(mode === "file" ? 1 : 0);
      expect(props.onSubmit).not.toHaveBeenCalled();
      createRecall.mockReturnValueOnce({ move: async () => "fresh history" });
      fireEvent.keyDown(editor, { key: "ArrowUp" });
      await waitFor(() => expect(input).toHaveValue("fresh history"));
      expect(createRecall).toHaveBeenCalledTimes(2);
    },
  );

  it.each([
    "pointer",
    "refocus",
    "ArrowLeft",
    "Home",
    "End",
    "ArrowRight",
  ] as const)(
    "keeps a collapsed caret moved by %s while history is pending",
    async (action) => {
      const pending = deferred<string>();
      const move = vi
        .fn()
        .mockReturnValueOnce(pending.promise)
        .mockResolvedValueOnce(null);
      const submit = vi.fn();
      const view = render(
        <ConversationComposer
          initialText="unsent draft"
          createRecall={() => ({ move })}
          onSubmit={submit}
          onOpenReference={vi.fn()}
        />,
      );
      const editor = screen.getByRole("textbox");
      const input = view.container.querySelector("textarea")!;
      await act(async () => editor.focus());
      fireEvent.keyDown(editor, { key: "ArrowUp" });
      await act(async () => {
        if (action === "pointer") fireEvent.pointerDown(editor);
        else if (action === "refocus") {
          screen.getByRole("button", { name: i18n.t("chat.send") }).focus();
          editor.focus();
        } else fireEvent.keyDown(editor, { key: action });
      });
      const position = action === "Home" ? 0 : action === "End" ? 12 : 5;
      const selection = document.getSelection()!;
      const text = editor.querySelector("[data-lexical-text]")!.firstChild!;
      await act(async () => {
        selection.collapse(text, position);
        fireEvent(document, new Event("selectionchange"));
      });
      expect(selection.anchorOffset).toBe(position);
      await act(async () => pending.resolve("newest"));
      expect(selection.anchorNode).toBe(text);
      expect(selection.anchorOffset).toBe(position);
      expect(input).toHaveValue("unsent draft");
      expect(selection.isCollapsed).toBe(true);
      fireEvent.keyDown(editor, { key: "ArrowUp" });
      await waitFor(() => expect(input).toHaveValue("newest"));
      expect(move).toHaveBeenCalledOnce();
      fireEvent.keyDown(editor, { key: "ArrowDown" });
      await waitFor(() => expect(input).toHaveValue("unsent draft"));
      expect(submit).not.toHaveBeenCalled();
    },
  );

  it("submits the visible draft when focus leaves the editor during recall", async () => {
    const pending = deferred<string>();
    const submit = vi.fn().mockResolvedValue({ outcome: "accepted" });
    render(
      <ConversationComposer
        initialText="unsent draft"
        createRecall={() => ({ move: () => pending.promise })}
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />,
    );
    const editor = screen.getByRole("textbox");
    const send = screen.getByRole("button", { name: i18n.t("chat.send") });
    await act(async () => editor.focus());
    fireEvent.keyDown(editor, { key: "ArrowUp" });
    await act(async () => send.focus());
    await act(async () => pending.resolve("old message"));
    expect(send).toHaveFocus();
    await act(async () => {
      fireEvent.click(send);
    });
    expect(submit).toHaveBeenCalledWith({
      text: "unsent draft",
      attachmentIds: [],
    });
  });

  async function selectDuringRecall(reverse?: Promise<string>) {
    const pending = deferred<string>();
    const move = vi
      .fn()
      .mockResolvedValueOnce("newest")
      .mockReturnValueOnce(pending.promise);
    if (reverse) move.mockReturnValueOnce(reverse);
    move.mockResolvedValueOnce("newest").mockResolvedValueOnce(null);
    const submit = vi.fn();
    const view = render(
      <ConversationComposer
        initialText="draft"
        createRecall={() => ({ move })}
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />,
    );
    const input = view.container.querySelector("textarea")!;
    const editor = screen.getByRole("textbox");
    const arrow = (key: string) => fireEvent.keyDown(editor, { key });
    arrow("ArrowUp");
    await waitFor(() => expect(input).toHaveValue("newest"));
    arrow("ArrowUp");
    input.setSelectionRange(0, 3);
    await act(async () => pending.resolve("older"));
    expect(input).toHaveValue("newest");
    expect(input.selectionEnd).toBe(3);
    input.setSelectionRange(6, 6);
    return { move, submit, editor, input, arrow };
  }

  it.each(["continue", "reverse", "edit"] as const)(
    "protects a new selection while recalling history and allows %s",
    async (action) => {
      const { move, submit, input, arrow } = await selectDuringRecall();
      if (action === "edit") {
        fireEvent.change(input, { target: { value: "new edit" } });
        arrow("ArrowDown");
        expect(input).toHaveValue("new edit");
      } else {
        if (action === "continue") {
          arrow("ArrowUp");
          await waitFor(() => expect(input).toHaveValue("older"));
          expect(move).toHaveBeenCalledTimes(2);
          arrow("ArrowDown");
          await waitFor(() => expect(input).toHaveValue("newest"));
        }
        arrow("ArrowDown");
        await waitFor(() => expect(input).toHaveValue("draft"));
      }
      expect(submit).not.toHaveBeenCalled();
    },
  );

  it.each(["error", "edit", "composition"] as const)(
    "guards a reversed deferred history read during %s",
    async (action) => {
      const reverse = deferred<string>();
      const { move, submit, editor, input, arrow } = await selectDuringRecall(
        reverse.promise.then((text) => {
          if (action === "error") throw new Error("reverse unavailable");
          return text;
        }),
      );
      arrow("ArrowDown");
      if (action === "error") {
        await act(async () => reverse.resolve("newest"));
        expect(input).toHaveValue("newest");
        expect(screen.queryByText(/reverse unavailable/)).toBeNull();
        expect(
          await screen.findByText(i18n.t("chat.composer.recallFailed")),
        ).toBeVisible();
        arrow("ArrowDown");
        await waitFor(() => expect(input).toHaveValue("draft"));
      } else {
        if (action === "edit")
          fireEvent.change(input, { target: { value: "new edit" } });
        else fireEvent.compositionStart(editor);
        const value = input.value;
        await act(async () => reverse.resolve("newest"));
        expect(input).toHaveValue(value);
        expect(move).toHaveBeenCalledTimes(3);
        if (action === "composition") fireEvent.compositionEnd(editor);
      }
      expect(submit).not.toHaveBeenCalled();
    },
  );

  it("cancels pending recall as soon as composition starts, before the first edit", async () => {
    const old = deferred<string>();
    let signal!: AbortSignal;
    const createRecall = (requestSignal: AbortSignal) => {
      signal = requestSignal;
      return { move: () => old.promise };
    };
    const submit = vi.fn();
    const view = render(
      <ConversationComposer
        initialText="draft"
        createRecall={createRecall}
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />,
    );
    const editor = screen.getByRole("textbox");
    const send = screen.getByRole("button", { name: /send|发送/i });
    fireEvent.keyDown(editor, { key: "ArrowUp" });
    expect(signal.aborted).toBe(false);
    fireEvent.compositionStart(editor);
    expect(signal.aborted).toBe(true);
    expect(send).toBeDisabled();
    fireEvent.click(send);
    // Lexical may insert a transient composition placeholder.
    const input = view.container.querySelector("textarea")!;
    const composingValue = input.value;
    expect(composingValue).toContain("draft");
    await act(async () => old.resolve("obsolete"));
    expect(input).toHaveValue(composingValue);
    expect(submit).not.toHaveBeenCalled();
    fireEvent.compositionEnd(editor);
    expect(send).toBeEnabled();
  });

  it("ignores a late recall after editing or changing the source", async () => {
    const old = deferred<string>();
    let signal!: AbortSignal;
    const createRecall = vi.fn((value: AbortSignal) => {
      signal = value;
      return { move: () => old.promise };
    });
    const props = { onSubmit: vi.fn(), onOpenReference: vi.fn() };
    const view = render(
      <ConversationComposer {...props} createRecall={createRecall} />,
    );
    const input = view.container.querySelector("textarea")!;
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "ArrowUp" });
    fireEvent.change(input, { target: { value: "new draft" } });
    expect(signal.aborted).toBe(true);
    await act(async () => old.resolve("stale text"));
    expect(input).toHaveValue("new draft");
    const next = deferred<string>();
    const factory = () => ({ move: () => next.promise });
    view.rerender(<ConversationComposer {...props} createRecall={factory} />);
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "ArrowUp" });
    view.rerender(<ConversationComposer {...props} />);
    await act(async () => next.resolve("another stale text"));
    expect(input).toHaveValue("new draft");
  });
  it("leaves multiline cursor movement, command input and modified arrows alone", () => {
    const createRecall = vi.fn(() => ({ move: vi.fn() }));
    const view = render(
      <ConversationComposer
        onSubmit={vi.fn()}
        onOpenReference={vi.fn()}
        createRecall={createRecall}
      />,
    );
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "first\nsecond" } });
    input.setSelectionRange(8, 8);
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "ArrowUp" });
    input.setSelectionRange(0, 0);
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "ArrowDown" });
    fireEvent.keyDown(screen.getByRole("textbox"), {
      key: "ArrowUp",
      shiftKey: true,
    });
    fireEvent.change(input, { target: { value: "/command" } });
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "ArrowUp" });
    expect(createRecall).not.toHaveBeenCalled();
  });
  it("does not restore an unknown submission as an unsent draft", async () => {
    const submit = vi.fn().mockResolvedValue({ outcome: "unknown" });
    const { container } = render(
      <ConversationComposer onSubmit={submit} onOpenReference={vi.fn()} />,
    );
    const input = container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "uncertain request" } });
    fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    await waitFor(() => expect(input).toHaveValue(""));
    expect(submit).toHaveBeenCalledTimes(1);
  });
  it.each(["save", "cancel", "reject"])(
    "protects reference edits from a receipt during the dialog (%s)",
    async (choice) => {
      const receipt = deferred<{ outcome: "accepted" | "rejected" }>();
      const submit = vi.fn().mockReturnValue(receipt.promise);
      const ref = createRef<ConversationComposerHandle>();
      const files = vi.fn();
      const view = render(
        <ConversationComposer
          ref={ref}
          initialText="@ /src/a.ts"
          onFiles={files}
          onSubmit={submit}
          onOpenReference={vi.fn()}
        />,
      );
      try {
        const input = view.container.querySelector("textarea")!;
        const send = screen.getByRole("button", { name: /send|发送/i });
        fireEvent.click(send);
        fireEvent.click(await screen.findByRole("button", { name: "a.ts" }));
        const dialog = screen.getByRole("dialog");
        const field = within(dialog).getByRole("textbox");
        fireEvent.change(field, { target: { value: "@ /src/b.ts" } });
        await act(async () =>
          receipt.resolve({
            outcome: choice === "reject" ? "rejected" : "accepted",
          }),
        );
        expect(field).toBeInTheDocument();
        expect(field).toHaveValue("@ /src/b.ts");
        expect(ref.current?.insertText("late")).toBe(false);
        fireEvent.drop(field, {
          dataTransfer: { types: ["Files"], files: [new File(["a"], "a.txt")] },
        });
        expect(files).not.toHaveBeenCalled();
        fireEvent.click(send);
        expect(submit).toHaveBeenCalledExactlyOnceWith({
          text: "@ /src/a.ts",
          attachmentIds: [],
        });
        fireEvent.click(
          within(dialog).getByRole("button", {
            name: choice === "save" ? /保存|save/i : /取消|cancel/i,
          }),
        );
        await waitFor(() =>
          expect(input).toHaveValue(
            choice === "save"
              ? "@ /src/b.ts"
              : choice === "reject"
              ? "@ /src/a.ts"
              : "",
          ),
        );
      } finally {
        view.unmount();
      }
    },
  );

  it.each(["commit", "cancel"])(
    "protects a receipt during IME composition before the first input (%s)",
    async (mode) => {
      const receipt = deferred<{ outcome: "accepted" }>();
      const view = render(
        <ConversationComposer
          initialText="old"
          onSubmit={() => receipt.promise}
          onOpenReference={vi.fn()}
        />,
      );
      try {
        const input = view.container.querySelector("textarea")!;
        const editor = screen.getByRole("textbox");
        fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
        fireEvent.compositionStart(editor);
        await act(async () => receipt.resolve({ outcome: "accepted" }));
        expect(input).toHaveValue("old");
        if (mode === "commit")
          fireEvent.change(input, { target: { value: "新输入" } });
        fireEvent.compositionEnd(editor);
        await waitFor(() =>
          expect(input).toHaveValue(mode === "commit" ? "新输入" : ""),
        );
      } finally {
        view.unmount();
      }
    },
  );

  it("clears only the accepted revision and preserves text typed while acceptance is pending", async () => {
    const response = deferred<{
      outcome: "accepted" | "rejected" | "unknown";
    }>();
    const submit = vi.fn().mockReturnValue(response.promise);
    const { container } = render(
      <ConversationComposer onSubmit={submit} onOpenReference={vi.fn()} />,
    );
    const input = container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "first" } });
    fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    expect(submit).toHaveBeenCalledWith({ text: "first", attachmentIds: [] });
    fireEvent.change(input, { target: { value: "next draft" } });
    await act(async () => response.resolve({ outcome: "accepted" }));
    expect(input).toHaveValue("next draft");
    submit.mockResolvedValue({ outcome: "accepted" });
    fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    await waitFor(() => expect(input).toHaveValue(""));
  });

  it("keeps focus on the adjacent attachment or editor after keyboard removal", async () => {
    const props = {
      onSubmit: vi.fn(),
      onOpenReference: vi.fn(),
      onRemoveAttachment: vi.fn(),
      initialText: "keep",
    };
    const files = ["one.txt", "two.txt", "three.txt"].map((name) => ({
      name,
      id: name,
      status: "ready" as const,
    }));
    const page = () => (
      <ConversationComposer {...props} attachments={[...files]} />
    );
    const view = render(page());
    const remove = (index: number) => {
      const item = files[index];
      const button = screen.getByRole("button", {
        name: new RegExp(item.name),
      });
      button.focus();
      fireEvent.click(button);
      expect(props.onRemoveAttachment).toHaveBeenLastCalledWith(item.id);
      files.splice(index, 1);
      view.rerender(page());
    };
    remove(1);
    expect(screen.getByText("three.txt").closest("li")).toHaveFocus();
    remove(1);
    expect(screen.getByText("one.txt").closest("li")).toHaveFocus();
    remove(0);
    await waitFor(() => expect(screen.getByRole("textbox")).toHaveFocus());
    expect(screen.getByRole("textbox")).toHaveTextContent("keep");
    expect(props.onSubmit).not.toHaveBeenCalled();
  });

  it("distinguishes a file one byte above the upload limit from an exact fit", () => {
    render(
      <ConversationComposer
        onSubmit={vi.fn()}
        onOpenReference={vi.fn()}
        attachments={[
          {
            id: "near",
            name: "near.bin",
            size: 1048577,
            sizeLimitMb: 1,
            status: "error",
          },
        ]}
      />,
    );
    expect(screen.getByRole("listitem")).toHaveTextContent(
      i18n.t("chat.attachments.limitOverage", { limit: 1, bytes: 1 }),
    );
    expect(screen.getByRole("button", { name: /Send|发送/i })).toBeDisabled();
  });

  it.each([true, false])(
    "keeps keyboard context when a draft preview fails (focused: %s)",
    async (focused) => {
      const onSubmit = vi.fn();
      render(
        <ConversationComposer
          onSubmit={onSubmit}
          onOpenReference={vi.fn()}
          onRemoveAttachment={vi.fn()}
          attachments={[
            {
              id: "img",
              name: "draft.png",
              status: "ready",
              mimeType: "image/png",
              storedName: "/media/draft.png",
            },
          ]}
        />,
      );
      const preview = await screen.findByRole("button", {
        name: /preview draft.png|预览 draft.png/i,
      });
      const remove = screen.getByRole("button", {
        name: /remove draft.png|移除 draft.png/i,
      });
      (focused ? preview : remove).focus();
      fireEvent.error(within(preview).getByRole("img", { name: "draft.png" }));
      expect(preview).not.toBeInTheDocument();
      expect(focused ? screen.getByRole("listitem") : remove).toHaveFocus();
      expect(onSubmit).not.toHaveBeenCalled();
    },
  );

  it("previews draft images without sending and releases local URLs on removal", async () => {
    const originalCreate = Object.getOwnPropertyDescriptor(
      URL,
      "createObjectURL",
    );
    const originalRevoke = Object.getOwnPropertyDescriptor(
      URL,
      "revokeObjectURL",
    );
    const create = vi.fn(() => "blob:draft-image");
    const revoke = vi.fn();
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: create,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      value: revoke,
    });
    const submit = vi.fn();
    const remove = vi.fn();
    const image = {
      id: "image",
      name: "draft.png",
      mimeType: "image/png",
      localImage: new File(["image"], "draft.png", { type: "image/png" }),
      status: "uploading" as const,
    };
    const props = {
      onSubmit: submit,
      onRemoveAttachment: remove,
      onOpenReference: vi.fn(),
    };
    const view = render(
      <ConversationComposer {...props} attachments={[image]} />,
      {
        wrapper: WithoutMotion,
      },
    );
    try {
      const preview = await screen.findByRole("button", {
        name: /预览 draft.png|Preview draft.png/i,
      });
      expect(screen.getByRole("img", { name: "draft.png" })).toHaveAttribute(
        "src",
        "blob:draft-image",
      );
      expect(screen.getByRole("button", { name: /send|发送/i })).toBeDisabled();
      fireEvent.click(preview);
      await waitFor(() =>
        expect(screen.getAllByRole("img", { name: "draft.png" })).toHaveLength(
          2,
        ),
      );
      expect(submit).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: /close/i }));
      await waitFor(() =>
        expect(screen.getAllByRole("img", { name: "draft.png" })).toHaveLength(
          1,
        ),
      );
      fireEvent.click(preview);
      view.rerender(
        <ConversationComposer
          {...props}
          attachments={[
            { ...image, status: "ready", storedName: "/media/image.png" },
          ]}
        />,
      );
      expect(create).toHaveBeenCalledTimes(1);
      expect(revoke).not.toHaveBeenCalled();
      fireEvent.click(
        screen.getByRole("button", {
          name: /移除 draft.png|Remove draft.png/i,
        }),
      );
      expect(remove).toHaveBeenCalledWith("image");
      view.rerender(<ConversationComposer {...props} attachments={[]} />);
      expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:draft-image");
      await waitFor(() =>
        expect(
          screen.queryByRole("img", { name: "draft.png" }),
        ).not.toBeInTheDocument(),
      );
      expect(screen.getByRole("button", { name: /send|发送/i })).toBeDisabled();
    } finally {
      view.unmount();
      for (const [key, descriptor] of [
        ["createObjectURL", originalCreate],
        ["revokeObjectURL", originalRevoke],
      ] as const) {
        if (descriptor) Object.defineProperty(URL, key, descriptor);
        else Reflect.deleteProperty(URL, key);
      }
    }
  });

  it("keeps long submission diagnostics folded and preserves the draft until explicit retry", async () => {
    const diagnostic = "Failed to send " + "error_code_".repeat(100);
    const submit = vi
      .fn()
      .mockRejectedValueOnce(new Error(diagnostic))
      .mockResolvedValueOnce({ outcome: "accepted" });
    const view = render(
      <ConversationComposer onSubmit={submit} onOpenReference={vi.fn()} />,
    );
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "draft" } });
    const send = screen.getByRole("button", { name: /send|发送/i });
    fireEvent.click(send);
    const alert = await screen.findByRole("alert");
    const details = within(alert).getByText(diagnostic);
    expect(details).not.toBeVisible();
    expect(alert.querySelector("summary")).toHaveTextContent("Failed to send");
    fireEvent.click(
      within(alert).getByText(i18n.t("chat.composer.stopDetails")),
    );
    expect(details).toBeVisible();
    expect(input).toHaveValue("draft");
    expect(submit).toHaveBeenCalledOnce();
    fireEvent.click(send);
    await waitFor(() => expect(input).toHaveValue(""));
    expect(submit).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("alert")).toBeNull();
    view.unmount();
  });

  it("keeps rejected input and blocks sends with unfinished attachments", async () => {
    const submit = vi.fn().mockResolvedValue({ outcome: "rejected" });
    const props = { onSubmit: submit, onOpenReference: vi.fn() };
    const view = render(
      <ConversationComposer
        {...props}
        attachments={[{ id: "file", name: "a.txt", status: "uploading" }]}
      />,
    );
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "keep" } });
    expect(screen.getByRole("button", { name: /send|发送/i })).toBeDisabled();
    view.rerender(
      <ConversationComposer
        {...props}
        submitDisabled
        attachments={[{ id: "file", name: "a.txt", status: "ready" }]}
      />,
    );
    expect(screen.getByRole("button", { name: /send|发送/i })).toBeDisabled();
    expect(input).not.toBeDisabled();
    fireEvent.change(input, { target: { value: "keep" } });
    view.rerender(
      <ConversationComposer
        {...props}
        attachments={[{ id: "file", name: "a.txt", status: "ready" }]}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /send|发送/i }));
    await waitFor(() =>
      expect(submit).toHaveBeenCalledWith({
        text: "keep",
        attachmentIds: ["file"],
      }),
    );
    expect(input).toHaveValue("keep");
  });

  it("suspends suggestions outside the editor and respects explicit Escape on return", async () => {
    const old = deferred<readonly ComposerSuggestion[]>();
    const search = vi
      .fn()
      .mockReturnValueOnce(old.promise)
      .mockResolvedValue([
        { id: "new", label: "New conversation", insertText: "/new " },
      ]);
    const submit = vi.fn();
    const { container } = render(
      <>
        <button>Transcript</button>
        <ConversationComposer
          onOpenReference={vi.fn()}
          triggers={[
            { id: "commands", trigger: "/", position: "start", search },
          ]}
          onSubmit={submit}
        />
      </>,
    );
    const input = container.querySelector("textarea")!;
    const editor = screen.getByRole("textbox");
    const outside = screen.getByRole("button", { name: "Transcript" });
    fireEvent.change(input, { target: { value: "/", selectionStart: 1 } });
    await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
    fireEvent.pointerDown(document.body);
    expect(search.mock.calls[0][1].aborted).toBe(true);
    await act(async () =>
      old.resolve([{ id: "old", label: "Obsolete", insertText: "/old " }]),
    );
    expect(screen.queryByRole("listbox")).toBeNull();
    fireEvent.focus(editor);
    await screen.findByRole("listbox");
    const close = screen.getByRole("button", {
      name: i18n.t("chat.dismissSuggestions"),
    });
    fireEvent.focus(close);
    expect(screen.getByRole("listbox")).toBeVisible();
    fireEvent.focus(outside);
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(editor).not.toHaveAttribute("aria-activedescendant");
    fireEvent.focus(editor);
    await screen.findByRole("listbox");
    // Keyboard retry can move focus out and back in the same event.
    act(() => {
      fireEvent.focus(outside);
      fireEvent.focus(editor);
    });
    expect(screen.getByRole("listbox")).toBeVisible();
    fireEvent.keyDown(editor, { key: "Escape" });
    fireEvent.focus(outside);
    fireEvent.focus(editor);
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(input).toHaveValue("/");
    expect(submit).not.toHaveBeenCalled();
  });

  it.each(["before", "after", "never"])(
    "respects focus when command insertion settles (moved outside %s)",
    async (moved) => {
      const triggers: ComposerTrigger[] = [
        {
          id: "commands",
          trigger: "/",
          position: "start",
          search: async () => [
            { id: "clear", label: "Clear conversation", insertText: "/clear " },
          ],
        },
      ];
      const submit = vi.fn().mockResolvedValue({ outcome: "rejected" });
      const { container } = render(
        <>
          <ConversationComposer
            triggers={triggers}
            onSubmit={submit}
            onOpenReference={vi.fn()}
          />
          <button>Outside</button>
        </>,
      );
      const input = container.querySelector("textarea")!;
      const editor = screen.getByRole("textbox");
      act(() => editor.focus());
      fireEvent.change(input, { target: { value: "/cl", selectionStart: 3 } });
      await screen.findByRole("option", { name: "Clear conversation" });
      const outside = screen.getByRole("button", { name: "Outside" });
      if (moved === "before") act(() => outside.focus());
      fireEvent.keyDown(editor, { key: "Enter", keyCode: 13 });
      if (moved === "after") act(() => outside.focus());
      await act(
        async () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => resolve()),
          ),
      );
      expect(submit).not.toHaveBeenCalled();
      expect(input).toHaveValue(moved === "before" ? "/cl" : "/clear ");
      expect(moved === "never" ? editor : outside).toHaveFocus();
    },
  );

  it("requires a fresh Enter after choosing a command or a rejected send", async () => {
    const submit = vi.fn().mockResolvedValue({ outcome: "rejected" });
    const triggers: ComposerTrigger[] = [
      {
        id: "commands",
        trigger: "/",
        position: "start",
        search: async () => [
          { id: "clear", label: "Clear conversation", insertText: "/clear " },
        ],
      },
    ];
    const { container } = render(
      <ConversationComposer
        triggers={triggers}
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />,
    );
    const input = container.querySelector("textarea")!;
    const editor = screen.getByRole("textbox");
    const enter = (repeat = false) =>
      fireEvent.keyDown(editor, { key: "Enter", keyCode: 13, repeat });
    fireEvent.change(input, { target: { value: "/cl", selectionStart: 3 } });
    await screen.findByRole("option", { name: "Clear conversation" });
    enter();
    await waitFor(() => expect(input).toHaveValue("/clear "));
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(enter(true)).toBe(false);
    expect(submit).not.toHaveBeenCalled();
    await act(async () => {
      enter();
    });
    expect(submit).toHaveBeenCalledOnce();
    expect(enter(true)).toBe(false);
    expect(submit).toHaveBeenCalledOnce();
    expect(input).toHaveValue("/clear ");
    await act(async () => {
      enter();
    });
    expect(submit).toHaveBeenCalledTimes(2);
  });

  it("discards obsolete provider results and inserts suggestions without sending", async () => {
    const old = deferred<readonly ComposerSuggestion[]>();
    const search = vi
      .fn()
      .mockReturnValueOnce(old.promise)
      .mockResolvedValue([
        { id: "new", label: "New conversation", insertText: "/new " },
        { id: "clear", label: "Clear conversation", insertText: "/clear " },
      ]);
    const triggers: ComposerTrigger[] = [
      { id: "commands", trigger: "/", position: "start", search },
    ];
    const submit = vi.fn();
    const { container } = render(
      <ConversationComposer
        triggers={triggers}
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />,
    );
    const input = container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "/o", selectionStart: 2 } });
    await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
    fireEvent.change(input, { target: { value: "/n", selectionStart: 2 } });
    const candidate = await screen.findByRole("button", {
      name: "New conversation",
    });
    await act(async () =>
      old.resolve([{ id: "old", label: "Obsolete", insertText: "/old " }]),
    );
    expect(screen.queryByText("Obsolete")).not.toBeInTheDocument();
    input.setSelectionRange(1, 2);
    fireEvent.select(input);
    await waitFor(() => expect(candidate).not.toBeInTheDocument());
    expect(search.mock.calls[1][1].aborted).toBe(true);
    expect(input).toHaveValue("/n");
    input.setSelectionRange(2, 2);
    fireEvent.select(input);
    fireEvent.click(
      await screen.findByRole("button", { name: "New conversation" }),
    );
    expect(input).toHaveValue("/new ");
    expect(submit).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "/", selectionStart: 1 } });
    await screen.findByRole("button", { name: "New conversation" });
    const textbox = screen.getByRole("textbox");
    expect(textbox).toHaveAccessibleName(i18n.t("chat.inputPlaceholder"));
    expect(textbox).toHaveAttribute("aria-autocomplete", "list");
    expect(textbox.getAttribute("aria-controls")).toBe(
      screen.getByRole("listbox").id,
    );
    expect(
      document.getElementById(textbox.getAttribute("aria-activedescendant")!),
    ).toBe(screen.getByRole("option", { name: "New conversation" }));
    fireEvent.compositionStart(textbox);
    expect(textbox).not.toHaveAttribute("aria-activedescendant");
    expect(screen.queryByRole("listbox")).toBeNull();
    fireEvent.keyDown(textbox, { key: "Enter", isComposing: true });
    fireEvent.keyDown(textbox, { key: "Tab", keyCode: 229 });
    expect(input).toHaveValue("/");
    expect(submit).not.toHaveBeenCalled();
    fireEvent.compositionEnd(textbox);
    await screen.findByRole("button", { name: "New conversation" });
    const list = screen.getByRole("listbox");
    const first = screen.getByRole("option", { name: "New conversation" });
    const last = screen.getByRole("option", { name: "Clear conversation" });
    vi.spyOn(list, "getBoundingClientRect").mockReturnValue(
      new DOMRect(0, 100, 300, 60),
    );
    vi.spyOn(last, "getBoundingClientRect").mockReturnValue(
      new DOMRect(0, 150, 300, 50),
    );
    vi.spyOn(first, "getBoundingClientRect").mockReturnValue(
      new DOMRect(0, 60, 300, 50),
    );
    for (const key of ["ArrowUp", "ArrowDown"]) {
      for (const modifier of ["shiftKey", "ctrlKey", "metaKey", "altKey"]) {
        expect(fireEvent.keyDown(textbox, { key, [modifier]: true })).toBe(
          true,
        );
        expect(first).toHaveAttribute("aria-selected", "true");
        expect(list.scrollTop).toBe(0);
      }
    }
    fireEvent.keyDown(textbox, { key: "ArrowUp" });
    expect(list.scrollTop).toBe(40);
    expect(last).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(textbox, { key: "ArrowDown" });
    expect(list.scrollTop).toBe(0);
    expect(first).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(textbox, { key: "Tab", shiftKey: true });
    expect(input).toHaveValue("/");
    fireEvent.keyDown(textbox, { key: "ArrowDown" });
    expect(
      screen.getByRole("option", { name: "Clear conversation" }),
    ).toHaveAttribute("aria-selected", "true");
    expect(
      document.getElementById(textbox.getAttribute("aria-activedescendant")!),
    ).toBe(screen.getByRole("option", { name: "Clear conversation" }));
    fireEvent.keyDown(textbox, { key: "Tab" });
    expect(textbox).not.toHaveAttribute("aria-controls");
    expect(textbox).not.toHaveAttribute("aria-activedescendant");
    expect(input).toHaveValue("/clear ");
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(submit).not.toHaveBeenCalled();
  });

  it.each(["empty", "error", "sync-error", "pendingPath"])(
    "does not send with a pending or %s suggestion query until dismissed",
    async (outcome) => {
      const response = deferred<readonly ComposerSuggestion[]>();
      const submit = vi.fn().mockResolvedValue({ outcome: "accepted" });
      const triggers: ComposerTrigger[] = [
        {
          id: "commands",
          trigger: "/",
          position: "start",
          search: () => {
            if (outcome === "sync-error")
              throw new Error("provider unavailable");
            return response.promise.then(() => {
              if (outcome === "pendingPath")
                throw new PendingProjectPathError();
              if (outcome === "error") throw new Error("offline");
              return [];
            });
          },
        },
      ];
      const { container } = render(
        <ConversationComposer
          triggers={triggers}
          onSubmit={submit}
          onOpenReference={vi.fn()}
        />,
      );
      const input = container.querySelector("textarea")!;
      fireEvent.change(input, {
        target: { value: "/missing", selectionStart: 8 },
      });
      fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
      expect(submit).not.toHaveBeenCalled();
      if (outcome !== "sync-error")
        expect(
          screen.getByText(i18n.t("chat.suggestionState.loading")),
        ).toBeVisible();
      await act(async () => response.resolve([]));
      fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
      expect(submit).not.toHaveBeenCalled();
      const state = outcome === "sync-error" ? "error" : outcome;
      expect(
        screen.getByText(i18n.t("chat.suggestionState." + state)),
      ).toBeVisible();
      expect(screen.queryByRole("listbox")).toBeNull();
      if (outcome === "empty") {
        fireEvent.click(
          screen.getByRole("button", {
            name: i18n.t("chat.dismissSuggestions"),
          }),
        );
        expect(input).toHaveValue("/missing");
        expect(submit).not.toHaveBeenCalled();
      } else {
        fireEvent.keyDown(screen.getByRole("textbox"), { key: "Escape" });
      }
      expect(
        screen.queryByRole("button", {
          name: i18n.t("chat.dismissSuggestions"),
        }),
      ).toBeNull();
      fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
      await waitFor(() => expect(submit).toHaveBeenCalledTimes(1));
    },
  );

  it.each([
    ["@ /src/a.ts ", ""],
    ["@ /src/a.ts  note", "  note"],
    ["note @ /src/a.ts ", "note  "],
  ])(
    "handles the separator after removing a file from %j",
    async (value, expected) => {
      const { container } = render(
        <ConversationComposer
          onSubmit={vi.fn()}
          onOpenReference={vi.fn()}
          placeholder="Type here"
        />,
      );
      const input = container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value } });
      fireEvent.click(await screen.findByRole("button", { name: "a.ts" }));
      fireEvent.click(
        within(screen.getByRole("dialog")).getByRole("button", {
          name: /删除|delete/i,
        }),
      );
      await waitFor(() => expect(input).toHaveValue(expected));
      if (!expected) expect(await screen.findByText("Type here")).toBeVisible();
      fireEvent.keyDown(screen.getByRole("textbox"), {
        key: "z",
        code: "KeyZ",
        keyCode: 90,
        ctrlKey: true,
      });
      await waitFor(() => expect(input).toHaveValue(value));
    },
  );

  it("leaves native reference button keys to the browser without submitting", async () => {
    const submit = vi.fn();
    const { container } = render(
      <ConversationComposer onSubmit={submit} onOpenReference={vi.fn()} />,
    );
    const input = container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "@ src/a.txt" } });
    const chip = await screen.findByRole("button", { name: "a.txt" });
    chip.focus();
    for (const [key, keyCode] of [
      ["Enter", 13],
      [" ", 32],
      ["Tab", 9],
    ] as const) {
      expect(fireEvent.keyDown(chip, { key, keyCode })).toBe(true);
    }
    expect(submit).not.toHaveBeenCalled();
    expect(input).toHaveValue("@ src/a.txt");
  });

  it("edits and removes only the selected reference and supports undo", async () => {
    const submit = vi.fn();
    const open = vi.fn();
    const { container } = render(
      <ConversationComposer onSubmit={submit} onOpenReference={open} />,
    );
    const input = container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "@ /src/a.ts @ /src/a.ts" } });
    const chips = await screen.findAllByRole("button", { name: "a.ts" });
    fireEvent.click(chips[1]);
    let dialog = screen.getByRole("dialog");
    expect(container).not.toContainElement(dialog);
    fireEvent.click(
      within(dialog).getByRole("button", { name: /查看|预览|preview/i }),
    );
    const oldResult = open.mock.calls[0][2];
    act(() => oldResult("failed"));
    fireEvent.change(within(dialog).getByRole("textbox"), {
      target: { value: "@ /src/b.ts" },
    });
    fireEvent.click(
      within(dialog).getByRole("button", { name: /查看|预览|preview/i }),
    );
    expect(open).toHaveBeenLastCalledWith(
      expect.objectContaining({ path: "/src/b.ts" }),
      expect.any(HTMLElement),
      expect.any(Function),
      expect.any(AbortSignal),
    );
    expect(input).toHaveValue("@ /src/a.ts @ /src/a.ts");
    fireEvent.keyDown(within(dialog).getByRole("textbox"), { key: "Enter" });
    expect(submit).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: /保存|save/i }));
    await waitFor(() => expect(input).toHaveValue("@ /src/a.ts @ /src/b.ts"));
    act(() => oldResult("failed"));
    expect(screen.getByRole("button", { name: "b.ts" })).not.toHaveAttribute(
      "data-preview-result",
      "failed",
    );
    fireEvent.click(screen.getByRole("button", { name: "b.ts" }));
    dialog = screen.getByRole("dialog");
    fireEvent.click(
      within(dialog).getByRole("button", { name: /删除|delete/i }),
    );
    await waitFor(() => expect(input).toHaveValue("@ /src/a.ts "));
    fireEvent.keyDown(screen.getByRole("textbox"), {
      key: "z",
      code: "KeyZ",
      keyCode: 90,
      ctrlKey: true,
    });
    await waitFor(() => expect(input).toHaveValue("@ /src/a.ts @ /src/b.ts"));
    fireEvent.keyDown(screen.getByRole("textbox"), {
      key: "z",
      code: "KeyZ",
      keyCode: 90,
      ctrlKey: true,
      shiftKey: true,
    });
    await waitFor(() => expect(input).toHaveValue("@ /src/a.ts "));
  });

  it.each(["composition", "native", "229"])(
    "lets the IME dismiss candidates without discarding reference edits (%s)",
    async (mode) => {
      const submit = vi.fn();
      const { container } = render(
        <ConversationComposer onSubmit={submit} onOpenReference={vi.fn()} />,
      );
      const input = container.querySelector("textarea")!;
      fireEvent.change(input, { target: { value: "@ /src/a.ts" } });
      fireEvent.click(await screen.findByRole("button", { name: "a.ts" }));
      const dialog = screen.getByRole("dialog");
      const field = within(dialog).getByRole("textbox");
      fireEvent.change(field, { target: { value: "@ /src/草稿.ts" } });
      if (mode === "composition") fireEvent.compositionStart(field);
      expect(
        fireEvent.keyDown(field, {
          key: "Escape",
          keyCode: mode === "229" ? 229 : 27,
          isComposing: mode === "native",
        }),
      ).toBe(true);
      expect(dialog).toBeInTheDocument();
      expect(field).toHaveFocus();
      expect(field).toHaveValue("@ /src/草稿.ts");
      if (mode === "composition") fireEvent.compositionEnd(field);
      fireEvent.keyDown(field, { key: "Escape", keyCode: 27 });
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(input).toHaveValue("@ /src/a.ts");
      expect(submit).not.toHaveBeenCalled();
    },
  );

  it("cancels reference edits and rejects values outside the existing reference format", async () => {
    const { container } = render(
      <ConversationComposer onSubmit={vi.fn()} onOpenReference={vi.fn()} />,
    );
    const input = container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "@ /src/a.ts" } });
    fireEvent.click(await screen.findByRole("button", { name: "a.ts" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByRole("textbox")).toHaveFocus();
    fireEvent.change(within(dialog).getByRole("textbox"), {
      target: { value: "unserializable reference" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: /保存|save/i }));
    expect(within(dialog).getByRole("alert")).toBeInTheDocument();
    expect(input).toHaveValue("@ /src/a.ts");
    fireEvent.click(
      within(dialog).getByRole("button", { name: /取消|cancel/i }),
    );
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(input).toHaveValue("@ /src/a.ts");
    fireEvent.click(screen.getByRole("button", { name: "a.ts" }));
    const reopened = within(screen.getByRole("dialog")).getByRole("textbox");
    expect(reopened).toHaveFocus();
    fireEvent.change(reopened, { target: { value: "@ /src/unsaved.ts" } });
    fireEvent.keyDown(reopened, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(input).toHaveValue("@ /src/a.ts");
  });

  it.each([
    "other chat",
    "other agent",
    "unknown",
    "structured",
    "future",
  ] as const)(
    "pastes only plain text when a matching editor copy is from %s",
    async (reason) => {
      const text = "const ready = true;";
      const scope = {
        kind: "session" as const,
        agentId: "a",
        sessionId: "shared",
        chatId: "one",
      };
      setLastEditorCopy({
        scope: reason === "unknown" ? undefined : editorCopyScopeKey(scope),
        text,
        formatted: "/private/app.ts:7\n```typescript\n" + text + "\n```",
        ts: Date.now() + (reason === "future" ? 60_000 : 0),
      });
      try {
        const { container } = render(
          <ConversationComposer
            editorCopyScope={editorCopyScopeKey({
              ...scope,
              agentId: reason === "other agent" ? "b" : "a",
              chatId: reason === "other chat" ? "two" : "one",
            })}
            onSubmit={vi.fn()}
            onOpenReference={vi.fn()}
          />,
        );
        const editor = screen.getByRole("textbox");
        act(() => editor.focus());
        fireEvent.paste(editor, {
          clipboardData: {
            files: [],
            types:
              reason === "structured"
                ? ["text/plain", "application/x-lexical-editor"]
                : ["text/plain"],
            getData: (type: string) => (type === "text/plain" ? text : ""),
          },
        });
        await act(async () => {});
        expect(container.querySelector("textarea")).toHaveValue(text);
        expect(container.querySelector("[data-reference-kind]")).toBeNull();
      } finally {
        clearLastEditorCopy();
      }
    },
  );

  it("preserves Monaco reference and code chips when pasting plain text", async () => {
    const raw = "/work/app.ts:7\n```typescript\nconst ready = true;\n```";
    setLastEditorCopy({
      scope: "current",
      text: "const ready = true;",
      formatted: raw,
      ts: Date.now(),
    });
    try {
      const { container } = render(
        <ConversationComposer
          editorCopyScope="current"
          onSubmit={vi.fn()}
          onOpenReference={vi.fn()}
        />,
      );
      const editor = screen.getByRole("textbox");
      act(() => editor.focus());
      fireEvent.paste(editor, {
        clipboardData: {
          files: [],
          getData: (type: string) =>
            type === "text/plain" ? "const ready = true;" : "",
        },
      });
      await screen.findByRole("button", { name: "app.ts · 7" });
      await waitFor(() =>
        expect(container.querySelector("textarea")).toHaveValue(raw),
      );
      expect(
        container.querySelectorAll('[data-lexical-decorator="true"]'),
      ).toHaveLength(2);
      expect(
        container.querySelector('[data-reference-kind="editor"]'),
      ).not.toBeNull();
      expect(
        container.querySelector('[data-reference-kind="code"]'),
      ).not.toBeNull();
      clearLastEditorCopy();
      const original = container.querySelector("textarea")!.value;
      fireEvent.paste(editor, {
        clipboardData: {
          files: [],
          types: ["text/plain", "text/html", "application/x-lexical-editor"],
          getData: (type: string) =>
            type === "text/plain"
              ? " safe plain text"
              : type === "text/html"
              ? '<img src="bad" onerror="alert(1)">'
              : JSON.stringify({
                  namespace: "other-agent",
                  nodes: [
                    { type: "unknown", raw: "@ /other-agent/secret.txt" },
                  ],
                }),
        },
      });
      await waitFor(() =>
        expect(container.querySelector("textarea")).toHaveValue(
          original + "\n safe plain text",
        ),
      );
      expect(
        screen.getByText(
          /Structured content was pasted as text|结构化内容已按文本粘贴/,
        ),
      ).toBeInTheDocument();
      expect(container.querySelector("img")).toBeNull();
      expect(screen.queryByText(/secret.txt/)).toBeNull();
      fireEvent.paste(editor, {
        clipboardData: {
          files: [],
          types: ["application/x-lexical-editor"],
          getData: () => "",
        },
      });
      await screen.findByText(
        /structured content has no readable text|结构化内容没有可读文本/,
      );
      expect(container.querySelector("textarea")).toHaveValue(
        original + "\n safe plain text",
      );
      fireEvent.paste(editor, {
        clipboardData: {
          files: [],
          types: ["text/plain"],
          getData: () => " normal",
        },
      });
      await waitFor(() =>
        expect(container.querySelector("textarea")).toHaveValue(
          original + "\n safe plain text normal",
        ),
      );
      expect(
        screen.queryByText(
          /structured content has no readable text|结构化内容没有可读文本/,
        ),
      ).toBeNull();
    } finally {
      clearLastEditorCopy();
    }
  });

  it("renders file references with the existing capsule and open contract", async () => {
    const open = vi.fn();
    const submit = vi.fn();
    const raw = 'C:\\work folder\\app.ts:7-9\n@ "/missing/unfinished path';
    const { container } = render(
      <ConversationComposer onSubmit={submit} onOpenReference={open} />,
    );
    fireEvent.change(container.querySelector("textarea")!, {
      target: { value: raw },
    });
    const chip = await screen.findByRole("button", { name: "app.ts · 7–9" });
    fireEvent.click(chip);
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: /查看|预览|preview/i,
      }),
    );
    expect(open).toHaveBeenCalledWith(
      expect.objectContaining({
        path: "C:\\work folder\\app.ts",
        startLine: 7,
        endLine: 9,
      }),
      expect.any(HTMLElement),
      expect.any(Function),
      expect.any(AbortSignal),
    );
    const firstResult = open.mock.calls[0][2];
    act(() => firstResult("failed"));
    expect(
      screen.getByText(/上次预览失败|last preview failed/i),
    ).toBeInTheDocument();
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: /查看|预览|preview/i,
      }),
    );
    expect(open.mock.calls[0][3].aborted).toBe(true);
    expect(open.mock.calls[1][3].aborted).toBe(false);
    act(() => open.mock.calls[1][2]("loaded"));
    expect(
      screen.getByText(/上次预览成功|last preview succeeded/i),
    ).toBeInTheDocument();
    act(() => firstResult("failed"));
    expect(
      screen.queryByText(/上次预览失败|last preview failed/i),
    ).not.toBeInTheDocument();
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: /取消|cancel/i,
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: /发送|send/i }));
    await waitFor(() =>
      expect(submit).toHaveBeenCalledExactlyOnceWith({
        text: raw,
        attachmentIds: [],
      }),
    );
  });
});

it("matches configurable triggers at their boundary and preserves text after the caret", () => {
  const provider: ComposerTrigger = {
    id: "files",
    trigger: "@",
    position: "word",
    search: vi.fn(),
  };
  expect(matchComposerTrigger("email@example", 13, [provider])).toBeUndefined();
  for (const value of [
    "```text\n@app",
    "~~~text\n@app",
    "```text\n~~~\n@app",
    "~~~text\n```\n@app",
    "```text\n```not-close\n@app",
    "```text\n`example` @app",
    "`example @app",
    "``a ` b @app",
    "```text\n@app\n```",
    "`example @app`",
  ]) {
    const cursor = value.indexOf("@app") + 4;
    expect(
      matchComposerTrigger(value, cursor, [provider]),
      value,
    ).toBeUndefined();
  }
  for (const value of [
    "```text\ncode\n```\n@app",
    "~~~text\ncode\n~~~~\n@app",
    "`example` @app",
    "\\`example @app",
    "`unfinished\n\n@app",
  ]) {
    expect(
      matchComposerTrigger(value, value.length, [provider])?.query,
      value,
    ).toBe("app");
  }

  const match = matchComposerTrigger("read @app then", 9, [provider])!;
  expect(match.query).toBe("app");
  expect(
    applyComposerSuggestion("read @app then", match, {
      id: "file",
      label: "app",
      insertText: "@ /src/app.ts",
    }).value,
  ).toBe("read @ /src/app.ts then");
});

it("keeps command, loop, skill and plugin suggestion contracts together", async () => {
  const trigger = createSlashTrigger({
    commands: [{ value: "new" }, { value: "compact" }],
    modes: [
      {
        id: "goal",
        name: "goal",
        slash_command: "goal",
        description: "Continue work",
        source: "builtin",
      },
    ],
    skills: [{ name: "goal" }, { name: "compact" }, { name: "review" }],
    plugins: [
      { value: "custom", label: <strong>Plugin command</strong> },
      { value: "compact", label: "Plugin compact" },
    ],
    t: (key) => key,
    language: "en",
  });
  const items = await trigger.search("", new AbortController().signal);
  expect(items.map((item) => item.insertText)).toEqual([
    "/new ",
    "/compact ",
    "/goal ",
    "/review ",
    "/custom ",
    "/compact ",
  ]);
  expect(new Set(items.map((item) => item.id)).size).toBe(items.length);
  expect(items[5].label).toBe("Plugin compact");
  expect(items[4].label).toEqual(<strong>Plugin command</strong>);
});

it("keeps Enter in the file menu after selecting a scoped package directory", async () => {
  const submit = vi.fn();
  const trigger: ComposerTrigger = {
    id: "files",
    trigger: "@",
    position: "word",
    search: async (query) =>
      query === "packages/"
        ? [
            {
              id: "scope",
              label: "@scope/",
              insertText: "@packages/@scope/",
              continueQuery: true,
            },
          ]
        : [
            {
              id: "file",
              label: "index.ts",
              insertText: "@ /work/packages/@scope/index.ts ",
            },
          ],
  };
  const view = render(
    <ConversationComposer
      triggers={[trigger]}
      onSubmit={submit}
      onOpenReference={vi.fn()}
    />,
  );
  const editor = screen.getByRole("textbox");
  const input = view.container.querySelector("textarea")!;
  fireEvent.change(input, { target: { value: "read @packages/" } });
  await screen.findByRole("option", { name: "@scope/" });
  fireEvent.keyDown(editor, { key: "Enter", keyCode: 13 });
  expect(input).toHaveValue("read @packages/@scope/");
  await screen.findByRole("option", { name: "index.ts" });
  fireEvent.keyDown(editor, { key: "Enter", keyCode: 13 });
  expect(input).toHaveValue("read @ /work/packages/@scope/index.ts ");
  expect(screen.queryByRole("listbox")).toBeNull();
  expect(submit).not.toHaveBeenCalled();
});

it.each([" ", "  text", " @ /work/b.txt"])(
  "preserves manually entered content beside a removed file (%s)",
  async (suffix) => {
    const view = render(
      <ConversationComposer onSubmit={vi.fn()} onOpenReference={vi.fn()} />,
    );
    const input = view.container.querySelector("textarea")!;
    const editor = screen.getByRole("textbox");
    act(() => editor.focus());
    fireEvent.paste(editor, {
      clipboardData: {
        files: [],
        types: ["text/plain"],
        getData: (type: string) =>
          type === "text/plain" ? "@ /work/a.txt" + suffix : "",
      },
    });
    await waitFor(() => expect(input).toHaveValue("@ /work/a.txt" + suffix));
    fireEvent.click(await screen.findByRole("button", { name: "a.txt" }));
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: /删除|delete/i,
      }),
    );
    await waitFor(() => expect(input).toHaveValue(suffix));
  },
);

it("removes the completion space after converting a file to a line range", async () => {
  const trigger: ComposerTrigger = {
    id: "files:0",
    trigger: "@",
    position: "word",
    search: async () => [
      { id: "file", label: "a.txt", insertText: '@ "/work/a.txt" ' },
    ],
  };
  const view = render(
    <ConversationComposer
      triggers={[trigger]}
      onSubmit={vi.fn()}
      onOpenReference={vi.fn()}
    />,
  );
  const input = view.container.querySelector("textarea")!;
  fireEvent.change(input, { target: { value: "@a" } });
  fireEvent.click(await screen.findByRole("button", { name: "a.txt" }));
  await waitFor(() => expect(input).toHaveValue('@ "/work/a.txt" '));
  fireEvent.click(await screen.findByRole("button", { name: "a.txt" }));
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.change(dialog.getByRole("textbox"), {
    target: { value: "/work/a.txt:1-2" },
  });
  fireEvent.click(dialog.getByRole("button", { name: /保存|save/i }));
  fireEvent.click(await screen.findByRole("button", { name: "a.txt · 1–2" }));
  fireEvent.click(
    within(screen.getByRole("dialog")).getByRole("button", {
      name: /删除|delete/i,
    }),
  );
  await waitFor(() => expect(input).toHaveValue(""));
});

it("continues directory suggestions and inserts a spaced filename as one editable capsule", async () => {
  const trigger: ComposerTrigger = {
    id: "files",
    trigger: "@",
    position: "word",
    acceptsQuery: (query) => !query.startsWith(" "),
    search: async (query) =>
      query === "pro"
        ? [
            {
              id: "dir",
              label: "project notes/",
              insertText: "@project notes/",
              continueQuery: true,
            },
          ]
        : [
            {
              id: "file",
              label: "a.txt",
              insertText: '@ "/work/project notes/a.txt" ',
            },
          ],
  };
  const open = vi.fn();
  const view = render(
    <ConversationComposer
      triggers={[trigger]}
      onSubmit={vi.fn()}
      onOpenReference={open}
    />,
  );
  const input = view.container.querySelector("textarea")!;
  fireEvent.change(input, { target: { value: "@pro" } });
  fireEvent.click(
    await screen.findByRole("button", { name: "project notes/" }),
  );
  fireEvent.click(await screen.findByRole("button", { name: "a.txt" }));
  expect(input).toHaveValue('@ "/work/project notes/a.txt" ');
  expect(screen.queryByRole("listbox")).toBeNull();
  fireEvent.click(await screen.findByRole("button", { name: "a.txt" }));
  fireEvent.click(screen.getByRole("button", { name: /查看|view/i }));
  expect(open).toHaveBeenCalledWith(
    { kind: "file", path: "/work/project notes/a.txt" },
    expect.any(HTMLElement),
    expect.any(Function),
    expect.any(AbortSignal),
  );
});

it("inserts dictated text into the current draft and blocks submission and switching until recognition ends", async () => {
  class Recognition implements BrowserRecognition {
    static last: BrowserRecognition;
    lang = "";
    continuous = false;
    interimResults = false;
    onstart: BrowserRecognition["onstart"] = null;
    onend: BrowserRecognition["onend"] = null;
    onresult: BrowserRecognition["onresult"] = null;
    onerror: BrowserRecognition["onerror"] = null;
    constructor() {
      Recognition.last = this;
    }
    start() {
      this.onstart?.();
    }
    stop() {
      this.onend?.();
    }
    abort = vi.fn();
  }
  vi.stubGlobal("SpeechRecognition", Recognition);
  const provider = vi
    .spyOn(agentApi, "getTranscriptionProviderType")
    .mockResolvedValue({ transcription_provider_type: "disabled" });
  const scope = { agentId: "voice-test", chatId: "chat" };
  const submit = vi.fn().mockResolvedValue({ outcome: "accepted" });
  const activity = vi.fn();
  const view = render(
    <ConversationComposer
      speechScope={scope}
      onActivity={activity}
      onSubmit={submit}
      onOpenReference={vi.fn()}
    />,
  );
  try {
    await screen.findByRole("button", { name: i18n.t("chat.speech.start") });
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "draft " } });
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.speech.start") }),
    );
    act(() => Recognition.last.onerror?.({ error: "not-allowed" }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      i18n.t("chat.speech.microphoneError"),
    );
    expect(screen.getByRole("alert")).not.toHaveTextContent("not-allowed");
    const voice = screen.getByRole("button", {
      name: i18n.t("chat.speech.start"),
    });
    expect(
      voice.parentElement!.parentElement!.parentElement,
    ).not.toContainElement(screen.getByRole("alert"));
    expect(input).toHaveValue("draft ");
    expect(conversationActivity.getOperations(scope)).toEqual([]);
    input.setSelectionRange(6, 6);
    const shortcut = { key: "m", ctrlKey: true, shiftKey: true };
    const ignoredShortcuts = () => {
      const claimed = new KeyboardEvent("keydown", {
        ...shortcut,
        bubbles: true,
        cancelable: true,
      });
      claimed.preventDefault();
      fireEvent(input, claimed);
      fireEvent.keyDown(input, { ...shortcut, keyCode: 229 });
      fireEvent.keyDown(input, { ...shortcut, isComposing: true });
      const drawer = render(
        <OsDrawer open title="Read-only history">
          Snapshot
        </OsDrawer>,
      );
      try {
        const dialog = screen.getByRole("dialog");
        const focused =
          dialog.parentElement!.closest<HTMLElement>('[tabindex="-1"]')!;
        focused.focus();
        expect(document.activeElement).toBe(focused);
        expect(fireEvent.keyDown(focused, shortcut)).toBe(true);
        expect(fireEvent.keyDown(dialog, shortcut)).toBe(true);
        for (const sentinel of focused.querySelectorAll("[data-sentinel]"))
          expect(fireEvent.keyDown(sentinel, shortcut)).toBe(true);
      } finally {
        drawer.unmount();
      }
    };
    const previous = Recognition.last;
    ignoredShortcuts();
    expect(Recognition.last).toBe(previous);
    expect(conversationActivity.getOperations(scope)).toEqual([]);
    fireEvent.keyDown(document, { key: "m", ctrlKey: true, shiftKey: true });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(activity).toHaveBeenLastCalledWith(
      expect.objectContaining({ recording: true }),
    );
    const active = Recognition.last;
    ignoredShortcuts();
    expect(Recognition.last).toBe(active);
    expect(conversationActivity.tryFreeze(scope)).toBeNull();
    expect(screen.getByRole("button", { name: /Send|发送/ })).toBeDisabled();
    fireEvent.keyDown(input, { key: "Enter" });
    expect(submit).not.toHaveBeenCalled();
    act(
      () =>
        Recognition.last.onresult?.({
          resultIndex: 0,
          results: [{ isFinal: true, 0: { transcript: "voice" } }],
        }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.speech.stop") }),
    );
    await waitFor(() => expect(input).toHaveValue("draft voice"));
    expect(activity).toHaveBeenLastCalledWith(
      expect.objectContaining({ recording: false }),
    );
    expect(conversationActivity.getOperations(scope)).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: /Send|发送/ }));
    await waitFor(() =>
      expect(submit).toHaveBeenCalledWith({
        text: "draft voice",
        attachmentIds: [],
      }),
    );
    provider.mockClear();
    view.rerender(
      <ConversationSpeechInput
        scope={scope}
        mode="browser"
        disabled={false}
        onText={vi.fn()}
        onBusy={vi.fn()}
      />,
    );
    expect(provider).not.toHaveBeenCalled();
    fireEvent.click(
      screen.getByRole("button", { name: i18n.t("chat.speech.start") }),
    );
    expect(conversationActivity.tryFreeze(scope)).toBeNull();
    view.unmount();
    expect(Recognition.last.abort).toHaveBeenCalled();
    expect(conversationActivity.getOperations(scope)).toEqual([]);
  } finally {
    view.unmount();
    provider.mockRestore();
    vi.unstubAllGlobals();
  }
});

it("merges registered triggers by priority and registration order, removes stale candidates on unload, and supplies frozen scope", async () => {
  const pending = deferred<readonly ComposerSuggestion[]>();
  const firstSearch = vi.fn().mockReturnValue(pending.promise);
  const secondSearch = vi
    .fn()
    .mockResolvedValue([
      { id: "plugin", label: "Plugin candidate", insertText: "selected " },
    ]);
  const hostSearch = vi
    .fn()
    .mockResolvedValue([
      { id: "host", label: "Host candidate", insertText: "host " },
    ]);
  const host: ComposerTrigger[] = [
    { id: "host", trigger: "#", position: "word", search: hostSearch },
  ];
  const broken = chatExtensions.addSenderTrigger("trigger-broken", {
    id: "broken",
    trigger: "#",
    position: "word",
    get priority(): number {
      throw new Error("Unavailable plugin preferences");
    },
    search: vi.fn(),
  });
  const first = chatExtensions.addSenderTrigger("trigger-first", {
    id: "first",
    trigger: "#",
    position: "word",
    priority: -10,
    search: firstSearch,
  });
  const second = chatExtensions.addSenderTrigger("trigger-second", {
    id: "second",
    trigger: "#",
    position: "word",
    priority: -10,
    enabled: (scope) => scope.agentId === "A",
    search: secondSearch,
  });
  const fallbackSearch = vi.fn().mockResolvedValue([]);
  const fallback = chatExtensions.addSenderTrigger("trigger-fallback", {
    id: "fallback",
    trigger: "#",
    position: "word",
    search: fallbackSearch,
  });
  const submit = vi.fn();
  const element = (agentId: string) => (
    <ConversationComposer
      triggers={host}
      plugin={{
        enabled: true,
        scope: { agentId, chatId: "canonical", sessionId: "runtime" },
        model: async () => null,
      }}
      onSubmit={submit}
      onOpenReference={vi.fn()}
    />
  );
  const view = render(element("A"));
  try {
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "```text\n#x" } });
    await act(async () => {});
    expect(firstSearch).not.toHaveBeenCalled();
    expect(screen.queryByRole("listbox")).toBeNull();
    fireEvent.change(input, { target: { value: "#x", selectionStart: 2 } });
    await waitFor(() => expect(firstSearch).toHaveBeenCalledTimes(1));
    expect(secondSearch).not.toHaveBeenCalled();
    expect(hostSearch).not.toHaveBeenCalled();
    const context = firstSearch.mock.calls[0][2];
    expect(context).toEqual({
      agentId: "A",
      chatId: "canonical",
      sessionId: "runtime",
    });
    expect(Object.isFrozen(context)).toBe(true);
    const entries = chatExtensions.getListSnapshot()["sender.triggers"];
    act(() => {
      chatExtensions.addSenderPrefix("unrelated-trigger-test", {
        id: "prefix",
        node: "extra",
      });
    });
    act(() => chatExtensions.disposeAll("unrelated-trigger-test"));
    expect(chatExtensions.getListSnapshot()["sender.triggers"]).toBe(entries);
    expect(firstSearch).toHaveBeenCalledTimes(1);
    expect(firstSearch.mock.calls[0][1].aborted).toBe(false);
    act(() => first.dispose());
    expect(firstSearch.mock.calls[0][1].aborted).toBe(true);
    const candidate = await screen.findByRole("button", {
      name: "Plugin candidate",
    });
    await act(async () =>
      pending.resolve([
        { id: "late", label: "Unloaded candidate", insertText: "late " },
      ]),
    );
    expect(screen.queryByText("Unloaded candidate")).toBeNull();
    fireEvent.click(candidate);
    expect(input).toHaveValue("selected ");
    expect(submit).not.toHaveBeenCalled();
    view.rerender(element("B"));
    fireEvent.change(input, { target: { value: "#x", selectionStart: 2 } });
    await screen.findByRole("button", { name: "Host candidate" });
    expect(secondSearch).toHaveBeenCalledTimes(1);
    expect(fallbackSearch).not.toHaveBeenCalled();
  } finally {
    view.unmount();
    broken.dispose();
    first.dispose();
    second.dispose();
    fallback.dispose();
    chatExtensions.disposeAll("unrelated-trigger-test");
  }
});

it.each(["pending", "ready", "Enter", "Tab", "click"])(
  "does not send a draft when unloading the only trigger (%s)",
  async (state) => {
    const query = deferred<readonly ComposerSuggestion[]>();
    const search = vi.fn().mockReturnValue(query.promise);
    const acceptsQuery = vi.fn(() => true);
    const registration = chatExtensions.addSenderTrigger("retiring", {
      id: "only",
      trigger: "#",
      position: "word",
      acceptsQuery,
      search,
    });
    const submit = vi.fn().mockResolvedValue({ outcome: "accepted" });
    const view = render(
      <ConversationComposer
        plugin={{
          enabled: true,
          scope: { agentId: "A", chatId: "one", sessionId: "same" },
          model: async () => null,
        }}
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />,
    );
    try {
      const input = view.container.querySelector("textarea")!;
      fireEvent.change(input, {
        target: { value: "draft #x", selectionStart: 8 },
      });
      const editor = screen.getByRole("textbox");
      await waitFor(() => expect(search).toHaveBeenCalledOnce());
      const resolve = () =>
        query.resolve([{ id: "x", label: "Choose X", insertText: "chosen " }]);
      if (state !== "pending") {
        await act(async () => resolve());
        await screen.findByRole("option", { name: "Choose X" });
      }
      const button = screen.queryByRole("button", { name: "Choose X" });
      acceptsQuery.mockClear();
      act(() => {
        registration.dispose();
        if (state === "click") fireEvent.click(button!);
        if (state === "Enter" || state === "Tab")
          fireEvent.keyDown(editor, { key: state });
      });
      expect(input).toHaveValue("draft #x");
      expect(acceptsQuery).not.toHaveBeenCalled();
      expect(search.mock.calls[0][1].aborted).toBe(true);
      if (state === "pending") await act(async () => resolve());
      expect(screen.queryByRole("option")).toBeNull();
      fireEvent.keyDown(editor, { key: "Enter" });
      expect(submit).not.toHaveBeenCalled();
      expect(input).toHaveValue("draft #x");
      expect(
        screen.getByText(i18n.t("chat.suggestionState.empty")),
      ).toBeVisible();
      fireEvent.keyDown(editor, { key: "Escape" });
      fireEvent.keyDown(editor, { key: "Enter" });
      await waitFor(() => expect(submit).toHaveBeenCalledOnce());
    } finally {
      view.unmount();
      registration.dispose();
    }
  },
);

it("keeps valid candidates when a plugin returns malformed insertions", async () => {
  const registration = chatExtensions.addSenderTrigger("mixed", {
    id: "hash",
    trigger: "#",
    position: "word",
    search: vi.fn().mockResolvedValue([
      {
        id: "broken",
        get label(): string {
          throw new Error("Unavailable plugin label");
        },
        insertText: "wrong ",
      },
      { id: "missing", label: "No insertion" },
      { id: "number", label: "Wrong type", insertText: 123 },
      null,
      { id: "valid", label: "Usable", insertText: "chosen " },
    ]),
  });
  const submit = vi.fn();
  const view = render(
    <ConversationComposer
      plugin={{
        enabled: true,
        scope: { agentId: "A", chatId: null, sessionId: null },
        model: async () => null,
      }}
      onSubmit={submit}
      onOpenReference={vi.fn()}
    />,
  );
  try {
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "#x", selectionStart: 2 } });
    await screen.findByRole("option", { name: "Usable" });
    expect(screen.getAllByRole("option")).toHaveLength(1);
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
    expect(input).toHaveValue("chosen ");
    expect(submit).not.toHaveBeenCalled();
  } finally {
    view.unmount();
    registration.dispose();
  }
});

it("cancels registered trigger requests when canonical scope changes without exposing old candidates", async () => {
  const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
  function BrokenCandidate(): never {
    throw new Error("candidate render failed");
  }
  const pending = deferred<readonly ComposerSuggestion[]>();
  const search = vi
    .fn()
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValue([
      { id: "new", label: <BrokenCandidate />, insertText: "new scope " },
    ]);
  const registration = chatExtensions.addSenderTrigger("scoped-trigger", {
    id: "scope",
    trigger: "#",
    position: "word",
    search,
  });
  const submit = vi.fn();
  const element = (chatId: string) => (
    <ConversationComposer
      plugin={{
        enabled: true,
        scope: { agentId: "A", chatId, sessionId: "shared-runtime" },
        model: async () => null,
      }}
      onSubmit={submit}
      onOpenReference={vi.fn()}
    />
  );
  const view = render(element("one"));
  try {
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "#x", selectionStart: 2 } });
    await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
    view.rerender(element("two"));
    const candidate = await screen.findByRole("button", {
      name: "new",
    });
    expect(search.mock.calls[0][1].aborted).toBe(true);
    expect(search.mock.calls[1][2]).toEqual({
      agentId: "A",
      chatId: "two",
      sessionId: "shared-runtime",
    });
    await act(async () =>
      pending.resolve([
        { id: "old", label: "Old scope candidate", insertText: "old " },
      ]),
    );
    expect(screen.queryByText("Old scope candidate")).toBeNull();
    fireEvent.click(candidate);
    expect(input).toHaveValue("new scope ");
    expect(submit).not.toHaveBeenCalled();
  } finally {
    view.unmount();
    registration.dispose();
    errors.mockRestore();
  }
});

it("keeps submission owned by the composer when plugins replace or hide send", async () => {
  let invoke!: () => Promise<void>;
  const result = deferred<{ outcome: "accepted" }>();
  const onSubmit = vi.fn().mockReturnValue(result.promise);
  const registration = chatExtensions.renderComposerControl(
    "sender-test",
    "send",
    (props) => {
      invoke = props.activate;
      return (
        <button disabled={props.disabled} onClick={() => void props.activate()}>
          Custom send
        </button>
      );
    },
  );
  const view = render(
    <ConversationComposer
      initialText="draft"
      onSubmit={onSubmit}
      onOpenReference={vi.fn()}
    />,
  );
  try {
    const saved = invoke;
    fireEvent.compositionStart(screen.getByRole("textbox"));
    expect(screen.getByRole("button", { name: "Custom send" })).toBeDisabled();
    await act(async () => saved());
    expect(onSubmit).not.toHaveBeenCalled();
    fireEvent.compositionEnd(screen.getByRole("textbox"));
    view.rerender(
      <ConversationComposer
        initialText="draft"
        onSubmit={onSubmit}
        onOpenReference={vi.fn()}
        submitDisabled
      />,
    );
    await act(async () => saved());
    expect(onSubmit).not.toHaveBeenCalled();
    view.rerender(
      <ConversationComposer
        initialText="draft"
        onSubmit={onSubmit}
        onOpenReference={vi.fn()}
      />,
    );
    let sent!: Promise<void>;
    act(() => {
      sent = saved();
      void saved();
    });
    expect(onSubmit).toHaveBeenCalledExactlyOnceWith({
      text: "draft",
      attachmentIds: [],
    });
    expect(screen.getByRole("button", { name: "Custom send" })).toBeDisabled();
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "later edit" } });
    act(() => registration.dispose());
    await act(async () => {
      result.resolve({ outcome: "accepted" });
      await sent;
    });
    expect(input).toHaveValue("later edit");
    await act(async () => saved());
    expect(onSubmit).toHaveBeenCalledOnce();
    const hidden = chatExtensions.renderComposerControl(
      "sender-test",
      "send",
      null,
    );
    act(() => {
      view.rerender(
        <ConversationComposer onSubmit={onSubmit} onOpenReference={vi.fn()} />,
      );
    });
    expect(screen.queryByRole("button", { name: /^(发送|Send)$/i })).toBeNull();
    act(() => hidden.dispose());
    expect(
      screen.getByRole("button", { name: /^(发送|Send)$/i }),
    ).toBeEnabled();
    view.unmount();
    await saved();
    expect(onSubmit).toHaveBeenCalledOnce();
  } finally {
    view.unmount();
    chatExtensions.disposeAll("sender-test");
  }
});

it("guards a plugin's cached default send button when submission becomes disabled", async () => {
  const submit = vi.fn().mockResolvedValue({ outcome: "accepted" });
  const registration = chatExtensions.renderComposerControl(
    "cached-button",
    "send",
    function CachedButton({ defaultControl }) {
      const cached = useRef(defaultControl);
      return <>{cached.current}</>;
    },
  );
  const element = (disabled: boolean) => (
    <ConversationComposer
      initialText="Retained draft"
      submitDisabled={disabled}
      onSubmit={submit}
      onOpenReference={vi.fn()}
    />
  );
  const view = render(element(false));
  try {
    const button = screen.getByRole("button", { name: i18n.t("chat.send") });
    view.rerender(element(true));
    await act(async () => {
      fireEvent.click(button);
    });
    expect(submit).not.toHaveBeenCalled();
    view.rerender(element(false));
    await act(async () => {
      fireEvent.click(button);
    });
    expect(submit).toHaveBeenCalledExactlyOnceWith({
      text: "Retained draft",
      attachmentIds: [],
    });
  } finally {
    view.unmount();
    registration.dispose();
  }
});

it("recovers the current send control and retires callbacks after a plugin render failure", async () => {
  const submit = vi.fn().mockResolvedValue({ outcome: "accepted" });
  const pluginId = "send-fault";
  const errors = vi.spyOn(console, "error").mockImplementation(() => {});
  let stale!: () => Promise<void>;
  const view = render(
    <ConversationComposer
      initialText="Retained draft"
      onSubmit={submit}
      onOpenReference={vi.fn()}
    />,
  );
  try {
    const editor = view.container.querySelector("textarea")!;
    act(() => {
      chatExtensions.renderComposerControl(pluginId, "send", (props) => {
        stale = props.activate;
        return <button onClick={props.activate}>Custom send</button>;
      });
    });
    expect(screen.getByRole("button", { name: "Custom send" })).toBeEnabled();
    act(() => {
      chatExtensions.renderComposerControl(pluginId, "send", () => {
        throw new Error("Intentional renderer failure");
      });
    });
    expect(
      screen.getByRole("button", { name: i18n.t("chat.send") }),
    ).toBeEnabled();
    expect(editor).toHaveValue("Retained draft");
    await act(async () => stale());
    expect(submit).not.toHaveBeenCalled();
    act(() => {
      chatExtensions.renderComposerControl(
        pluginId,
        "send",
        ({ defaultControl }) => <>{defaultControl}</>,
      );
    });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("chat.send") }));
    await waitFor(() =>
      expect(submit).toHaveBeenCalledExactlyOnceWith({
        text: "Retained draft",
        attachmentIds: [],
      }),
    );
    await waitFor(() => expect(editor).toHaveValue(""));
  } finally {
    view.unmount();
    chatExtensions.disposeAll(pluginId);
    errors.mockRestore();
  }
});

it("discloses several settings failures in one place while retaining independent recovery", () => {
  const recoverModel = vi.fn();
  const retryShortcuts = vi.fn();
  const submit = vi.fn();
  const panel = (showModel: boolean, showShortcuts: boolean) => (
    <ConversationComposer
      initialText="keep draft"
      onOpenReference={vi.fn()}
      onSubmit={submit}
      submitDisabled={showModel}
      toolbar={
        <>
          {showModel && (
            <SettingsFeedback
              label="Model unavailable"
              retryLabel="Reload model"
              onRetry={recoverModel}
            />
          )}
          {showShortcuts && (
            <SettingsFeedback
              label="Shortcuts unavailable"
              retryLabel="Reload shortcuts"
              onRetry={retryShortcuts}
            />
          )}
        </>
      }
    />
  );
  const view = render(panel(true, true));
  const settings = screen.getByRole("button", {
    name: /Model unavailable.*Shortcuts unavailable/,
  });
  expect(settings).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("button", { name: "Reload model" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Reload shortcuts" })).toBeNull();
  expect(
    screen.getByRole("button", { name: i18n.t("chat.send") }),
  ).toBeDisabled();

  fireEvent.click(settings);
  expect(settings).toHaveAttribute("aria-expanded", "true");
  const reloadModel = screen.getByRole("button", { name: "Reload model" });
  const reloadShortcuts = screen.getByRole("button", {
    name: "Reload shortcuts",
  });
  reloadModel.focus();
  fireEvent.click(reloadModel);
  expect(recoverModel).toHaveBeenCalledOnce();
  expect(retryShortcuts).not.toHaveBeenCalled();
  expect(reloadShortcuts).toHaveFocus();

  fireEvent.click(settings);
  expect(screen.queryByRole("button", { name: "Reload shortcuts" })).toBeNull();
  view.rerender(panel(false, true));
  expect(settings).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Reload shortcuts" }));
  expect(retryShortcuts).toHaveBeenCalledOnce();
  expect(
    screen.getByRole("button", { name: i18n.t("chat.send") }),
  ).toBeEnabled();
  view.rerender(panel(false, false));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(view.container.querySelector("textarea")).toHaveValue("keep draft");
  expect(submit).not.toHaveBeenCalled();
});

it("exposes mode failures outside the hidden toolbar and keeps the draft when checking", async () => {
  const refresh = vi.fn();
  const submit = vi.fn();
  const panel = (failed: boolean) => (
    <ConversationComposer
      initialText="keep draft"
      onOpenReference={vi.fn()}
      onSubmit={submit}
      toolbar={
        <ConversationLoop
          disabled={false}
          snapshot={{
            state: failed ? "unknown" : "idle",
            error: failed ? new Error("long error detail") : undefined,
            selectedId: "default",
            modes: [],
            loading: false,
            switching: false,
          }}
          onRefresh={refresh}
          onSelect={vi.fn()}
          onExitAdvisor={vi.fn()}
        />
      }
    />
  );
  const view = render(panel(true));
  const feedback = screen.getByRole("alert");
  expect(feedback.closest('[data-open="false"]')).toBeNull();
  expect(feedback.querySelector("details")).not.toHaveAttribute("open");
  fireEvent.click(screen.getByText(i18n.t("chat.loopUnknown")));
  expect(screen.getByText("long error detail")).toBeVisible();
  const retry = screen.getByRole("button", {
    name: i18n.t("chat.refreshLoop"),
  });
  retry.focus();
  fireEvent.click(retry);
  expect(refresh).toHaveBeenCalledOnce();
  // jsdom moves the selection but does not focus contenteditable like a browser.
  await waitFor(() =>
    expect(
      screen
        .getByRole("textbox")
        .contains(document.getSelection()?.anchorNode ?? null),
    ).toBe(true),
  );
  view.rerender(panel(false));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(view.container.querySelector("textarea")).toHaveValue("keep draft");
  expect(submit).not.toHaveBeenCalled();
});

it.each(["review", "audit"])(
  "keeps the keyboard choice when a delayed /%s mode arrives before skills",
  async (mode) => {
    const submit = vi.fn();
    const renderComposer = (withMode: boolean) => (
      <ConversationComposer
        triggers={[
          createSlashTrigger({
            commands: [{ value: "new" }],
            skills: [{ name: "audit" }, { name: "notes" }],
            modes: withMode
              ? [
                  {
                    id: mode,
                    name: "Review",
                    slash_command: mode,
                    source: "plugin",
                    description: "Review",
                  },
                ]
              : [],
            language: "en",
            t: (k) => k,
          }),
        ]}
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />
    );
    const view = render(renderComposer(false));
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "/", selectionStart: 1 } });
    const editor = screen.getByRole("textbox");
    await screen.findByRole("option", { name: "/notes" });
    fireEvent.keyDown(editor, { key: "ArrowUp" });
    expect(screen.getByRole("option", { name: "/notes" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    view.rerender(renderComposer(true));
    await screen.findByRole("option", { name: /Review/ });
    expect(screen.getByRole("option", { name: "/notes" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    fireEvent.keyDown(editor, { key: "Tab" });
    expect(input).toHaveValue("/notes ");
    expect(submit).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "/", selectionStart: 1 } });
    expect(await screen.findByRole("option", { name: "/new" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  },
);

it.each(["ArrowDown", "ArrowUp"])(
  "does not silently replace a removed slash choice before %s",
  async (arrow) => {
    const submit = vi.fn();
    const page = (installed: boolean) => (
      <ConversationComposer
        triggers={[
          createSlashTrigger({
            commands: [{ value: "new" }, { value: "clear" }],
            modes: [],
            skills: [],
            plugins: installed ? [{ value: "notes" }] : [],
            language: "en",
            t: (key) => key,
          }),
        ]}
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />
    );
    const view = render(page(true));
    const input = view.container.querySelector("textarea")!;
    fireEvent.change(input, { target: { value: "/", selectionStart: 1 } });
    const editor = screen.getByRole("textbox");
    await screen.findByRole("option", { name: "/notes" });
    fireEvent.keyDown(editor, { key: "ArrowUp" });
    expect(screen.getByRole("option", { name: "/notes" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    view.rerender(page(false));
    await screen.findByRole("option", { name: "/clear" });
    expect(screen.queryByRole("option", { selected: true })).toBeNull();
    expect(editor).not.toHaveAttribute("aria-activedescendant");
    fireEvent.keyDown(editor, { key: "Enter" });
    expect(fireEvent.keyDown(editor, { key: "Tab" })).toBe(true);
    expect(input).toHaveValue("/");
    fireEvent.keyDown(editor, { key: arrow });
    fireEvent.keyDown(editor, { key: "Enter" });
    expect(input).toHaveValue(arrow === "ArrowDown" ? "/new " : "/clear ");
    expect(submit).not.toHaveBeenCalled();
  },
);

it("reveals a restored toolbar focus without scrolling the editor or transcript", () => {
  const host = render(
    <ConversationComposer
      onSubmit={vi.fn()}
      onOpenReference={vi.fn()}
      toolbar={
        <>
          <button>First setting</button>
          <button>Last setting</button>
        </>
      }
    />,
  );
  try {
    const last = screen.getByRole("button", { name: "Last setting" });
    const first = screen.getByRole("button", { name: "First setting" });
    const toolbar = last.parentElement!;
    const outer = toolbar.parentElement!;
    outer.scrollTop = 28;
    vi.spyOn(toolbar, "getBoundingClientRect").mockReturnValue(
      new DOMRect(0, 210, 200, 72),
    );
    vi.spyOn(last, "getBoundingClientRect").mockReturnValue(
      new DOMRect(0, 270, 90, 32),
    );
    vi.spyOn(first, "getBoundingClientRect").mockReturnValue(
      new DOMRect(0, 190, 90, 32),
    );
    act(() => last.focus({ preventScroll: true }));
    expect(toolbar.scrollTop).toBe(24);
    act(() => first.focus({ preventScroll: true }));
    expect(toolbar.scrollTop).toBe(0);
    expect(outer.scrollTop).toBe(28);
    expect(first).toHaveFocus();
  } finally {
    host.unmount();
  }
});

it.each(["accepted", "rejected"] as const)(
  "persists only unsent text after %s",
  async (outcome) => {
    const key = "qwenpaw_next_input:submit-test";
    const submit = vi.fn().mockResolvedValue({ outcome });
    const view = render(
      <ConversationComposer
        storageKey={key}
        initialText="sample"
        onSubmit={submit}
        onOpenReference={vi.fn()}
      />,
    );
    try {
      expect(JSON.parse(sessionStorage.getItem(key)!).text).toBe("sample");
      await act(async () =>
        fireEvent.click(
          screen.getByRole("button", { name: i18n.t("chat.send") }),
        ),
      );
      expect(submit).toHaveBeenCalledOnce();
      if (outcome === "accepted")
        expect(sessionStorage.getItem(key)).toBeNull();
      else expect(JSON.parse(sessionStorage.getItem(key)!).text).toBe("sample");
    } finally {
      view.unmount();
      sessionStorage.removeItem(key);
    }
  },
);

it("prefers saved text over metadata and preserves edits while the receipt is pending", async () => {
  const key = "qwenpaw_next_input:edits";
  sessionStorage.setItem(
    key,
    JSON.stringify({ text: "mine", start: 1, end: 1 }),
  );
  const receipt = deferred<{ outcome: "accepted" }>();
  const submit = vi.fn(() => receipt.promise);
  const view = render(
    <ConversationComposer
      storageKey={key}
      initialText="prefill"
      onSubmit={submit}
      onOpenReference={vi.fn()}
    />,
  );
  try {
    const input = view.container.querySelector("textarea")!;
    expect(input).toHaveValue("mine");
    fireEvent.click(screen.getByRole("button", { name: i18n.t("chat.send") }));
    expect(submit).toHaveBeenCalledOnce();
    fireEvent.change(input, { target: { value: "new edits" } });
    await act(async () => receipt.resolve({ outcome: "accepted" }));
    expect(JSON.parse(sessionStorage.getItem(key)!).text).toBe("new edits");
  } finally {
    view.unmount();
    sessionStorage.removeItem(key);
  }
});
