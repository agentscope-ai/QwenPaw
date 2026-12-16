import { createContext, type ReactNode } from "react";

/** The surrounding conversation step already owns the disclosure. */
export const ToolDetailContext = createContext(false);

/** Supplied only by the legacy page. Shared tool cards have SDK-free defaults. */
export const LegacyToolRenderers = createContext<{
  markdown(content: string, baseFontSize: number): ReactNode;
  file(name: string, url: string): ReactNode;
} | null>(null);
