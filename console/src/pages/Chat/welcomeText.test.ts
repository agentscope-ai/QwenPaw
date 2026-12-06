import { describe, expect, it } from "vitest";
import { DEFAULT_WELCOME_APPEARANCE } from "@/api/modules/welcomeAppearance";
import { resolveWelcomeText } from "./welcomeText";

const defaults = {
  greeting: "Localized greeting",
  description: "Localized description",
};
const custom = { greeting: "My greeting", description: "My description" };

describe("resolveWelcomeText", () => {
  it("uses the localized default for each unset field", () => {
    expect(resolveWelcomeText(defaults, DEFAULT_WELCOME_APPEARANCE)).toEqual(
      defaults,
    );
    expect(
      resolveWelcomeText(defaults, {
        greeting: custom.greeting,
        description: null,
      }),
    ).toEqual({
      greeting: custom.greeting,
      description: defaults.description,
    });
  });

  it("honors defined plugin overrides even when intentionally empty", () => {
    expect(
      resolveWelcomeText(defaults, custom, { greeting: "Plugin greeting" }),
    ).toEqual({
      greeting: "Plugin greeting",
      description: custom.description,
    });
    expect(
      resolveWelcomeText(defaults, custom, { greeting: "", description: null }),
    ).toEqual({
      greeting: "",
      description: null,
    });
  });
});
