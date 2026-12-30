import { createElement, useState, type ComponentType } from "react";
import { moduleRegistry } from "../../plugins/moduleRegistry";
import { lazyWithRetry } from "../../utils/lazyWithRetry";

// A fresh React.lazy still suspends for an already downloaded module.
// Pin the choice per mount so a late preload cannot remount an active chat.
function firstScreen<Props extends object>(
  load: () => Promise<{ default: ComponentType<Props> }>,
  key?: string,
) {
  const Lazy = lazyWithRetry(load, key);
  let loaded: ComponentType<Props> | undefined;
  return {
    preload() {
      void load().then(
        (module) => {
          loaded = module.default;
        },
        () => undefined, // Leave failure handling to the lazy boundary.
      );
    },
    Page(props: Props) {
      const [Page] = useState(() =>
        !loaded || (key && moduleRegistry.getOptional(key, "default"))
          ? Lazy
          : loaded,
      );
      return createElement(Page, props);
    },
  };
}

export const nextPage = firstScreen(
  () => import("../../pages/ChatNext/index"),
  "ChatNext/index",
);
export const activePage = firstScreen(
  () => import("../../pages/ChatNext/ActiveConversation"),
);
