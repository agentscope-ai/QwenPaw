import { createContext, type ReactNode } from "react";
import type { OpenConversationFile } from "../../../../features/conversation/components/MessageContent";

/** The surrounding conversation step already owns the disclosure. */
export const ToolDetailContext = createContext(false);

export const ToolFilePreviewContext = createContext<
  OpenConversationFile | undefined
>(undefined);

/** Supplied only by the legacy page. Shared tool cards have SDK-free defaults. */
export const LegacyToolRenderers = createContext<{
  markdown(content: string, baseFontSize: number): ReactNode;
} | null>(null);
