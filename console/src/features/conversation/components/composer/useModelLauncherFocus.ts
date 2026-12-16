import { useCallback, useContext, useLayoutEffect, useRef } from "react";

import { SettingsFeedbackTarget } from "./settingsFeedbackTarget";

/** Ant restores the original trigger unless a plugin replaced it while open. */
export function useModelLauncherFocus() {
  const host = useContext(SettingsFeedbackTarget);
  const frame = useRef<number>();
  useLayoutEffect(
    () => () => {
      if (frame.current !== undefined) cancelAnimationFrame(frame.current);
    },
    [],
  );
  const launcher = useRef<HTMLElement | null>(null);
  const bindLauncher = useCallback((node: HTMLElement | null) => {
    launcher.current = node;
  }, []);
  const restoreFocus = () => {
    // Wait for the closing dialog to release focus. Never override newer focus.
    if (frame.current !== undefined) cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => {
      frame.current = undefined;
      const root = launcher.current;
      if (document.activeElement !== document.body) return;
      const selector =
        ':is(button, a[href], [tabindex]):not(:disabled, [aria-disabled="true"], [tabindex="-1"])';
      const target = root?.matches(selector)
        ? root
        : root?.querySelector<HTMLElement>(selector);
      target?.focus({ preventScroll: true });
      // A resize can collapse the toolbar, or a plugin can hide the launcher.
      if (document.activeElement === document.body) host?.focusTools();
    });
  };
  return { bindLauncher, restoreFocus };
}
