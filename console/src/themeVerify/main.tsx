/**
 * themeVerify/main.tsx — browser harness for the semantic colour roles.
 *
 * The unit suite can only read the stylesheet text that an override produces.
 * This page mounts a real component tree, applies overrides through the public
 * registry path, and lets a browser read the *computed* colours back, which is
 * the only thing a user actually sees.
 *
 * Driven by `scripts/verify_theme_tokens.py`; not part of the app bundle.
 */
import { createRoot } from "react-dom/client";
import { i18nReady } from "../i18n";
import "../styles/tokens.css";
import { installThemeTokenSync } from "../plugins/themeTokens";
import { installHostExternals } from "../plugins/hostExternals";
import { installHostSdk } from "../plugins/hostSdk/install";
import { chatExtensions } from "../plugins/registry/chatExtensions";
import { fetchFrontendPlugins } from "../plugins/usePluginLoader";
import BackendLoadingPage from "../tauri/BackendLoadingPage";

interface ProbeToken {
  light: string;
  dark: string;
}

interface ThemeProbe {
  /** Registers through the public SDK, exactly as a plugin would. */
  override: (pluginId: string, tokens: Record<string, ProbeToken>) => void;
  /** Public API path, used to prove the SDK gate rejects undeclared plugins. */
  overrideRaw: (
    pluginId: string,
    tokens: Record<string, ProbeToken>,
  ) => unknown;
  /** Disposes the handle the public API returned. */
  dispose: (pluginId: string) => void;
  setScheme: (scheme: "light" | "dark") => void;
  /** Stands in for App.tsx writing the user preset inline on <html>. */
  setPreset: (values: Record<string, string>) => void;
  snapshotKeys: () => string[];
  /** Reads computed colours for one selector, in the current scheme. */
  read: (selector: string) => Record<string, string>;
}

/** One swatch per representative role, so a browser can read it back. */
const SWATCH_TOKENS = [
  "bg",
  "surface",
  "border",
  "text",
  "accent",
  "error-text",
  "success-bg",
  "warning-border",
  "info-text",
  "focus-ring",
  "scrollbar-thumb",
  "scrollbar-thumb-hover",
  "fill",
  "fill-subtle",
  "fill-faint",
  "fill-strong",
];

function readComputed(selector: string): Record<string, string> {
  const element = document.querySelector(selector);
  if (!element) return { missing: selector };
  const style = window.getComputedStyle(element);
  return {
    backgroundColor: style.backgroundColor,
    color: style.color,
    borderTopColor: style.borderTopColor,
    borderTopLeftRadius: style.borderTopLeftRadius,
    boxShadow: style.boxShadow,
    outlineWidth: style.outlineWidth,
    outlineOffset: style.outlineOffset,
  };
}

/**
 * Answer the plugin list with the same shape the backend sends, so the probe's
 * declarations arrive through the real manifest → list → registry path instead
 * of being written into the registry by hand.
 *
 * `probe-raw` is deliberately left out: it exists to prove an undeclared plugin
 * is refused.
 */
async function installProbeCatalog(): Promise<void> {
  const original = window.fetch;
  window.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    // Match only the list endpoint. `/frontend_plugin/<id>/files/...` also
    // contains the substring, and answering an entry fetch with JSON would make
    // this probe lie about any future path that loads plugins.
    if (String(input).endsWith("/frontend_plugin")) {
      return Promise.resolve(
        new Response(
          JSON.stringify(
            [
              {
                id: "probe",
                sdk_version: "1.3.0",
                sdk_capabilities: ["themeTokens", "themeShapeTokens"],
              },
              {
                id: "p-lower",
                sdk_version: "1.3.0",
                sdk_capabilities: ["themeTokens", "themeShapeTokens"],
              },
              {
                id: "p-upper",
                sdk_version: "1.3.0",
                sdk_capabilities: ["themeTokens", "themeShapeTokens"],
              },
              {
                id: "probe-legacy",
                sdk_version: "1.2.0",
                sdk_capabilities: ["themeTokens"],
              },
            ].map(({ id, sdk_version, sdk_capabilities }) => ({
              id,
              name: id,
              plugin_type: "app",
              frontend_entry: "dist/index.js",
              sdk_version,
              sdk_capabilities,
            })),
          ),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    }
    return original(input, init);
  }) as typeof window.fetch;
  await fetchFrontendPlugins();
}

