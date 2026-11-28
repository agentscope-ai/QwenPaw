import { request } from "../request";

export interface WelcomeAppearance {
  greeting: string | null;
  description: string | null;
  prompts: string[] | null;
}

export const DEFAULT_WELCOME_APPEARANCE: WelcomeAppearance = {
  greeting: null,
  description: null,
  prompts: null,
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
