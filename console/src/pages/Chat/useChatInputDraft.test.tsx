import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
} from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import { stripRouterBasename } from "../../utils/navigationMode";
import { getSessionIdFromPath } from "../../utils/sessionRoute";
import {
  DRAFT_STORAGE_KEY_PREFIX,
  getDraftStorageKey,
  handoverDraftToSession,
  rotatePendingComposer,
  useChatInputDraft,
} from "./chatInputDraft";

/**
 * Mounts the real draft hook. ChatPage's integration suite mocks
 * setTextareaValue, so it cannot show whether the composer is cleared.
 */

function Harness({ sessionId }: { sessionId?: string }) {
  useChatInputDraft(true, "agent-a", sessionId);
  return (
    <div className="sender">
      <textarea aria-label="composer" />
    </div>
  );
}

function AgentHarness({
  agentId,
  sessionId,
}: {
  agentId: string;
  sessionId?: string;
}) {
  useChatInputDraft(true, agentId, sessionId);
  return (
    <div className="sender">
      <textarea aria-label="composer" />
    </div>
  );
}

function SessionSwitch() {
  const [sessionId, setSessionId] = useState("session-a");
  useChatInputDraft(true, "agent-a", sessionId);
  return (
    <>
      <button type="button" onClick={() => setSessionId("session-b")}>
        open-b
      </button>
      <div className="sender">
        <textarea aria-label="composer" />
      </div>
    </>
  );
}

function DesktopRouteHarness() {
  const sessionId = getSessionIdFromPath(useLocation().pathname);
  useChatInputDraft(true, "agent-a", sessionId);
  return (
    <div className="sender">
      <textarea aria-label="composer" />
    </div>
  );
}

function Switchable() {
  const [sessionId, setSessionId] = useState<string | undefined>(undefined);
  useChatInputDraft(true, "agent-a", sessionId);
  return (
    <>
      <button type="button" onClick={() => setSessionId("session-b")}>
        open-b
      </button>
      <button type="button" onClick={() => setSessionId(undefined)}>
        open-new
      </button>
      <button type="button" onClick={() => setSessionId("real-session")}>
        open-real
      </button>
      <div className="sender">
        <textarea aria-label="composer" />
      </div>
    </>
  );
}

function composer(): HTMLTextAreaElement {
  const textarea = screen.getByRole("textbox", { name: "composer" });
  if (!(textarea instanceof HTMLTextAreaElement)) {
    throw new Error("composer is not a textarea");
  }
  return textarea;
}

function typeIntoComposer(value: string) {
  const textarea = composer();
  textarea.value = value;
  textarea.selectionStart = value.length;
  textarea.selectionEnd = value.length;
  fireEvent.input(textarea);
  return textarea;
}

afterEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState({}, "", "/");
});

