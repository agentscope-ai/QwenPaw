import { request } from "../request";

export type WelcomeSize = "small" | "medium" | "large";

export interface WelcomeLayout {
  show_avatar: boolean;
  avatar_size: WelcomeSize;
  alignment: "center" | "left";
  stacking: "above" | "beside";
  greeting_size: WelcomeSize;
  spacing: "compact" | "comfortable" | "spacious";
}

export const DEFAULT_WELCOME_LAYOUT: WelcomeLayout = {
  show_avatar: true,
  avatar_size: "medium",
  alignment: "center",
  stacking: "above",
  greeting_size: "medium",
  spacing: "comfortable",
};

export const WELCOME_BACKGROUND_STYLES = ["plain", "tint", "gradient"] as const;
export type WelcomeBackgroundStyle = (typeof WELCOME_BACKGROUND_STYLES)[number];
export type WelcomeBackgroundColor = `#${string}`;
export type WelcomeBackgroundValue =
  | WelcomeBackgroundStyle
  | WelcomeBackgroundColor;
export type WelcomeBackground = Record<
  "light" | "dark",
  WelcomeBackgroundValue
>;

export function isWelcomeBackgroundColor(
  value: string,
): value is WelcomeBackgroundColor {
  return /^#[0-9a-f]{6}$/i.test(value);
}
export const DEFAULT_WELCOME_BACKGROUND: WelcomeBackground = {
  light: "plain",
  dark: "plain",
};

export interface WelcomeAppearance {
  greeting: string | null;
  description: string | null;
  prompts: string[] | null;
  layout: WelcomeLayout | null;
  background: WelcomeBackground | null;
}

export const DEFAULT_WELCOME_APPEARANCE: WelcomeAppearance = {
  greeting: null,
  description: null,
  prompts: null,
  layout: null,
  background: null,
};

const path = "/profile/welcome-appearance";

export const welcomeAppearanceApi = {
  get: (signal?: AbortSignal) => request<WelcomeAppearance>(path, { signal }),
  put: (appearance: WelcomeAppearance) =>
    request<WelcomeAppearance>(path, {
      method: "PUT",
      body: JSON.stringify(appearance),
    }),
};
