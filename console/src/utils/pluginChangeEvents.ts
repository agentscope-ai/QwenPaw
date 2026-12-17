const PLUGIN_CHANGE_EVENT = "qwenpaw:plugins-changed";

export function notifyPluginChange(): void {
  window.dispatchEvent(new Event(PLUGIN_CHANGE_EVENT));
  // Other tabs re-read the catalog with their own credentials. A fresh
  // value triggers a storage event even for changes in the same millisecond.
  try {
    localStorage.setItem(PLUGIN_CHANGE_EVENT, String(Math.random()));
  } catch {
    // Storage may be disabled. The local change has already been delivered.
  }
}

export function subscribeToPluginChanges(listener: () => void): () => void {
  const onStorage = (event: StorageEvent) => {
    if (event.key === PLUGIN_CHANGE_EVENT && event.newValue !== null)
      listener();
  };
  window.addEventListener(PLUGIN_CHANGE_EVENT, listener);
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener(PLUGIN_CHANGE_EVENT, listener);
    window.removeEventListener("storage", onStorage);
  };
}
