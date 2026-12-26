import { createContext } from "react";

// Configuration stays mounted in the toolbar even when it is collapsed.
export const SettingsFeedbackTarget = createContext<
  | {
      target: HTMLElement | null;
      usageTarget?: HTMLElement | null;
      registerFeedback?(id: string, label: string): () => void;
      focusEditor(): void;
      focusTools(): void;
    }
  | undefined
>(undefined);
