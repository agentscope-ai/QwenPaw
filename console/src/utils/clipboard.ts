import { supersedePendingCopy, watchPendingCopy } from "./pendingCopy";

/** Copy text to the clipboard, falling back to a DOM selection. */
export async function copyText(
  text: string,
  owner?: { signal: AbortSignal; onSuperseded: () => void },
): Promise<void> {
  if (owner?.signal.aborted) return;
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    let superseded = false;
    const release = watchPendingCopy(() => {
      superseded = true;
      owner?.onSuperseded();
    });
    owner?.signal.addEventListener("abort", release, { once: true });
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch (error) {
      // Do not retry an older denied write over a newer clipboard choice.
      // A removed action no longer owns focus or a fallback clipboard write.
      if (owner?.signal.aborted) return;
      if (superseded) throw error;
    } finally {
      owner?.signal.removeEventListener("abort", release);
      release();
    }
  } else {
    supersedePendingCopy();
  }

  const previousFocus = document.activeElement;
  const textarea = document.createElement("textarea");
  textarea.dataset.clipboardFallback = "";
  textarea.value = text;
  textarea.readOnly = true;
  textarea.style.position = "fixed";
  textarea.style.top = "0";
  textarea.style.left = "0";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);

  try {
    textarea.focus({ preventScroll: true });
    textarea.select();
    textarea.setSelectionRange(0, textarea.value.length);
    if (!document.execCommand?.("copy")) {
      throw new Error("Failed to copy text");
    }
  } finally {
    const shouldRestoreFocus = document.activeElement === textarea;
    textarea.remove();
    if (shouldRestoreFocus && previousFocus instanceof HTMLElement) {
      previousFocus.focus({ preventScroll: true });
    }
  }
}
