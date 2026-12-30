import { describe, it, test, expect, vi } from "vitest";
import {
  extractCopyableText,
  extractTranscriptTurnId,
  extractUserMessageText,
  buildModelError,
  toStoredName,
  normalizeContentUrls,
  toDisplayUrl,
  getActiveSenderTextarea,
  getSenderTextareaFromTarget,
} from "./utils";
import type { CopyableResponse } from "./utils";
import { chatApi } from "../../api/modules/chat";

// toDisplayUrl depends on chatApi.filePreviewUrl, needs to be mocked
vi.mock("@/api/modules/chat", () => ({
  chatApi: {
    filePreviewUrl: vi.fn((p: string) => `http://localhost:8000${p}`),
  },
}));

// ---------------------------------------------------------------------------
// extractCopyableText
// ---------------------------------------------------------------------------
describe("extractCopyableText", () => {
  it("extracts string content from assistant role", () => {
    const response: CopyableResponse = {
      output: [
        { role: "user", content: "你好" },
        {
          role: "assistant",
          type: "message",
          content: "你好，有什么可以帮你？",
        },
      ],
    };
    expect(extractCopyableText(response)).toBe("你好，有什么可以帮你？");
  });

  it("extracts text from structured content array", () => {
    const response: CopyableResponse = {
      output: [
        {
          role: "assistant",
          type: "message",
          content: [
            { type: "text", text: "第一段" },
            { type: "text", text: "第二段" },
          ],
        },
      ],
    };
    expect(extractCopyableText(response)).toBe("第一段\n\n第二段");
  });

  it("extracts refusal type content", () => {
    const response: CopyableResponse = {
      output: [
        {
          role: "assistant",
          type: "message",
          content: [{ type: "refusal", refusal: "无法回答此问题" }],
        },
      ],
    };
    expect(extractCopyableText(response)).toBe("无法回答此问题");
  });

  it("returns empty text when no assistant message is present", () => {
    const response: CopyableResponse = {
      output: [{ role: "user", content: "仅用户消息" }],
    };
    expect(extractCopyableText(response)).toBe("");
  });

  it("returns empty text when output is empty", () => {
    const response: CopyableResponse = { output: [] };
    expect(extractCopyableText(response)).toBe("");
  });

  it("does not throw when output is undefined", () => {
    expect(() => extractCopyableText({})).not.toThrow();
  });

  it("merges multiple assistant messages with double newlines", () => {
    const response: CopyableResponse = {
      output: [
        { role: "assistant", type: "message", content: "第一句" },
        { role: "assistant", type: "message", content: "第二句" },
      ],
    };
    expect(extractCopyableText(response)).toBe("第一句\n\n第二句");
  });

  it("copies only ordinary assistant messages, excluding reasoning and tools", () => {
    const response: CopyableResponse = {
      output: [
        {
          role: "assistant",
          type: "reasoning",
          content: [{ type: "text", text: "内部推理" }],
        },
        {
          role: "assistant",
          type: "tool_call_output",
          content: [{ type: "text", text: "工具结果" }],
        },
        {
          role: "assistant",
          type: "message",
          content: [{ type: "text", text: "最终回答" }],
        },
        {
          role: "assistant",
          type: "thinking",
          content: "另一种 thinking 格式",
        },
      ],
    };

    expect(extractCopyableText(response)).toBe("最终回答");
  });

  it("does not serialize a reasoning-only response as a fallback", () => {
    const response: CopyableResponse = {
      output: [
        {
          role: "assistant",
          type: "reasoning",
          content: [{ type: "text", text: "不应复制" }],
        },
      ],
    };

    expect(extractCopyableText(response)).toBe("");
  });

  it("does not copy an untyped assistant item", () => {
    const response: CopyableResponse = {
      output: [{ role: "assistant", content: "无法确认其消息类型" }],
    };

    expect(extractCopyableText(response)).toBe("");
  });
});

describe("extractTranscriptTurnId", () => {
  it("reads the turn from a historical response id", () => {
    expect(extractTranscriptTurnId({ id: "history-response:turn-2" })).toBe(
      "turn-2",
    );
  });

  it("falls back to transcript position metadata", () => {
    expect(
      extractTranscriptTurnId({
        output: [
          {
            metadata: {
              qwenpaw_transcript_position: { turn_id: "turn-3" },
            },
          },
        ],
      }),
    ).toBe("turn-3");
  });
});

