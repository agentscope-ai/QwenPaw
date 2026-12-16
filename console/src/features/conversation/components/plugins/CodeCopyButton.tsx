import { Check, CircleAlert, Copy } from "lucide-react";
import { useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { copyText } from "../../../../utils/clipboard";

export function CodeCopyButton({ source }: { source: string }) {
  const { t } = useTranslation();
  const [result, setResult] = useState<"copy" | "copied" | "copyFailed">(
    "copy",
  );
  const request = useRef<AbortController>();
  const timer = useRef<number>();
  useLayoutEffect(() => {
    setResult("copy");
    return () => {
      request.current?.abort();
      request.current = undefined;
      window.clearTimeout(timer.current);
    };
  }, [source]);
  const copy = async () => {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setResult("copy");
    window.clearTimeout(timer.current);
    try {
      await copyText(source, {
        signal: controller.signal,
        onSuperseded: () => {
          controller.abort();
          request.current = undefined;
        },
      });
      if (controller.signal.aborted) return;
      setResult("copied");
      timer.current = window.setTimeout(() => setResult("copy"), 1200);
    } catch {
      if (controller === request.current) setResult("copyFailed");
    } finally {
      if (controller === request.current) request.current = undefined;
    }
  };
  const label = t(`common.${result}`);
  const Icon =
    result === "copied" ? Check : result === "copyFailed" ? CircleAlert : Copy;
  return (
    <button
      type="button"
      onClick={() => void copy()}
      title={label}
      aria-label={label}
      aria-live="polite"
    >
      <Icon
        aria-hidden="true"
        size={16}
        color={result === "copyFailed" ? "var(--app-error-text)" : undefined}
      />
    </button>
  );
}
