import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ComposedProvider from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/ChatAnywhere/ComposedProvider";
import SdkInput from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Chat/Input";
import type { IAgentScopeRuntimeWebUIOptions } from "@agentscope-ai/chat";
import { LongTextPasteInput, LongTextPasteProvider } from "./LongTextPaste";
import { useChatInputDraft } from "./chatInputDraft";
import type { StageDraft } from "./pendingDrafts";
import defaultConfig from "./OptionsPanel/defaultConfig";
import i18n from "../../i18n";
import type { ComponentProps } from "react";
import { ConfigProvider } from "antd";

vi.mock("@agentscope-ai/design", async (importOriginal) => {
  const design = await importOriginal<Record<string, unknown>>();
  const { ConfigProvider } = await import("antd");
  return { ...design, ConfigProvider };
});

vi.mock("@agentscope-ai/icons", async (importOriginal) => {
  const icons = await importOriginal<Record<string, unknown>>();
  const placeholder = () => <span />;
  return new Proxy(icons, {
    has: (target, key) =>
      Reflect.has(target, key) || String(key).startsWith("Spark"),
    get: (target, key) =>
      Reflect.get(target, key) ??
      (String(key).startsWith("Spark") ? placeholder : undefined),
  });
});

// jsdom has no native clipboard constructors; the installed SDK is not mocked.
class TestDataTransfer {
  files: File[] = [];
  items = {
    add: (file: File) => this.files.push(file),
    [Symbol.iterator]: () => {
      const items = this.files.map((file) => ({
        kind: "file",
        getAsFile: () => file,
      }));
      return items[Symbol.iterator]();
    },
  };
  getData = () => "";
}

class TestClipboardEvent extends Event {
  clipboardData: DataTransfer | null;
  constructor(type: string, init: ClipboardEventInit = {}) {
    super(type, init);
    this.clipboardData = init.clipboardData ?? null;
  }
}

type UploadRequest = NonNullable<
  NonNullable<
    NonNullable<IAgentScopeRuntimeWebUIOptions["sender"]>["attachments"]
  >["customRequest"]
>;

function Composer({
  upload,
  submit = vi.fn(),
  attachments = true,
  scopeKey = "session-a",
  beforeSubmit,
  direct = false,
  queue,
}: {
  upload: UploadRequest;
  direct?: boolean;
  queue?: ComponentProps<typeof SdkInput>["queue"];
  submit?: ComponentProps<typeof SdkInput>["onSubmit"];
  attachments?: boolean;
  scopeKey?: string;
  beforeSubmit?: NonNullable<
    IAgentScopeRuntimeWebUIOptions["sender"]
  >["beforeSubmit"];
}) {
  const {
    beginPendingDraft,
    draftEditorRef,
    getSubmitScope,
    onDraftChange,
    scopeUpload,
  } = useChatInputDraft(direct, "agent", scopeKey);
  return (
    <ConfigProvider theme={{ token: { motion: false } }}>
      <LongTextPasteProvider enabled={attachments} scopeKey={scopeKey}>
        <ComposedProvider
          cards={{}}
          options={{
            api: {},
            session: {},
            sender: {
              ...defaultConfig.sender,
              ...(direct
                ? {
                    beginPendingDraft,
                    draftEditorRef,
                    getSubmitScope,
                    onDraftChange,
                  }
                : {}),
              beforeSubmit: direct
                ? async (_data, stage?: StageDraft) => {
                    stage?.();
                    return true;
                  }
                : beforeSubmit,
              attachments: attachments
                ? { customRequest: direct ? scopeUpload(upload) : upload }
                : undefined,
              components: {
                input: LongTextPasteInput,
              },
            },
          }}
        >
          <SdkInput onCancel={vi.fn()} onSubmit={submit} queue={queue} />
        </ComposedProvider>
      </LongTextPasteProvider>
    </ConfigProvider>
  );
}

