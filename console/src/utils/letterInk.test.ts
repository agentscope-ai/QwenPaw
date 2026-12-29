import { it, expect } from "vitest";
import { letterInk } from "./controlAccent";
import { getChannelLetterColor } from "../pages/Control/Channels/components/channelIcons";
import { getProviderLetterColor } from "../pages/Settings/Models/components/providerLetterIcon";

it("keeps letter fallbacks readable across channel and provider palettes", () => {
  for (const palette of [getChannelLetterColor, getProviderLetterColor]) {
    for (const id of [
      "console",
      "openai",
      "discord",
      "nova",
      "atlas",
      ...Array.from({ length: 64 }, (_, i) => "demo" + i),
    ]) {
      const bg = palette(id);
      expect(bg).toMatch(/^#[a-f0-9]{6}$/i);
      const values = bg
        .slice(1)
        .match(/../g)!
        .map((x) => parseInt(x, 16) / 255)
        .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
      const l =
        values[0] * 0.2126 + values[1] * 0.7152 + values[2] * 0.0722 + 0.05;
      expect(
        letterInk(bg) === "#fff" ? 1.05 / l : l / 0.05,
      ).toBeGreaterThanOrEqual(4.5);
    }
  }
});
