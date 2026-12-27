const PLUGIN_CHANGE_EVENT = "qwenpaw:plugins-changed";
const PLUGIN_CHANGE_CHANNEL = "qwenpaw:plugins-changed";
const PLUGIN_CHANGE_STORAGE_KEY = "qwenpaw:plugins-changed-at";

/** Details a tab can use to act on a change without guessing from a list. */
export interface PluginChangeDetail {
  /** The plugin whose state changed, when the caller knows it. */
  pluginId?: string;
  /**
   * Why the notice was emitted. A disable/uninstall is authoritative: the
   * loader can stop that plugin even if the catalog omits it because the
   * backend only lists executable plugins.
   */
  reason?: "enabled" | "disabled" | "installed" | "uninstalled" | "changed";
  /**
   * Local-only marker for an install/update notice: the caller that initiated
   * the change already reloads the frontend runtime, so the loader should not
   * start a second reload in this tab. It is stripped before cross-tab
   * delivery, where the receiving tab still has to reload the affected plugin.
   */
  localReloadHandled?: boolean;
}

let channel: BroadcastChannel | null = null;

function crossTabChannel(): BroadcastChannel | null {
  if (typeof BroadcastChannel === "undefined") {
    if (channel) {
      channel.close();
      channel = null;
    }
    return null;
  }
  if (channel) return channel;
  try {
    channel = new BroadcastChannel(PLUGIN_CHANGE_CHANNEL);
    // Node's BroadcastChannel keeps the event loop alive; browsers do not
    // expose unref. This is only relevant to unit tests that use the real
    // worker_threads implementation.
    (channel as BroadcastChannel & { unref?: () => void }).unref?.();
  } catch {
    channel = null;
  }
  return channel;
}

function broadcastToOtherTabs(detail: PluginChangeDetail): void {
  const tabChannel = crossTabChannel();
  if (tabChannel) {
    tabChannel.postMessage(detail);
    return;
  }
  try {
    localStorage.setItem(
      PLUGIN_CHANGE_STORAGE_KEY,
      JSON.stringify({
        detail,
        nonce: `${Date.now()}-${Math.random()}`,
      }),
    );
  } catch {
    // Storage can be unavailable in private modes; the local event still
    // reaches this tab, and there is no portable fallback left.
  }
}

export function notifyPluginChange(detail: PluginChangeDetail = {}): void {
  window.dispatchEvent(
    new CustomEvent<PluginChangeDetail>(PLUGIN_CHANGE_EVENT, { detail }),
  );
  const remoteDetail = { ...detail };
  delete remoteDetail.localReloadHandled;
  broadcastToOtherTabs(remoteDetail);
}

function readStorageChange(value: string | null): PluginChangeDetail {
  if (!value) return {};
  try {
    const parsed = JSON.parse(value) as {
      detail?: PluginChangeDetail;
    };
    return parsed?.detail ?? {};
  } catch {
    return {};
  }
}

export function subscribeToPluginChanges(
  listener: (detail: PluginChangeDetail) => void,
): () => void {
  const onLocal = (event: Event) => {
    const detail = (event as CustomEvent<PluginChangeDetail>).detail;
    listener(detail ?? {});
  };
  window.addEventListener(PLUGIN_CHANGE_EVENT, onLocal);

  const tabChannel = crossTabChannel();
  let onMessage: ((event: MessageEvent<PluginChangeDetail>) => void) | null =
    null;
  let onStorage: ((event: StorageEvent) => void) | null = null;

  if (tabChannel) {
    onMessage = (event) => listener(event.data ?? {});
    tabChannel.addEventListener("message", onMessage);
  } else {
    onStorage = (event) => {
      if (event.key === PLUGIN_CHANGE_STORAGE_KEY) {
        listener(readStorageChange(event.newValue));
      }
    };
    window.addEventListener("storage", onStorage);
  }

  return () => {
    window.removeEventListener(PLUGIN_CHANGE_EVENT, onLocal);
    if (tabChannel && onMessage) {
      tabChannel.removeEventListener("message", onMessage);
    }
    if (onStorage) {
      window.removeEventListener("storage", onStorage);
    }
  };
}