// ---------------------------------------------------------------------------
// extractUserMessageText
// ---------------------------------------------------------------------------
describe("extractUserMessageText", () => {
  it("returns string content directly", () => {
    expect(extractUserMessageText({ content: "你好" })).toBe("你好");
  });

  it("extracts text type items from array content and joins with newlines", () => {
    const msg = {
      content: [
        { type: "text", text: "你好" },
        { type: "image_url", image_url: "http://..." },
        { type: "text", text: "世界" },
      ],
    };
    expect(extractUserMessageText(msg)).toBe("你好\n世界");
  });

  it("returns empty string for non-string non-array content", () => {
    expect(extractUserMessageText({ content: null })).toBe("");
    expect(extractUserMessageText({ content: 123 })).toBe("");
  });
});

describe("getActiveSenderTextarea", () => {
  it("prefers the textarea in the focused sender", () => {
    document.body.innerHTML = `
      <div class="sender-one"><textarea id="first"></textarea></div>
      <div class="sender-two"><textarea id="second"></textarea></div>
    `;
    const second = document.querySelector("#second") as HTMLTextAreaElement;
    second.focus();

    expect(getActiveSenderTextarea()).toBe(second);
    document.body.innerHTML = "";
  });
});

describe("getSenderTextareaFromTarget", () => {
  it("resolves the hidden textarea from the rich sender editor", () => {
    document.body.innerHTML = `
      <div class="qwenpaw-sender">
        <div id="editor" contenteditable="true"></div>
        <textarea id="bridge"></textarea>
      </div>
    `;
    const editor = document.querySelector("#editor");
    const textarea = document.querySelector("#bridge");

    expect(getSenderTextareaFromTarget(editor)).toBe(textarea);
    document.body.innerHTML = "";
  });

  it("resolves the hidden textarea from a rich-editor Enter event", () => {
    document.body.innerHTML = `
      <div class="qwenpaw-sender">
        <div id="editor" contenteditable="true"></div>
        <textarea id="bridge">queued message</textarea>
      </div>
    `;
    const editor = document.querySelector("#editor") as HTMLElement;
    const textarea = document.querySelector("#bridge");
    let resolved: HTMLTextAreaElement | null = null;
    const handleKeyDown = (event: KeyboardEvent) => {
      resolved = getSenderTextareaFromTarget(event.target);
    };
    document.addEventListener("keydown", handleKeyDown, true);

    editor.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "Enter",
        bubbles: true,
        cancelable: true,
      }),
    );

    expect(resolved).toBe(textarea);
    document.removeEventListener("keydown", handleKeyDown, true);
    document.body.innerHTML = "";
  });

  it("rejects contenteditable elements outside a sender", () => {
    document.body.innerHTML = `<div id="editor" contenteditable="true"></div>`;

    expect(
      getSenderTextareaFromTarget(document.querySelector("#editor")),
    ).toBeNull();
    document.body.innerHTML = "";
  });
});

// ---------------------------------------------------------------------------
// buildModelError
// ---------------------------------------------------------------------------
describe("buildModelError", () => {
  it("returns 400 status code", () => {
    const response = buildModelError();
    expect(response.status).toBe(400);
  });

  it("response body contains error and message fields", async () => {
    const response = buildModelError();
    const body = await response.json();
    expect(body).toHaveProperty("error");
    expect(body).toHaveProperty("message");
  });

  it("Content-Type is application/json", () => {
    const response = buildModelError();
    expect(response.headers.get("Content-Type")).toBe("application/json");
  });
});

// ---------------------------------------------------------------------------
// toStoredName
// ---------------------------------------------------------------------------
describe("toStoredName", () => {
  test.each([
    [
      "extracts path after /files/preview/",
      "http://host/files/preview/uploads/img.png",
      "/uploads/img.png",
    ],
    [
      "strips query parameters",
      "http://host/files/preview/img.png?token=abc",
      "/img.png",
    ],
    [
      "strips hash fragment",
      "http://host/files/preview/img.png#section",
      "/img.png",
    ],
    [
      "returns input as-is when marker is absent",
      "/local/path/file.txt",
      "/local/path/file.txt",
    ],
    [
      "correctly decodes URL-encoded path",
      "http://host/files/preview/%E4%B8%AD%E6%96%87.txt",
      "/中文.txt",
    ],
  ])("%s", (_: string, input: string, expected: string) => {
    expect(toStoredName(input)).toBe(expected);
  });
});

