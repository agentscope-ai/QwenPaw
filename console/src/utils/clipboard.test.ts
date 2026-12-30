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

  it.each(["write", "copy", "cut"])(
    "does not fall back over a newer %s",
    async (action) => {
      let deny!: () => void;
      writeText.mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            deny = () => reject(new Error("denied"));
          }),
      );
      const old = copyText("old");
      if (action === "write") await copyText("new");
      else document.dispatchEvent(new Event(action));
      deny();
      await expect(old).rejects.toThrow("denied");
      expect(execCommand).not.toHaveBeenCalled();
    },
  );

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

  it.each([true, false])(
    "restores focus after a denied clipboard write (fallback succeeds: %s)",
    async (copied) => {
      const button = document.createElement("button");
      document.body.appendChild(button);
      try {
        button.focus();
        writeText.mockRejectedValue(
          new DOMException("Denied", "NotAllowedError"),
        );
        execCommand.mockReturnValue(copied);

        const result = copyText("fallback content");
        if (copied) {
          await expect(result).resolves.toBeUndefined();
        } else {
          await expect(result).rejects.toThrow("Failed to copy text");
        }

        expect(writeText).toHaveBeenCalledWith("fallback content");
        expect(execCommand).toHaveBeenCalledWith("copy");
        expect(document.querySelector("textarea")).toBeNull();
        expect(document.activeElement).toBe(button);
      } finally {
        button.remove();
      }
    },
  );
});
