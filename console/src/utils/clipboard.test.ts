import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { copyText } from "./clipboard";

describe("copyText", () => {
  const originalClipboard = navigator.clipboard;
  const originalIsSecureContext = window.isSecureContext;
  const originalExecCommand = document.execCommand;
  const writeText = vi.fn();
  const execCommand = vi.fn();

  beforeEach(() => {
    writeText.mockReset().mockResolvedValue(undefined);
    execCommand.mockReset().mockReturnValue(true);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    Object.defineProperty(window, "isSecureContext", {
      configurable: true,
      value: true,
    });
    document.execCommand = execCommand;
  });

  afterEach(() => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: originalClipboard,
    });
    Object.defineProperty(window, "isSecureContext", {
      configurable: true,
      value: originalIsSecureContext,
    });
    document.execCommand = originalExecCommand;
  });

  it("uses clipboard API in a secure context", async () => {
    await copyText("hello output");

    expect(writeText).toHaveBeenCalledWith("hello output");
    expect(execCommand).not.toHaveBeenCalled();
  });

  it("falls back to execCommand when clipboard API is unavailable", async () => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: undefined,
    });

    await copyText("fallback content");

    expect(execCommand).toHaveBeenCalledWith("copy");
  });

  it("copies the full text via selection in a non-secure context", async () => {
    Object.defineProperty(window, "isSecureContext", {
      configurable: true,
      value: false,
    });
    const text = "第一行\nSecond line";
    execCommand.mockImplementation(() => {
      const textarea = document.querySelector("textarea")!;
      expect(document.activeElement).toBe(textarea);
      expect(textarea.readOnly).toBe(true);
      expect(textarea.value).toBe(text);
      expect(textarea.selectionStart).toBe(0);
      expect(textarea.selectionEnd).toBe(text.length);
      return true;
    });

    await copyText(text);

    expect(writeText).not.toHaveBeenCalled();
    expect(execCommand).toHaveBeenCalledWith("copy");
    expect(document.querySelector("textarea")).toBeNull();
  });

  it("falls back to execCommand when clipboard writing is denied", async () => {
    writeText.mockRejectedValue(new DOMException("Denied", "NotAllowedError"));

    await expect(copyText("fallback content")).resolves.toBeUndefined();

    expect(writeText).toHaveBeenCalledWith("fallback content");
    expect(execCommand).toHaveBeenCalledWith("copy");
  });

  it("reports failure and cleans up when neither method can copy", async () => {
    writeText.mockRejectedValue(new DOMException("Denied", "NotAllowedError"));
    execCommand.mockReturnValue(false);

    await expect(copyText("blocked")).rejects.toThrow("Failed to copy text");

    expect(execCommand).toHaveBeenCalledWith("copy");
    expect(document.querySelector("textarea")).toBeNull();
  });
});
