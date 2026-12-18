let pending: Promise<void> | undefined;

function isHostPluginApiReady(): boolean {
  if (typeof window === "undefined") return true;
  const ns = window.QwenPaw;
  return Boolean(
    ns?.registerRoutes &&
      ns.host?.React &&
      ns.host?.getApiUrl &&
      ns.host?.fetch &&
      ns.chat,
  );
}

/**
 * Ensure `window.QwenPaw` host externals and Host SDK are installed before
 * evaluating any external plugin or PawApp bundle.
 */
export function ensureHostPluginApi(): Promise<void> {
  if (isHostPluginApiReady()) return Promise.resolve();
  pending ??= Promise.all([
    import("./hostExternals"),
    import("./hostSdk/install"),
  ])
    .then(([{ installHostExternals }, { installHostSdk }]) => {
      installHostExternals();
      installHostSdk();
    })
    .finally(() => {
      pending = undefined;
    });
  return pending;
}
