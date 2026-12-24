import { fireEvent, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { getDraftStorageKey, useChatInputDraft } from "./chatInputDraft";

const AGENT = "agent-a";
const CHAT = "chat-a";

function textarea(): HTMLTextAreaElement {
  return document.querySelector(
    '[class*="sender"] textarea',
  ) as HTMLTextAreaElement;
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  document.body.innerHTML = '<div class="sender"><textarea></textarea></div>';
});

describe("chat.meta prefill", () => {
  it("seeds an empty composer once", async () => {
    renderHook(() => useChatInputDraft(true, AGENT, CHAT, "platform prompt"));
    await waitFor(() => expect(textarea().value).toBe("platform prompt"));
    expect(localStorage.getItem(getDraftStorageKey(AGENT, CHAT))).toContain(
      "platform prompt",
    );
  });

  it("does not overwrite an existing draft", async () => {
    localStorage.setItem(
      getDraftStorageKey(AGENT, CHAT),
      JSON.stringify({
        value: "previous edit",
        selectionStart: 13,
        selectionEnd: 13,
      }),
    );
    renderHook(() => useChatInputDraft(true, AGENT, CHAT, "platform prompt"));
    await waitFor(() => expect(textarea().value).toBe("previous edit"));
  });

  it("does not replace text the user typed before a slow prefill arrives", async () => {
    const { rerender } = renderHook(
      ({ text }: { text?: string }) =>
        useChatInputDraft(true, AGENT, CHAT, text),
      { initialProps: {} as { text?: string } },
    );
    fireEvent.input(textarea(), { target: { value: "new edit" } });
    rerender({ text: "platform prompt" });
    await waitFor(() => expect(textarea().value).toBe("new edit"));
  });

  it("uses the target session draft when switching sessions", async () => {
    const { rerender } = renderHook(
      ({ session, text }: { session: string; text?: string }) =>
        useChatInputDraft(true, AGENT, session, text),
      {
        initialProps: { session: "chat-a" } as {
          session: string;
          text?: string;
        },
      },
    );
    fireEvent.input(textarea(), { target: { value: "draft A" } });
    rerender({ session: "chat-b", text: "platform prompt" });
    await waitFor(() => expect(textarea().value).toBe("platform prompt"));
    rerender({ session: "chat-a" });
    await waitFor(() => expect(textarea().value).toBe("draft A"));
    rerender({ session: "chat-b", text: "platform prompt" });
    await waitFor(() => expect(textarea().value).toBe("platform prompt"));
  });

  it("does not replay the prefill after the composer is cleared", async () => {
    const first = renderHook(() =>
      useChatInputDraft(true, AGENT, CHAT, "platform prompt"),
    );
    await waitFor(() => expect(textarea().value).toBe("platform prompt"));
    fireEvent.input(textarea(), { target: { value: "" } });
    first.unmount();
    document.body.innerHTML = '<div class="sender"><textarea></textarea></div>';
    renderHook(() => useChatInputDraft(true, AGENT, CHAT, "platform prompt"));
    await waitFor(() => expect(textarea().value).toBe(""));
  });
});
