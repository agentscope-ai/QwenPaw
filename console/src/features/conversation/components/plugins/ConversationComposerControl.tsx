import {
  cloneElement,
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEventHandler,
  type ReactElement,
  type RefCallback,
} from "react";
import { useTranslation } from "react-i18next";
import {
  chatExtensions,
  type ChatListSnapshot,
} from "../../../../plugins/registry/chatExtensions";
import { useChatListSnapshot } from "../../../../plugins/registry/useChatExtensions";
import type { ChatComposerControlTarget } from "../../../../plugins/registry/types";
import { auditStore } from "../../../../plugins/registry/audit";
import styles from "./ConversationComposerControl.module.less";
import { ConversationPluginSurface } from "./ConversationChrome";

type Entry = ChatListSnapshot["sender.controls"][number];
interface Props {
  target: ChatComposerControlTarget;
  label: string;
  disabled?: boolean;
  pending?: boolean;
  onActivate(): void | Promise<void>;
  bindLauncher?: RefCallback<HTMLElement>;
  children: ReactElement<{
    onClick: () => void;
    onKeyDownCapture?: KeyboardEventHandler<HTMLElement>;
    ref?: RefCallback<HTMLElement>;
  }>;
}

// Pending state only protects the lifetime of a request. A held key can
// generate more clicks after a quick rejection has re-enabled the button.
const preventRepeatedActivation: KeyboardEventHandler<HTMLElement> = (
  event,
) => {
  if (
    event.key === "Enter" &&
    event.repeat &&
    event.target instanceof Element &&
    event.target.matches('button, [role="button"]')
  ) {
    event.preventDefault();
    event.stopPropagation();
  }
};

function winner(
  target: ChatComposerControlTarget,
  lists = chatExtensions.getListSnapshot(),
) {
  return [...lists["sender.controls"]]
    .reverse()
    .find((entry) => entry.item.target === target);
}

/** Only presentation is replaceable; this component never owns configuration. */
export function ConversationComposerControl(props: Props) {
  const entry = winner(props.target, useChatListSnapshot());
  const fallback = cloneElement(props.children, {
    // Capture handlers can hide or replace this control before click bubbles.
    // An error fallback still belongs to the registration that failed.
    onClick: () => {
      if (winner(props.target) === entry) props.children.props.onClick();
    },
    ...(props.bindLauncher && { ref: props.bindLauncher }),
    ...(props.target !== "model" && {
      onKeyDownCapture: (event) => {
        preventRepeatedActivation(event);
        if (!event.defaultPrevented)
          props.children.props.onKeyDownCapture?.(event);
      },
    }),
  });
  if (!entry) return fallback;
  if (entry.item.render === null) return null;
  return (
    <ConversationPluginSurface
      entry={entry}
      field="sender.controls"
      fallback={fallback}
    >
      <Replacement key={entry.registrationId} {...props} entry={entry} />
    </ConversationPluginSurface>
  );
}

function Replacement({ entry, ...props }: Props & { entry: Entry }) {
  const { t } = useTranslation();
  const current = useRef<Props>();
  const running = useRef(false);
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);
  useLayoutEffect(() => {
    current.current = props;
    return () => {
      current.current = undefined;
    };
  });
  const activate = useCallback(async () => {
    const control = current.current;
    if (
      !control ||
      control.disabled ||
      control.pending ||
      running.current ||
      winner(control.target) !== entry
    )
      return;
    running.current = true;
    setPending(true);
    setFailed(false);
    try {
      await control.onActivate();
    } catch {
      setFailed(true);
      auditStore.record({
        kind: "chat.error",
        field: "sender.controls",
        pluginId: entry.pluginId,
        detail: "Composer control activation failed",
        timestamp: Date.now(),
      });
    } finally {
      running.current = false;
      // Suspense detaches layout effects but retains this registration's state.
      // Revoke activation while hidden, not the result of an existing request.
      setPending(false);
    }
  }, [entry]);
  const Renderer = entry.item.render!;
  // Untyped plugins can pass a tag name or a missing import. Reject these
  // inside the slot boundary, while allowing React memo/forwardRef objects.
  if (typeof Renderer !== "function" && typeof Renderer !== "object") {
    throw new TypeError("Invalid composer control renderer");
  }
  return (
    <>
      <div
        ref={props.bindLauncher}
        className={styles.replacement}
        data-composer-control={props.target}
        onKeyDownCapture={
          props.target === "model" ? undefined : preventRepeatedActivation
        }
      >
        <Renderer
          target={props.target}
          label={props.label}
          disabled={Boolean(props.disabled || props.pending || pending)}
          pending={Boolean(props.pending || pending)}
          // A renderer can retain this element beyond the current render.
          defaultControl={cloneElement(props.children, { onClick: activate })}
          activate={activate}
        />
      </div>
      {failed && <span role="alert">{t("chat.pluginActionFailed")}</span>}
    </>
  );
}
