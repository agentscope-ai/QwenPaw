import { useCallback, useLayoutEffect, useRef, type RefObject } from "react";

export function activateSkill(
  event: React.MouseEvent<HTMLElement>,
  activate: () => void,
) {
  const row = event.currentTarget;
  if (!row.contains(event.target as Node)) return;
  const selection = window.getSelection();
  if (
    selection &&
    !selection.isCollapsed &&
    selection.rangeCount &&
    selection.getRangeAt(0).intersectsNode(row)
  )
    return;
  activate();
}

function identities(root: HTMLElement) {
  return Array.from(
    root.querySelectorAll<HTMLButtonElement>("[data-skill-name]"),
  );
}

// The page owns the detail object. Capture position before the modal takes focus.
export function useSkillReturn<T extends { name: string }>(
  root: RefObject<HTMLElement>,
  owner: string,
  visible: boolean,
  show: (item: T | undefined) => void,
) {
  const origin = useRef<{
    owner: string;
    name: string;
    index: number;
    trigger: HTMLElement | null;
  }>();
  const open = useCallback(
    (item: T) => {
      const names = root.current ? identities(root.current) : [];
      const index = names.findIndex((n) => n.dataset.skillName === item.name);
      const active = document.activeElement;
      origin.current = {
        owner,
        name: item.name,
        index,
        trigger:
          active instanceof HTMLElement &&
          active.dataset.skillTrigger === item.name
            ? active
            : names[index],
      };
      show(item);
    },
    [owner, root, show],
  );
  useLayoutEffect(() => {
    const saved = origin.current;
    if (!saved) return;
    if (visible && saved.owner === owner) return;
    origin.current = undefined;
    show(undefined);
    if (saved.owner !== owner) return;
    // The conditional detail portal unmounts in the same commit.
    const restore = () => {
      const scope = root.current;
      if (
        !scope ||
        !scope.isConnected ||
        document.activeElement !== document.body
      )
        return;
      const names = identities(scope);
      const same = names.find((n) => n.dataset.skillName === saved.name);
      const index = Math.max(0, saved.index);
      const nearby = [names[index], names[index - 1], ...names];
      for (const target of [
        saved.trigger?.dataset.skillTrigger === saved.name ||
        saved.trigger?.dataset.skillName === saved.name
          ? saved.trigger
          : null,
        same,
        ...nearby,
        scope.querySelector<HTMLElement>("input[placeholder]:not(:disabled)"),
        ...Array.from(
          scope.querySelectorAll<HTMLElement>("button:not(:disabled)"),
        ),
      ]) {
        if (
          !target ||
          !scope.contains(target) ||
          target.matches(":disabled") ||
          target.closest("[inert]") ||
          target.checkVisibility?.({ visibilityProperty: true }) === false
        )
          continue;
        target.focus();
        if (document.activeElement === target) break;
      }
    };
    restore();
    if (document.activeElement !== document.body) return;
    const frame = requestAnimationFrame(restore);
    return () => cancelAnimationFrame(frame);
  }, [visible, owner, root, show]);
  return open;
}
