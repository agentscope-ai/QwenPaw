import { createContext } from "react";

export interface MessageWindowState {
  heights: Map<string, Map<string, number>>;
}

export const MessageWindowStateContext =
  createContext<MessageWindowState | null>(null);

export function createMessageWindowState(): MessageWindowState {
  return { heights: new Map() };
}