async function bootstrap(): Promise<void> {
  await i18nReady;
  installHostExternals();
  installHostSdk();
  installThemeTokenSync();
  await installProbeCatalog();

  const root = document.getElementById("root");
  if (!root) throw new Error("theme-verify: missing #root");

  createRoot(root).render(
    <BackendLoadingPage
      status="error"
      elapsed={5}
      totalSec={30}
      errorMessage="probe error"
      onRetry={() => {}}
      showRetry
    />,
  );
  // A plain text node that consumes the same tokens the error card uses.
  const marker = document.createElement("div");
  marker.id = "probe-text";
  marker.style.color = "var(--app-text-secondary)";
  marker.style.borderLeft = "2px solid var(--app-border-strong)";
  marker.textContent = "probe";
  document.body.appendChild(marker);

  // One element per role, each consuming its own custom property, so the
  // computed value proves the override reached a real consumer.
  for (const token of SWATCH_TOKENS) {
    const swatch = document.createElement("div");
    swatch.id = `probe-role-${token}`;
    swatch.style.backgroundColor = `var(--app-${token})`;
    swatch.textContent = token;
    document.body.appendChild(swatch);
  }

  // Shape / depth / focus roles feed properties other than a background, so
  // each gets an element that consumes its token through the property it
  // actually controls.
  const addStyleProbe = (id: string, styles: Record<string, string>) => {
    const element = document.createElement("div");
    element.id = id;
    element.textContent = id;
    for (const [property, value] of Object.entries(styles)) {
      (element.style as unknown as Record<string, string>)[property] = value;
    }
    document.body.appendChild(element);
  };
  addStyleProbe("probe-role-radius", {
    borderRadius: "var(--app-radius)",
  });
  addStyleProbe("probe-role-radius-card", {
    borderRadius: "var(--app-radius-card)",
  });
  addStyleProbe("probe-role-radius-panel", {
    borderRadius: "var(--app-radius-panel)",
  });
  addStyleProbe("probe-role-focus-ring-width", {
    outlineStyle: "solid",
    outlineWidth: "var(--app-focus-ring-width)",
  });
  addStyleProbe("probe-role-focus-ring-offset", {
    outlineStyle: "solid",
    outlineWidth: "2px",
    outlineOffset: "var(--app-focus-ring-offset)",
  });
  addStyleProbe("probe-role-shadow-sm", {
    boxShadow: "var(--app-shadow-sm)",
  });
  addStyleProbe("probe-role-shadow-md", {
    boxShadow: "var(--app-shadow-md)",
  });
  addStyleProbe("probe-role-shadow-panel", {
    boxShadow: "var(--app-shadow-panel)",
  });

  const handles = new Map<string, { dispose: () => void }>();

  const probe: ThemeProbe = {
    override(pluginId, tokens) {
      // The probe's declarations came in with the mocked plugin list, so this
      // goes through the same gate a real plugin does.
      handles.get(pluginId)?.dispose();
      handles.set(
        pluginId,
        window.QwenPaw.chat!.theme.overrideTokens(
          pluginId,
          tokens as never,
        ) as {
          dispose: () => void;
        },
      );
    },
    dispose(pluginId) {
      handles.get(pluginId)?.dispose();
      handles.delete(pluginId);
    },
    overrideRaw(pluginId, tokens) {
      return window.QwenPaw.chat!.theme.overrideTokens(
        pluginId,
        tokens as never,
      );
    },
    setScheme(scheme) {
      document.documentElement.classList.toggle("dark-mode", scheme === "dark");
    },
    setPreset(values) {
      for (const [name, value] of Object.entries(values)) {
        if (value === "") {
          document.documentElement.style.removeProperty(name);
        } else {
          document.documentElement.style.setProperty(name, value);
        }
      }
    },
    snapshotKeys() {
      return Object.keys(chatExtensions.getThemeTokenSnapshot());
    },
    read: readComputed,
  };

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  (window as any).__themeProbe = probe;
  document.documentElement.dataset.probeReady = "1";
}

void bootstrap();