describe("useChatInputDraft (#8351)", () => {
  it("does not restore a legacy per-agent draft on a new chat", () => {
    const legacy = `${DRAFT_STORAGE_KEY_PREFIX}_agent-a`;
    localStorage.setItem(
      legacy,
      JSON.stringify({
        value: "stale legacy",
        selectionStart: 0,
        selectionEnd: 0,
      }),
    );
    render(<Harness />);
    expect(composer().value).toBe("");
    expect(localStorage.getItem(legacy)).toBeNull();
    expect(localStorage.getItem(getDraftStorageKey("agent-a"))).toBeNull();
  });

  it("does not restore a legacy per-agent draft into an existing session", () => {
    const legacy = `${DRAFT_STORAGE_KEY_PREFIX}_agent-a`;
    localStorage.setItem(
      legacy,
      JSON.stringify({
        value: "stale legacy",
        selectionStart: 0,
        selectionEnd: 0,
      }),
    );
    render(<Harness sessionId="session-a" />);
    expect(composer().value).toBe("");
    expect(
      localStorage.getItem(getDraftStorageKey("agent-a", "session-a")),
    ).toBeNull();
    expect(localStorage.getItem(legacy)).toBeNull();
  });

  it("keeps the follow-up when the blank route becomes a real session", () => {
    render(<Switchable />);
    const textarea = typeIntoComposer("follow up");
    act(() => {
      handoverDraftToSession("agent-a", "real-session");
    });
    fireEvent.click(screen.getByRole("button", { name: "open-real" }));
    expect(textarea.value).toBe("follow up");
    expect(
      localStorage.getItem(getDraftStorageKey("agent-a", "real-session")),
    ).toContain("follow up");
    expect(localStorage.getItem(getDraftStorageKey("agent-a"))).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "open-new" }));
    expect(textarea.value).toBe("");
    expect(
      localStorage.getItem(getDraftStorageKey("agent-a", "real-session")),
    ).toContain("follow up");
  });

  it("does not carry a blank-route draft into a different session", () => {
    render(<Switchable />);
    typeIntoComposer("only new");
    fireEvent.click(screen.getByRole("button", { name: "open-b" }));
    const textarea = composer();
    expect(textarea.value).toBe("");
    expect(
      localStorage.getItem(getDraftStorageKey("agent-a", "session-b")),
    ).toBeNull();
    expect(localStorage.getItem(getDraftStorageKey("agent-a"))).toContain(
      "only new",
    );
    fireEvent.click(screen.getByRole("button", { name: "open-new" }));
    expect(textarea.value).toBe("only new");
  });

  it("restores the same session after leaving and coming back (#4774)", () => {
    const view = render(<Harness sessionId="session-a" />);
    typeIntoComposer("keep me");
    view.unmount();
    render(<Harness sessionId="session-a" />);
    expect(composer().value).toBe("keep me");
  });

  it("shows session B's draft and never session A's", () => {
    localStorage.setItem(
      getDraftStorageKey("agent-a", "session-b"),
      JSON.stringify({
        value: "only B",
        selectionStart: 0,
        selectionEnd: 0,
      }),
    );
    render(<SessionSwitch />);
    typeIntoComposer("only A");
    fireEvent.click(screen.getByRole("button", { name: "open-b" }));
    expect(composer().value).toBe("only B");
    expect(
      localStorage.getItem(getDraftStorageKey("agent-a", "session-a")),
    ).toContain("only A");
  });

  it("restores a pre-creation composer after leaving and coming back (#4774)", () => {
    const view = render(<Harness />);
    typeIntoComposer("pending keep");
    view.unmount();
    render(<Harness />);
    expect(composer().value).toBe("pending keep");
  });

  it("does not restore the previous new chat when New Chat is opened from another page", () => {
    const view = render(<Harness />);
    typeIntoComposer("alpha");
    const firstKey = getDraftStorageKey("agent-a");
    expect(localStorage.getItem(firstKey)).toContain("alpha");
    view.unmount();
    sessionStorage.setItem("qwenpaw_pending_new_chat", "1");
    render(<Harness />);
    expect(composer().value).toBe("");
    expect(getDraftStorageKey("agent-a")).not.toBe(firstKey);
    expect(localStorage.getItem(firstKey)).toContain("alpha");
  });

  it("does not show one brand-new chat's text in the next new chat", () => {
    render(<Harness />);
    typeIntoComposer("alpha");
    const firstKey = getDraftStorageKey("agent-a");
    expect(localStorage.getItem(firstKey)).toContain("alpha");
    act(() => {
      window.dispatchEvent(new CustomEvent("qwenpaw:sidebar-new-chat"));
    });
    expect(composer().value).toBe("");
    expect(localStorage.getItem(firstKey)).toContain("alpha");
    const secondKey = getDraftStorageKey("agent-a");
    expect(secondKey).not.toBe(firstKey);
    typeIntoComposer("beta");
    expect(composer().value).toBe("beta");
    expect(localStorage.getItem(secondKey)).toContain("beta");
    expect(localStorage.getItem(firstKey)).toContain("alpha");
  });

  it("does not restore the shared per-agent pending slot into a new chat", () => {
    const shared = `${DRAFT_STORAGE_KEY_PREFIX}_agent-a__pending`;
    localStorage.setItem(
      shared,
      JSON.stringify({
        value: "from the other new chat",
        selectionStart: 0,
        selectionEnd: 0,
      }),
    );
    render(<Harness />);
    expect(composer().value).toBe("");
    expect(localStorage.getItem(shared)).toBeNull();
  });

  it("clears only the conversation that was sent", () => {
    localStorage.setItem(
      getDraftStorageKey("agent-a", "session-b"),
      JSON.stringify({
        value: "keep B",
        selectionStart: 0,
        selectionEnd: 0,
      }),
    );
    render(<Harness sessionId="session-a" />);
    typeIntoComposer("gone A");
    typeIntoComposer("");
    expect(
      localStorage.getItem(getDraftStorageKey("agent-a", "session-a")),
    ).toBeNull();
    expect(
      localStorage.getItem(getDraftStorageKey("agent-a", "session-b")),
    ).toContain("keep B");
  });

  it("does not leak a draft across agents", () => {
    const view = render(
      <AgentHarness agentId="agent-a" sessionId="session-a" />,
    );
    typeIntoComposer("secret-a");
    view.unmount();
    render(<AgentHarness agentId="agent-b" sessionId="session-a" />);
    expect(composer().value).toBe("");
    expect(
      localStorage.getItem(getDraftStorageKey("agent-a", "session-a")),
    ).toContain("secret-a");
    expect(
      localStorage.getItem(getDraftStorageKey("agent-b", "session-a")),
    ).toBeNull();
  });

  it("stores a desktop /console/chat/<id> draft on that session", () => {
    window.history.replaceState({}, "", "/console/chat/session-a");
    expect(getSessionIdFromPath(window.location.pathname)).toBeUndefined();
    expect(
      getSessionIdFromPath(stripRouterBasename(window.location.pathname)),
    ).toBe("session-a");
    render(
      <MemoryRouter
        basename="/console"
        initialEntries={["/console/chat/session-a"]}
      >
        <DesktopRouteHarness />
      </MemoryRouter>,
    );
    typeIntoComposer("desktop only");
    expect(
      localStorage.getItem(getDraftStorageKey("agent-a", "session-a")),
    ).toContain("desktop only");
    expect(
      Object.keys(localStorage).some((key) => key.endsWith("__pending")),
    ).toBe(false);
  });
});