async function selectDraft(start: number, end = start) {
  const editor = screen.getByRole("textbox") as HTMLTextAreaElement;
  await act(async () => {
    editor.focus();
  });
  await act(async () => {
    editor.setSelectionRange(start, end);
  });
  return editor;
}

async function pasteText(text: string) {
  await act(async () => {
    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    const start = textarea.selectionStart;
    const end = textarea.selectionEnd;
    const draft = textarea.value;
    const nativePaste = fireEvent.paste(textarea, {
      clipboardData: {
        files: [],
        items: [],
        getData: (format: string) =>
          format === "text/plain" || format === "text" ? text : "",
      },
    });
    // jsdom dispatches paste but does not perform the browser's default edit.
    if (nativePaste) {
      fireEvent.change(textarea, {
        target: { value: `${draft.slice(0, start)}${text}${draft.slice(end)}` },
      });
      textarea.setSelectionRange(start + text.length, start + text.length);
    }
  });
}

async function setup(draft: string, upload = vi.fn<UploadRequest>()) {
  const submit = vi.fn();
  const view = render(<Composer upload={upload} submit={submit} />);
  const textarea = view.container.querySelector("textarea")!;
  fireEvent.change(textarea, { target: { value: draft } });
  await waitFor(() => expect(screen.getByRole("textbox")).toHaveValue(draft));
  await selectDraft(draft.length);
  return { ...view, textarea, upload, submit };
}

function readFile(file: File) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = reject;
    reader.readAsText(file);
  });
}

