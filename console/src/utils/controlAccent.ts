import { isSafeCssColor, toChatThemeHex } from "./chatThemeColor";

// Keep the user's hue. Only move opaque control colors towards black
// or white when the current brightness would obscure the thumb or icon.
export function controlAccent(accent: string | undefined, dark: boolean) {
  if (!accent || !isSafeCssColor(accent)) return;
  const hex = toChatThemeHex(accent, "");
  if (!hex) return;
  const rgb = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));

  function tone(limit: number) {
    // Each channel moves monotonically, including for grayscale accents.
    for (let step = 0; step <= 100; step++) {
      const channels = rgb.map((c) =>
        Math.round(c + (((dark ? 255 : 0) - c) * step) / 100),
      );
      const luminance = relativeLuminance(channels);
      if (dark ? luminance >= limit : luminance <= limit)
        return `rgb(${channels.join(", ")})`;
    }
  }

  // Leave headroom above 3:1 for tracks and 4.5:1 for smaller labels.
  return { fill: tone(dark ? 0.34 : 0.18), ink: tone(dark ? 0.46 : 0.13) };
}

function relativeLuminance(rgb: number[]) {
  return rgb.reduce((sum, channel, i) => {
    const n = channel / 255;
    const linear = n <= 0.04045 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4;
    return sum + linear * [0.2126, 0.7152, 0.0722][i];
  }, 0);
}

// Opaque #RRGGBB from the channel and provider palettes. Keep the original
// identity color and use whichever foreground has higher contrast.
export function letterInk(background: string) {
  const rgb = [1, 3, 5].map((i) => parseInt(background.slice(i, i + 2), 16));
  const l = relativeLuminance(rgb) + 0.05;
  return l / 0.05 > 1.05 / l ? "#000" : "#fff";
}
