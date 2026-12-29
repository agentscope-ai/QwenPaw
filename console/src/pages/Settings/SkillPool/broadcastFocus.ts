// The batch checkbox and the menu button share the same skill identity.
// Resolve the current menu after the closing animation, including a view swap.
export function focusBroadcastOrigin(root: HTMLElement, name: string | null) {
  if (!root.isConnected || document.activeElement !== document.body) return;
  const actions = root.querySelectorAll<HTMLButtonElement>(
    'button[data-skill-trigger][aria-label]:not([role="checkbox"]):not(:disabled)',
  );
  const same = Array.from(actions).find(
    (item) =>
      item.dataset.skillTrigger === name &&
      !item.closest("[inert]") &&
      (item.checkVisibility?.({ visibilityProperty: true }) ?? true),
  );
  (
    same ?? root.querySelector<HTMLButtonElement>("button[data-pool-actions]")
  )?.focus();
}
