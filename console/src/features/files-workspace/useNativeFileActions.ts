import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { useAppMessage } from "../../hooks/useAppMessage";
import {
  isLaunchableFileError,
  revealLabelKey,
  runNativeFileAction,
  type NativeFileAction,
} from "../../utils/nativeWorkspaceFile";
import { isDesktopTauriRuntime } from "../../utils/openExternalLink";
import type { FileTarget } from "./types";

export interface NativeFileActions {
  openLabel: string;
  revealLabel: string;
  open: (target: FileTarget) => void;
  reveal: (target: FileTarget) => void;
}

/** Only live workspace files have a location the OS can open. */
export function supportsNativeFileActions(
  target: FileTarget | null | undefined,
): target is FileTarget {
  return target?.source === "workspace";
}

/**
 * "Open with default app" and "Reveal" actions for the desktop shell.
 * Returns null in a browser, where a server-side path means nothing.
 */
export function useNativeFileActions(
  chatId?: string,
  projectDirOverride?: string,
): NativeFileActions | null {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const available = isDesktopTauriRuntime();

  return useMemo(() => {
    if (!available) return null;
    const run = (action: NativeFileAction, target: FileTarget) => {
      const { path, root } = target;
      void runNativeFileAction(action, {
        path,
        root,
        chatId,
        projectDirOverride,
      }).catch((error: unknown) => {
        console.warn(`[files] Native ${action} failed`, error);
        if (isLaunchableFileError(error)) {
          message.warning(t("files.openLaunchableBlocked"));
        } else {
          message.error(
            t(action === "open" ? "files.openFailed" : "files.revealFailed"),
          );
        }
      });
    };
    return {
      openLabel: t("files.openWithDefaultApp"),
      revealLabel: t(revealLabelKey()),
      open: (target) => run("open", target),
      reveal: (target) => run("reveal", target),
    };
  }, [available, chatId, message, projectDirOverride, t]);
}