// ---------------------------------------------------------------------------
// normalizeContentUrls
// ---------------------------------------------------------------------------
describe("normalizeContentUrls", () => {
  it("converts image_url for image type", () => {
    const part = {
      type: "image",
      image_url: "http://host/files/preview/img.png",
    };
    const result = normalizeContentUrls(part);
    expect(result.image_url).toBe("/img.png");
  });

  it("converts file_url for file type", () => {
    const part = {
      type: "file",
      file_url: "http://host/files/preview/doc.pdf",
    };
    const result = normalizeContentUrls(part);
    expect(result.file_url).toBe("/doc.pdf");
  });

  it("converts data for audio type", () => {
    const part = { type: "audio", data: "http://host/files/preview/audio.mp3" };
    const result = normalizeContentUrls(part);
    expect(result.data).toBe("/audio.mp3");
  });

  it("does not affect text type", () => {
    const part = { type: "text", text: "hello" };
    expect(normalizeContentUrls(part)).toEqual(part);
  });

  it("does not mutate the original object (shallow copy)", () => {
    const part = {
      type: "image",
      image_url: "http://host/files/preview/img.png",
    };
    normalizeContentUrls(part);
    expect(part.image_url).toBe("http://host/files/preview/img.png");
  });
});

// ---------------------------------------------------------------------------
// toDisplayUrl
// ---------------------------------------------------------------------------
describe("toDisplayUrl", () => {
  it("returns http URL as-is", () => {
    expect(toDisplayUrl("http://cdn.com/img.png")).toBe(
      "http://cdn.com/img.png",
    );
  });

  it("returns https URL as-is", () => {
    expect(toDisplayUrl("https://cdn.com/file")).toBe("https://cdn.com/file");
  });

  it("returns empty string for undefined", () => {
    expect(toDisplayUrl(undefined)).toBe("");
  });

  it("returns empty string for empty string", () => {
    expect(toDisplayUrl("")).toBe("");
  });

  it("calls chatApi.filePreviewUrl for relative paths", () => {
    expect(toDisplayUrl("/uploads/img.png")).toBe(
      "http://localhost:8000/uploads/img.png",
    );
  });

  it("strips file:// prefix then resolves full URL", () => {
    expect(toDisplayUrl("file:///uploads/img.png")).toBe(
      "http://localhost:8000/uploads/img.png",
    );
  });

  it.each([
    ["file:///tmp/report.pdf#page=2", "/tmp/report.pdf"],
    ["file:///tmp/a%3Fb%23c.txt?download=1#page=2", "/tmp/a?b#c.txt"],
    ["file:///tmp/100%.txt?size=small", "/tmp/100%.txt"],
    ["/tmp/raw?#%20.txt", "/tmp/raw?#%20.txt"],
  ])("resolves only the file URI pathname for %s", (url, path) => {
    expect(toDisplayUrl(url)).toBe(`http://localhost:8000${path}`);
    expect(chatApi.filePreviewUrl).toHaveBeenCalledWith(path);
  });

  it("decodes a file:// URI exactly once before preview encoding", () => {
    expect(toDisplayUrl("file:///tmp/a%20b%2520.txt")).toBe(
      "http://localhost:8000/tmp/a b%20.txt",
    );
    expect(chatApi.filePreviewUrl).toHaveBeenCalledWith("/tmp/a b%20.txt");
  });

  it("does not decode literal percent escapes in a raw filesystem path", () => {
    expect(toDisplayUrl("/tmp/a%20b%2520.txt")).toBe(
      "http://localhost:8000/tmp/a%20b%2520.txt",
    );
    expect(chatApi.filePreviewUrl).toHaveBeenCalledWith("/tmp/a%20b%2520.txt");
  });

  it("passes data URLs through untouched (issue #7051)", () => {
    const dataUrl = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB";
    expect(toDisplayUrl(dataUrl)).toBe(dataUrl);
  });

  it("passes data URLs through without filePreviewUrl fallback", () => {
    const dataUrl = "data:image/png;base64,AAA=";
    expect(toDisplayUrl(dataUrl)).toBe(dataUrl);
    expect(toDisplayUrl(dataUrl)).not.toContain("/files/preview");
  });
});
