import { useEffect, useRef, type HTMLAttributes } from "react";

// A completed touch can still generate a click after selection changes the row.
export function useRowPress(
  enabled: boolean,
  select: () => void,
): HTMLAttributes<HTMLDivElement> {
  const hold = useRef<{ timer: number; x: number; y: number } | null>(null);
  const suppress = useRef(false);
  const cancel = () => {
    if (hold.current) window.clearTimeout(hold.current.timer);
    hold.current = null;
  };
  useEffect(() => cancel, [enabled]);
  const abort = () => {
    if (hold.current) suppress.current = true;
    cancel();
  };
  return {
    onPointerDown: (e) => {
      cancel();
      suppress.current = false;
      if (
        !enabled ||
        e.pointerType === "mouse" ||
        !e.isPrimary ||
        e.button !== 0 ||
        !e.currentTarget.contains(e.target as Node) ||
        (e.target as Element).closest("label,input,[data-row-actions]")
      )
        return;
      const row = e.currentTarget;
      hold.current = {
        x: e.clientX,
        y: e.clientY,
        timer: window.setTimeout(() => {
          suppress.current = true;
          hold.current = null;
          select();
          requestAnimationFrame(
            () => row.querySelector("input")?.focus({ preventScroll: true }),
          );
        }, 460),
      };
    },
    onPointerMove: (e) => {
      const start = hold.current;
      if (start && Math.hypot(e.clientX - start.x, e.clientY - start.y) > 8)
        abort();
    },
    onPointerCancel: abort,
    onPointerLeave: abort,
    onPointerUp: cancel,
    onContextMenu: (e) => {
      if (enabled || suppress.current) e.preventDefault();
    },
    onClickCapture: (e) => {
      if (suppress.current && e.detail !== 0) {
        suppress.current = false;
        e.preventDefault();
        e.stopPropagation();
      }
    },
  };
}
