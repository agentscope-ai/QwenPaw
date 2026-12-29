export function overlayOpen(panel?: HTMLElement | null) {
  // Closed dialogs may remain mounted after their exit animation.
  const overlays = document.querySelectorAll<HTMLElement>(
    '[role="dialog"]:not([aria-hidden="true"]), [aria-haspopup][aria-expanded="true"], .qwenpaw-popover:not(.qwenpaw-popover-hidden), .qwenpaw-dropdown:not(.qwenpaw-dropdown-hidden)',
  );
  return Array.from(overlays).some(
    (node) =>
      !node.contains(panel ?? null) &&
      (node.checkVisibility?.({ visibilityProperty: true }) ??
        !node.closest('[hidden], [aria-hidden="true"]')),
  );
}
