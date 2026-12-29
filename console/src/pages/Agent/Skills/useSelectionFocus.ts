import { useCallback, useLayoutEffect, useRef, useState } from "react";

export function focusSelectionTarget(target: HTMLElement) {
  target.dataset.selectionReturn = "true";
  target.addEventListener("blur", () => delete target.dataset.selectionReturn, {
    once: true,
  });
  target.focus();
  target.scrollIntoView?.({ block: "nearest" });
}

export function useSelectionFocus(
  active: boolean,
  owner: string,
  skills: { name: string }[],
  available = true,
  failed = false,
  downloadReturn?: React.MutableRefObject<string | undefined>,
) {
  const loadError = useRef<HTMLDivElement>(null);
  const header = useRef<HTMLDivElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const selectionMenu = useRef<HTMLButtonElement>(null);
  const [deleted, setDeleted] = useState<string>();
  const afterDelete = () => setDeleted(owner);
  const origin = useRef<string>();
  const previous = useRef({ owner, active });
  const switched = useRef(false);
  const exiting = useRef<string>();

  const remember = useCallback(
    (name?: string) => {
      if (!active) origin.current = name;
    },
    [active],
  );

  function exit(clear: () => void) {
    exiting.current = owner;
    clear();
  }

  useLayoutEffect(() => {
    if (previous.current.owner !== owner) {
      switched.current = previous.current.active || switched.current;
      origin.current = undefined;
      exiting.current = undefined;
    }
    previous.current = { owner, active };
    if (switched.current) {
      // The new collection may mount while the batch gate is still inert.
      if (!available) return;
      switched.current = false;
      if (document.activeElement !== document.body) return;
      const current =
        body.current?.querySelector<HTMLInputElement>(
          "input[placeholder]:not(:disabled)",
        ) ??
        header.current?.querySelector<HTMLButtonElement>(
          "button:not(:disabled)",
        );
      if (current) focusSelectionTarget(current);
      return;
    }
    if (deleted !== undefined) {
      setDeleted(undefined);
      // A refresh can remount the bar. Respect focus moved during the wait.
      if (deleted !== owner || document.activeElement !== document.body) return;
    } else {
      if (exiting.current === undefined) return;
      const sameOwner = exiting.current === owner;
      exiting.current = undefined;
      if (active || !sameOwner) return;
    }

    const more = header.current?.querySelector<HTMLButtonElement>(
      "[data-selection-menu]",
    );
    const name = origin.current;
    let target: HTMLElement | null | undefined = active
      ? selectionMenu.current
      : more;
    if (!active && name !== undefined) {
      // Resolve against the new view, even if the original card unmounted.
      const picks = Array.from(
        body.current?.querySelectorAll<HTMLButtonElement>(
          'button[role="checkbox"]:not(:disabled)',
        ) ?? [],
      ).filter(
        (button) =>
          button.checkVisibility?.({ visibilityProperty: true }) ?? true,
      );
      target = picks.find((button) => button.ariaLabel === name);
      if (!target && picks.length) {
        const order = [...new Set([...skills.map((s) => s.name), name])].sort(
          (a, b) => a.localeCompare(b),
        );
        const rank = new Map(order.map((item, i) => [item, i]));
        const index = order.indexOf(name);
        const distance = (button: HTMLButtonElement) =>
          Math.abs((rank.get(button.ariaLabel ?? "") ?? Infinity) - index);
        target = picks.reduce((best, button) =>
          distance(button) <= distance(best) ? button : best,
        );
      }
    }
    target ??=
      body.current?.querySelector<HTMLInputElement>(
        "input[placeholder]:not(:disabled)",
      ) ?? more;
    target ??= header.current?.querySelector<HTMLButtonElement>(
      "button:not(:disabled)",
    );
    if (!target) return;
    focusSelectionTarget(target);
  });

  // The loading shell removes both the trigger and the empty-state action.
  useLayoutEffect(() => {
    if (!downloadReturn?.current) return;
    const sameOwner = downloadReturn.current === owner;
    if (sameOwner && !available && !failed) return;
    // A failed read replaces the toolbar. Keep the handoff through retry.
    if (!sameOwner || !failed) downloadReturn.current = undefined;
    if (!sameOwner || document.activeElement !== document.body) return;
    const target = failed
      ? loadError.current?.querySelector<HTMLButtonElement>(
          "button:not(:disabled)",
        )
      : header.current?.querySelector<HTMLButtonElement>(
          '[data-settings-open="skill-add"]:not(:disabled)',
        );
    if (target) focusSelectionTarget(target);
  }, [available, downloadReturn, failed, owner]);

  // Keep the successful retry's existing handoff to the new collection.
  // An old batch can still be busy while the error shell is interactive.
  useLayoutEffect(() => {
    if (!failed || !switched.current) return;
    const retry = loadError.current?.querySelector("button");
    if (!retry) return;

    const restore = () => {
      if (retry.matches(":disabled") || retry.closest("[inert]")) return false;
      if (document.activeElement === document.body) focusSelectionTarget(retry);
      return true;
    };
    if (restore()) return;

    const observer = new MutationObserver(() => {
      if (restore()) observer.disconnect();
    });
    for (
      let node: HTMLElement | null = retry;
      node;
      node = node.parentElement
    ) {
      observer.observe(node, { attributeFilter: ["disabled", "inert"] });
    }
    return () => observer.disconnect();
  }, [failed, owner]);

  return {
    header,
    body,
    loadError,
    remember,
    exit,
    selectionMenu,
    afterDelete,
  };
}
