import type { ReactNode } from "react";
import type { WelcomeAppearance } from "@/api/modules/welcomeAppearance";

export const DEFAULT_WELCOME_AVATAR = `${import.meta.env.BASE_URL}qwenpaw.png`;

interface LocalizedWelcomeText {
  greeting: string;
  description: string;
}

interface PluginWelcomeText {
  greeting?: ReactNode;
  description?: ReactNode;
}

export function resolveWelcomeText(
  defaults: LocalizedWelcomeText,
  appearance: Pick<WelcomeAppearance, "greeting" | "description">,
  plugin?: PluginWelcomeText,
) {
  return {
    greeting:
      plugin?.greeting !== undefined
        ? plugin.greeting
        : appearance.greeting ?? defaults.greeting,
    description:
      plugin?.description !== undefined
        ? plugin.description
        : appearance.description ?? defaults.description,
  };
}