describe("pending composer drafts", () => {
  type Files = Parameters<
    NonNullable<
      ReturnType<typeof useChatInputDraft>["draftEditorRef"]["current"]
    >["setFileList"]
  >[0];
  function setup() {
    let files: Files = [];
    const { result } = renderHook(() =>
      useChatInputDraft(true, "agent-a", "A"),
    );
    let value = "";
    let revision = 0;
    const edit = (text: string) => {
      value = text;
      revision++;
      result.current.onDraftChange(text);
    };
    const editor = {
      getContent: () => value,
      setContent: (text: string) => {
        value = text;
        revision++;
      },
      getFileList: () => files,
      setFileList: (next: Files) => {
        files = next;
      },
      revision: () => revision,
      mentionsRevision: () => 0,
      resetPrompt: () => {},
    };
    result.current.draftEditorRef.current = editor;
    const submit = (sent: Files = []) =>
      result.current.beginPendingDraft(
        {
          originalContent: value,
          submitScope: result.current.getSubmitScope(),
          mentionsRevision: 0,
        },
        sent,
      )!;
    return {
      result,
      edit,
      editor,
      submit,
      key: getDraftStorageKey("agent-a", "A"),
    };
  }

  const failedFile = {
    uid: "error",
    name: "failed.txt",
    status: "error" as const,
  };
  const sentFile = {
    uid: "sent",
    name: "ok.txt",
    response: { url: "/ok.txt" },
  };
  it.each([false, true])(
    "restores around unchanged upload errors (mixed=%s)",
    (mixed) => {
      const { result, edit, editor, submit } = setup();
      const files = mixed ? [failedFile, sentFile] : [failedFile];
      editor.setFileList(files);
      edit("restore me");
      const pending = submit(mixed ? [sentFile] : []);
      expect(editor.getContent()).toBe("");
      expect(editor.getFileList()).toEqual([failedFile]);
      act(() => pending.rollback());
      expect(editor.getContent()).toBe("restore me");
      expect(editor.getFileList()).toEqual(files);
      expect(result.current.failures).toHaveLength(0);
    },
  );

  it.each([
    { change: "removed", files: [] },
    { change: "added", files: [failedFile, sentFile] },
    { change: "replaced", files: [{ ...failedFile, uid: "other" }] },
    {
      change: "retried",
      files: [{ ...failedFile, status: "uploading" as const }],
    },
  ])("protects attachments when an upload was $change", ({ files }) => {
    const { result, edit, editor, submit } = setup();
    editor.setFileList([failedFile]);
    edit("first");
    const pending = submit();
    editor.setFileList(files);
    act(() => pending.rollback());
    expect(editor.getContent()).toBe("");
    expect(editor.getFileList()).toEqual(files);
    expect(result.current.failures).toHaveLength(1);
    if (files.length)
      expect(result.current.restore(result.current.failures[0])).toBe(false);
  });

  it("discards only the confirmed failures and preserves newer drafts", () => {
    const { result, edit, editor, submit, key } = setup();
    edit("one");
    for (const next of ["two", "three"]) {
      const pending = submit();
      edit(next);
      act(() => pending.rollback());
    }
    const selection = result.current.failures;
    expect(selection).toHaveLength(2);
    const later = submit();
    edit("four");
    act(() => later.rollback());
    const pending = submit();
    edit("keep");
    act(() => result.current.dismiss(selection));
    expect(result.current.failures.map((draft) => draft.value)).toEqual([
      "three",
    ]);
    expect(result.current.hasPendingDraft()).toBe(true);
    expect(editor.getContent()).toBe("keep");
    expect(localStorage.getItem(key)).toContain("keep");
    act(() => pending.rollback());
    expect(result.current.failures.map((draft) => draft.value)).toEqual([
      "three",
      "four",
    ]);
  });

  it("keeps blank attachments across visits and handover but releases rotated drafts", () => {
    const agent = "agent-a";
    const oldId = rotatePendingComposer(agent);
    const { result, rerender } = renderHook(
      (session: string) => useChatInputDraft(true, agent, session),
      { initialProps: "new" },
    );
    const files = [{ uid: "1", name: "draft.png" }];
    let visible = files;
    result.current.draftEditorRef.current = {
      getContent: () => "",
      setContent: () => {},
      getFileList: () => visible,
      setFileList: (next) => {
        visible = next;
      },
      revision: () => 0,
      mentionsRevision: () => 0,
      resetPrompt: () => {},
    };
    rerender("other");
    expect(visible).toEqual([]);
    rerender("new");
    expect(visible).toEqual(files);
    act(() => {
      rotatePendingComposer(agent);
    });
    expect(visible).toEqual([]);
    // Force the expired id back to prove its files were actually released.
    sessionStorage.setItem(
      "qwenpaw_chat_input_pending_composer_agent-a",
      oldId,
    );
    rerender("new");
    expect(visible).toEqual([]);
    visible = files;
    result.current.handoverComposerDraft(agent, "created");
    rerender("created");
    expect(visible).toEqual(files);
    rerender("new");
    expect(visible).toEqual([]);
    rerender("created");
    expect(visible).toEqual(files);
  });

  it.each([false, true])(
    "offers failed first sends only to the same agent's blank composer (dismiss=%s)",
    (discard) => {
      const { result, rerender } = renderHook(
        ({ agent, session }) => useChatInputDraft(true, agent, session),
        { initialProps: { agent: "agent-a", session: "new" } },
      );
      const from = getDraftStorageKey("agent-a");
      let text = "first";
      const files = [
        { uid: "1", name: "notes.txt", response: { url: "/notes.txt" } },
      ];
      let visible = files;
      result.current.draftEditorRef.current = {
        getContent: () => text,
        setContent: (next) => {
          text = next;
        },
        getFileList: () => visible,
        setFileList: (next) => {
          visible = next as typeof files;
        },
        revision: () => 0,
        mentionsRevision: () => 0,
        resetPrompt: () => {},
      };
      result.current.onDraftChange(text);
      const pending = result.current.beginPendingDraft(
        {
          originalContent: text,
          mentionsRevision: 0,
          submitScope: result.current.getSubmitScope(),
        },
        files,
      )!;
      expect(text).toBe("");
      expect(visible).toHaveLength(0);
      rerender({ agent: "agent-a", session: "existing" });
      act(() => pending.rollback());
      expect(result.current.failures).toHaveLength(0);
      rerender({ agent: "agent-b", session: "new" });
      expect(result.current.failures).toHaveLength(0);
      act(() => {
        rotatePendingComposer("agent-a");
      });
      rerender({ agent: "agent-a", session: "new" });
      const target = getDraftStorageKey("agent-a");
      expect(target).not.toBe(from);
      expect(result.current.failures).toHaveLength(1);
      const failed = result.current.failures[0];
      expect(text).toBe("");
      expect(visible).toHaveLength(0);
      text = "keep this";
      result.current.onDraftChange(text);
      expect(result.current.restore(failed)).toBe(false);
      expect(localStorage.getItem(target)).toContain(text);
      text = "";
      result.current.onDraftChange(text);
      if (discard) {
        act(() => result.current.dismiss(failed));
        expect(localStorage.getItem(target)).toBeNull();
      } else {
        act(() => {
          expect(result.current.restore(failed)).toBe(true);
        });
        expect(text).toBe("first");
        expect(visible).toEqual(files);
        expect(localStorage.getItem(target)).toContain("first");
      }
      expect(localStorage.getItem(from)).toBeNull();
      expect(result.current.failures).toHaveLength(0);
    },
  );

  it("does not consume a failed draft while a later send awaits acceptance", () => {
    const { result, edit, editor, submit, key } = setup();
    edit("first");
    const first = submit();
    edit("second");
    act(() => first.rollback());
    const [draft] = result.current.failures;
    expect(editor.getContent()).toBe("second");
    expect(result.current.restore(draft)).toBe(false);
    const second = submit();
    expect(result.current.restore(draft)).toBe(false);
    expect(localStorage.getItem(key)).toContain("second");
    act(() => second.accept());
    expect(localStorage.getItem(key)).toBeNull();
    expect(result.current.failures).toHaveLength(1);
    act(() => {
      expect(result.current.restore(draft)).toBe(true);
    });
    expect(editor.getContent()).toBe("first");
    expect(localStorage.getItem(key)).toContain("first");
    expect(result.current.failures).toHaveLength(0);
  });

  it("preserves same-text edits and a different tab's write across late settlement", () => {
    const { result, edit, editor, submit, key } = setup();
    edit("repeat");
    const first = submit();
    edit("repeat");
    act(() => first.accept());
    expect(localStorage.getItem(key)).toContain("repeat");
    const second = submit();
    localStorage.setItem(key, JSON.stringify({ value: "another tab" }));
    act(() => second.rollback());
    expect(editor.getContent()).toBe("");
    act(() => result.current.dismiss(result.current.failures[0]));
    expect(localStorage.getItem(key)).toContain("another tab");
  });
});