describe("long-text paste with the installed SDK", () => {
  beforeEach(async () => {
    localStorage.clear();
    vi.stubGlobal("DataTransfer", TestDataTransfer);
    vi.stubGlobal("ClipboardEvent", TestClipboardEvent);
    await i18n.changeLanguage("en");
  });

  afterEach(() => vi.unstubAllGlobals());

  it("keeps a 6000-character draft when a 5000-character paste crosses the old limit", async () => {
    const draft = "a".repeat(6000);
    const pasted = "b".repeat(5000);
    const { textarea, upload } = await setup(draft);
    await pasteText(pasted);
    await waitFor(() => expect(textarea).toHaveValue(draft + pasted));
    expect(upload).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("pastes exactly 10000 characters without a dialog", async () => {
    const { textarea } = await setup("draft");
    await pasteText("b".repeat(10000));
    await waitFor(() => expect(textarea.value).toHaveLength(10005));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("pastes into an empty composer without truncation", async () => {
    const { textarea, upload } = await setup("");
    const pasted = "b".repeat(10001);
    await pasteText(pasted);
    fireEvent.click(
      await screen.findByRole("button", { name: "Paste as text" }),
    );
    await waitFor(() => expect(textarea).toHaveValue(pasted));
    expect(upload).not.toHaveBeenCalled();
  });

  it("keeps pasted text when a pending send clears the draft during the choice", async () => {
    const { textarea, upload } = await setup("submitted draft");
    const pasted = "b".repeat(10001);
    await pasteText(pasted);
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    fireEvent.change(textarea, { target: { value: "" } });
    await waitFor(() => expect(textarea).toHaveValue(""));
    fireEvent.click(screen.getByRole("button", { name: "Paste as text" }));
    await waitFor(() => expect(textarea).toHaveValue(pasted));
    expect(upload).not.toHaveBeenCalled();
  });

  it("replaces only the selection with complete editable plain text and submits it", async () => {
    const { textarea, upload, submit } = await setup("before REPLACE after");
    await selectDraft(7, 14);
    const pasted = "line\n".repeat(2500);
    await pasteText(pasted);
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(textarea).toHaveValue("before REPLACE after");
    fireEvent.click(screen.getByRole("button", { name: "Paste as text" }));
    const expected = `before ${pasted} after`;
    await waitFor(() => expect(textarea).toHaveValue(expected));
    expect(upload).not.toHaveBeenCalled();
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
    await waitFor(() => expect(submit).toHaveBeenCalled());
    expect(submit.mock.calls[0][0].query).toBe(expected);
  });

  it("uploads only each pasted section, preserving the selected draft and later edits", async () => {
    const upload = vi.fn<UploadRequest>();
    const { textarea } = await setup("keep this draft", upload);
    await selectDraft(5, 9);
    const first = "first".repeat(2200);
    await pasteText(first);
    fireEvent.click(
      await screen.findByRole("button", { name: "Attach as file" }),
    );
    await waitFor(() => expect(upload).toHaveBeenCalledTimes(1));
    expect(await readFile(upload.mock.calls[0][0].file as File)).toBe(first);
    expect(textarea).toHaveValue("keep this draft");
    await selectDraft(15);
    await pasteText(" edited");
    await waitFor(() => expect(textarea).toHaveValue("keep this draft edited"));
    await act(
      async () => upload.mock.calls[0][0].onSuccess?.({ url: "/first.txt" }),
    );
    expect(textarea).toHaveValue("keep this draft edited");

    const second = "second".repeat(2000);
    await selectDraft(textarea.value.length);
    await pasteText(second);
    fireEvent.click(
      await screen.findByRole("button", { name: "Attach as file" }),
    );
    await waitFor(() => expect(upload).toHaveBeenCalledTimes(2));
    expect(await readFile(upload.mock.calls[1][0].file as File)).toBe(second);
    expect(textarea).toHaveValue("keep this draft edited");
  });

  it("preserves the draft and the source attachment when uploading fails", async () => {
    const errorLog = vi.spyOn(console, "error").mockImplementation(() => {});
    const { textarea, upload, submit } = await setup("keep this draft");
    const pasted = "attachment".repeat(1100);
    await pasteText(pasted);
    fireEvent.click(
      await screen.findByRole("button", { name: "Attach as file" }),
    );
    await waitFor(() => expect(upload).toHaveBeenCalledTimes(1));
    await act(
      async () => upload.mock.calls[0][0].onError?.(new Error("Upload failed")),
    );
    expect(textarea).toHaveValue("keep this draft");
    expect(await readFile(upload.mock.calls[0][0].file as File)).toBe(pasted);
    expect(screen.getByText(/prompt-\d+\.txt/)).toBeInTheDocument();
    expect(submit).not.toHaveBeenCalled();
    errorLog.mockRestore();
  });

  it("cancels without modifying the draft or uploading", async () => {
    const { textarea, upload } = await setup("keep this draft");
    await pasteText("b".repeat(10001));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(textarea).toHaveValue("keep this draft");
    expect(upload).not.toHaveBeenCalled();
  });

  it("discards a pending choice when the conversation changes", async () => {
    const { rerender, textarea, upload } = await setup("keep this draft");
    await pasteText("b".repeat(10001));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    rerender(<Composer upload={upload} scopeKey="session-b" />);
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(textarea).toHaveValue("keep this draft");
    expect(upload).not.toHaveBeenCalled();
  });

  it("uses plain text when the backend has no attachment support", async () => {
    const { rerender, textarea, upload } = await setup("draft");
    rerender(<Composer upload={upload} attachments={false} />);
    await selectDraft(5);
    const pasted = "b".repeat(10001);
    await pasteText(pasted);
    await waitFor(() => expect(textarea).toHaveValue(`draft${pasted}`));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(upload).not.toHaveBeenCalled();
  });

  it("keeps native file paste on the existing attachment path", async () => {
    const { textarea, upload } = await setup("draft");
    const file = new File(["file content"], "notes.txt", {
      type: "text/plain",
    });
    fireEvent.paste(screen.getByRole("textbox"), {
      clipboardData: {
        files: [file],
        items: [],
        getData: () => "b".repeat(10001),
      },
    });
    await waitFor(() => expect(upload).toHaveBeenCalledTimes(1));
    expect(upload.mock.calls[0][0].file).toBe(file);
    expect(textarea).toHaveValue("draft");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it.each([false, true])(
    "keeps a failed attachment in its original session when the SDK input is reused (finish B while away: %s)",
    async (away) => {
      const upload = vi.fn<UploadRequest>();
      const submit = vi
        .fn<ComponentProps<typeof SdkInput>["onSubmit"]>()
        .mockRejectedValueOnce(new Error("network failed"))
        .mockResolvedValue(undefined);
      const composer = (scopeKey: string) => (
        <Composer upload={upload} submit={submit} direct scopeKey={scopeKey} />
      );
      const view = render(composer("A"));
      const input = screen.getByRole("textbox");
      fireEvent.input(input, { target: { value: "message A" } });
      fireEvent.paste(input, {
        clipboardData: {
          files: [new File(["file A"], "only-A.txt")],
          getData: () => "",
        },
      });
      await waitFor(() => expect(upload).toHaveBeenCalledOnce());
      await act(
        async () => upload.mock.calls[0][0].onSuccess?.({ url: "only-A.txt" }),
      );
      fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
      await waitFor(() => expect(submit).toHaveBeenCalledOnce());
      await waitFor(() => expect(input).toHaveValue("message A"));
      expect(screen.getByText("only-A.txt")).toBeInTheDocument();
      view.rerender(composer("B"));
      expect(screen.getByRole("textbox")).toBe(input);
      fireEvent.input(input, { target: { value: "message B" } });
      fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
      await waitFor(() => expect(submit).toHaveBeenCalledTimes(2));
      expect(submit.mock.calls[1][0].fileList).toEqual([]);
      fireEvent.paste(input, {
        clipboardData: {
          files: [new File(["file B"], "only-B.txt")],
          getData: () => "",
        },
      });
      await waitFor(() => expect(upload).toHaveBeenCalledTimes(2));
      if (away) view.rerender(composer("A"));
      await act(
        async () => upload.mock.calls[1][0].onSuccess?.({ url: "only-B.txt" }),
      );
      if (!away) {
        expect(screen.getByText("only-B.txt")).toBeInTheDocument();
        view.rerender(composer("A"));
      }
      await waitFor(() => expect(input).toHaveValue("message A"));
      expect(screen.getByText("only-A.txt")).toBeInTheDocument();
      fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
      await waitFor(() => expect(submit).toHaveBeenCalledTimes(3));
      expect(submit.mock.calls[2][0].fileList).toEqual(
        submit.mock.calls[0][0].fileList,
      );
      view.rerender(composer("B"));
      expect(screen.getByText("only-B.txt")).toBeInTheDocument();
      fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
      await waitFor(() => expect(submit).toHaveBeenCalledTimes(4));
      expect(submit.mock.calls[3][0].fileList).toMatchObject([
        { name: "only-B.txt", status: "done", response: { url: "only-B.txt" } },
      ]);
    },
  );

  it("settles a background picker failure only in its own session", async () => {
    const upload = vi.fn<UploadRequest>();
    const submit = vi
      .fn<ComponentProps<typeof SdkInput>["onSubmit"]>()
      .mockResolvedValue(undefined);
    const composer = (scopeKey: string) => (
      <Composer upload={upload} submit={submit} direct scopeKey={scopeKey} />
    );
    const view = render(composer("A"));
    const picker = view.container.querySelector('input[type="file"]')!;
    fireEvent.change(picker, {
      target: { files: [new File(["bad"], "failed.txt")] },
    });
    await waitFor(() => expect(upload).toHaveBeenCalledOnce());
    view.rerender(composer("B"));
    await act(
      async () => upload.mock.calls[0][0].onError?.(new Error("Upload failed")),
    );
    expect(screen.queryByText("failed.txt")).not.toBeInTheDocument();
    view.rerender(composer("A"));
    expect(screen.getByText("failed.txt")).toBeInTheDocument();
    const input = screen.getByRole("textbox");
    fireEvent.input(input, { target: { value: "text only" } });
    fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
    await waitFor(() => expect(submit).toHaveBeenCalledOnce());
    expect(submit.mock.calls[0][0].fileList).toEqual([]);
  });

  it.each(["", "with text"])(
    "restores exactly the failed upload and text for a retry (%s)",
    async (value) => {
      const upload = vi.fn<UploadRequest>();
      let reject!: (reason: Error) => void;
      const submit = vi
        .fn<ComponentProps<typeof SdkInput>["onSubmit"]>()
        .mockImplementationOnce(
          () =>
            new Promise<void>((_, fail) => {
              reject = fail;
            }),
        )
        .mockResolvedValueOnce(undefined);
      render(<Composer upload={upload} submit={submit} direct />);
      const input = screen.getByRole("textbox");
      if (value) fireEvent.input(input, { target: { value } });
      fireEvent.paste(input, {
        clipboardData: {
          files: [new File(["file"], "notes.txt")],
          getData: () => "",
        },
      });
      await waitFor(() => expect(upload).toHaveBeenCalledOnce());
      await act(
        async () => upload.mock.calls[0][0].onSuccess?.({ url: "notes.txt" }),
      );
      fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
      await waitFor(() => expect(submit).toHaveBeenCalledOnce());
      expect(input).toHaveValue("");
      expect(screen.queryByText("notes.txt")).not.toBeInTheDocument();
      const first = submit.mock.calls[0][0];
      await act(async () => reject(new Error("network failed")));
      await waitFor(() =>
        expect(screen.getByText("notes.txt")).toBeInTheDocument(),
      );
      expect(input).toHaveValue(value);
      fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
      await waitFor(() => expect(submit).toHaveBeenCalledTimes(2));
      expect(submit.mock.calls[1][0].fileList).toEqual(first.fileList);
      expect(submit.mock.calls[1][0].query).toBe(value);
      expect(upload).toHaveBeenCalledOnce();
    },
  );

  it.each([
    { nextDraft: "hello", direct: true },
    { nextDraft: "next message", direct: true },
    { nextDraft: "hello", direct: false },
    { nextDraft: "next message", direct: false },
  ])(
    "clears once and preserves $nextDraft with new files (direct=$direct)",
    async ({ nextDraft, direct }) => {
      let finish!: () => void;
      const request = new Promise<void>((resolve) => {
        finish = resolve;
      });
      const submit = vi.fn<ComponentProps<typeof SdkInput>["onSubmit"]>(
        () => request,
      );
      const upload = vi.fn<UploadRequest>();
      render(
        <Composer
          upload={upload}
          submit={submit}
          direct={direct}
          beforeSubmit={async () => ({ proceed: true, clear: true })}
        />,
      );
      const textarea = screen.getByRole("textbox");
      fireEvent.change(textarea, { target: { value: "hello" } });
      fireEvent.paste(textarea, {
        clipboardData: {
          files: [new File(["submitted"], "notes.txt")],
          getData: () => "",
        },
      });
      await waitFor(() => expect(upload).toHaveBeenCalledOnce());
      await act(async () => {
        upload.mock.calls[0][0].onSuccess?.({ url: "notes.txt" });
      });
      fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
      await waitFor(() => expect(submit).toHaveBeenCalledOnce());
      expect(textarea).toHaveValue("");
      expect(screen.queryByText("notes.txt")).not.toBeInTheDocument();
      expect(submit.mock.calls[0][0]).toMatchObject({
        query: "hello",
        fileList: [{ name: "notes.txt", response: { url: "notes.txt" } }],
      });

      fireEvent.change(textarea, { target: { value: nextDraft } });
      fireEvent.paste(textarea, {
        clipboardData: {
          files: [new File(["next"], "next.txt")],
          getData: () => "",
        },
      });
      await waitFor(() => expect(upload).toHaveBeenCalledTimes(2));
      await act(async () => {
        upload.mock.calls[1][0].onSuccess?.({ url: "next.txt" });
        submit.mock.calls[0][1]?.onAccepted?.();
        finish();
      });
      expect(textarea).toHaveValue(nextDraft);
      expect(screen.getByText("next.txt")).toBeInTheDocument();
    },
  );

  it.each([false, true])(
    "shares attachment filtering and cleanup for ordinary/steer submission (steer=%s)",
    async (steer) => {
      const upload = vi.fn<UploadRequest>();
      const submit = vi.fn();
      const enqueue = vi.fn();
      const beforeSubmit = vi.fn(
        async (
          _data: Parameters<
            NonNullable<
              NonNullable<
                IAgentScopeRuntimeWebUIOptions["sender"]
              >["beforeSubmit"]
            >
          >[0],
        ) => ({ proceed: !steer, clear: true }),
      );
      render(
        <Composer
          upload={upload}
          submit={submit}
          beforeSubmit={beforeSubmit}
          queue={
            steer
              ? { items: [], isOwner: false, onEnqueue: enqueue }
              : undefined
          }
        />,
      );
      const textarea = screen.getByRole("textbox");
      const pasteFile = (name: string) =>
        fireEvent.paste(textarea, {
          clipboardData: { files: [new File([name], name)], getData: () => "" },
        });
      pasteFile("failed.txt");
      await waitFor(() => expect(upload).toHaveBeenCalledTimes(1));
      await act(async () => {
        upload.mock.calls[0][0].onError?.(new Error("Upload failed"));
      });
      fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
      await act(async () => {});
      expect(beforeSubmit).not.toHaveBeenCalled();
      fireEvent.change(textarea, { target: { value: "send valid content" } });
      pasteFile("ready.txt");
      await waitFor(() => expect(upload).toHaveBeenCalledTimes(2));
      fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
      await act(async () => {});
      expect(beforeSubmit).not.toHaveBeenCalled();
      expect(textarea).toHaveValue("send valid content");
      await act(async () => {
        upload.mock.calls[1][0].onSuccess?.({ url: "/ready.txt" });
      });
      fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
      await waitFor(() => expect(beforeSubmit).toHaveBeenCalledOnce());
      expect(beforeSubmit.mock.calls[0][0]).toMatchObject({
        query: "send valid content",
        fileList: [{ name: "ready.txt" }],
      });
      expect(beforeSubmit.mock.calls[0][0].fileList).toHaveLength(1);
      await waitFor(() => expect(textarea).toHaveValue(""));
      expect(screen.getByText("failed.txt")).toBeInTheDocument();
      expect(screen.queryByText("ready.txt")).not.toBeInTheDocument();
      expect(enqueue).not.toHaveBeenCalled();
      expect(submit).toHaveBeenCalledTimes(steer ? 0 : 1);
    },
  );

  it("retains a rejected busy submission without enqueueing or ordinary fallback", async () => {
    const upload = vi.fn<UploadRequest>();
    const submit = vi.fn();
    const enqueue = vi.fn();
    const beforeSubmit = vi.fn(async () => false);
    render(
      <Composer
        upload={upload}
        submit={submit}
        beforeSubmit={beforeSubmit}
        queue={{ items: [], isOwner: false, onEnqueue: enqueue }}
      />,
    );
    const textarea = screen.getByRole("textbox");
    fireEvent.change(textarea, { target: { value: "task just ended" } });
    fireEvent.paste(textarea, {
      clipboardData: {
        files: [new File(["retain"], "retain.txt")],
        getData: () => "",
      },
    });
    await waitFor(() => expect(upload).toHaveBeenCalledOnce());
    await act(async () => {
      upload.mock.calls[0][0].onSuccess?.({ url: "/retain.txt" });
    });
    fireEvent.keyDown(textarea, { key: "Enter", code: "Enter", ctrlKey: true });
    await waitFor(() => expect(beforeSubmit).toHaveBeenCalledOnce());
    expect(textarea).toHaveValue("task just ended");
    expect(screen.getByText("retain.txt")).toBeInTheDocument();
    expect(enqueue).not.toHaveBeenCalled();
    expect(submit).not.toHaveBeenCalled();
  });
});
