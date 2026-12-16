import { useMemo, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ChatWelcome } from "../../../../pages/Chat/components/ChatWelcome";
import { getDefaultConfig } from "../../../../pages/Chat/OptionsPanel/defaultConfig";
import type { ChatScalarSnapshot } from "../../../../plugins/registry/chatExtensions";
import { useChatScalarSnapshot } from "../../../../plugins/registry/useChatExtensions";
import { auditStore } from "../../../../plugins/registry/audit";
import {
  resolveLocalized,
  type Localized,
  type WelcomeRenderProps,
} from "../../../../plugins/registry/types";
import styles from "./ConversationWelcome.module.less";
import { usePluginCallback } from "./usePluginCallback";
import { ConversationPluginSurface } from "./ConversationChrome";

export function ConversationWelcome({
  onSubmit,
}: Pick<WelcomeRenderProps, "onSubmit">) {
  const scalar = useChatScalarSnapshot();
  const { t, i18n } = useTranslation();
  const defaults = getDefaultConfig(t).welcome;
  const values = useMemo(() => {
    function read<T>(
      field: string,
      entry: { pluginId: string; value: Localized<T> } | undefined,
      fallback: T,
    ): T {
      try {
        const value = resolveLocalized(entry?.value, i18n.language);
        return value === undefined ? fallback : value;
      } catch {
        auditStore.record({
          kind: "chat.error",
          field,
          pluginId: entry!.pluginId,
          detail: "Welcome localization failed",
          timestamp: Date.now(),
        });
        return fallback;
      }
    }
    const base = getDefaultConfig(t).welcome;
    return {
      greeting: read<ReactNode>(
        "welcome.greeting",
        scalar["welcome.greeting"],
        base.greeting,
      ),
      description: read<ReactNode>(
        "welcome.description",
        scalar["welcome.description"],
        base.description,
      ),
      avatar: read<ReactNode>(
        "welcome.avatar",
        scalar["welcome.avatar"],
        `${import.meta.env.BASE_URL}qwenpaw.png`,
      ),
      prompts: read("welcome.prompts", scalar["welcome.prompts"], base.prompts),
    };
  }, [scalar, t, i18n.language]);
  const props = { ...values, onSubmit };
  const node = (
    field: "welcome.greeting" | "welcome.description" | "welcome.avatar",
    value: ReactNode,
    fallback: ReactNode,
  ) => {
    const entry = scalar[field];
    return entry ? (
      <ConversationPluginSurface
        entry={entry}
        field={field}
        fallback={fallback}
      >
        {value}
      </ConversationPluginSurface>
    ) : (
      value
    );
  };
  const avatar =
    typeof values.avatar === "string"
      ? values.avatar
      : node("welcome.avatar", values.avatar, null);
  let fallback = (
    <ChatWelcome
      {...props}
      greeting={node("welcome.greeting", values.greeting, defaults.greeting)}
      description={node(
        "welcome.description",
        values.description,
        defaults.description,
      )}
      avatar={avatar}
    />
  );
  const prompts = scalar["welcome.prompts"];
  if (prompts)
    fallback = (
      <ConversationPluginSurface
        entry={prompts}
        field="welcome.prompts"
        fallback={
          <ChatWelcome
            {...defaults}
            avatar={`${import.meta.env.BASE_URL}qwenpaw.png`}
            onSubmit={onSubmit}
          />
        }
      >
        {fallback}
      </ConversationPluginSurface>
    );
  const builtIn = <div className={styles.builtIn}>{fallback}</div>;
  const render = scalar["welcome.render"];
  return render ? (
    <ConversationPluginSurface
      entry={render}
      field="welcome.render"
      fallback={builtIn}
    >
      <WelcomeOverride entry={render} props={props} />
    </ConversationPluginSurface>
  ) : (
    builtIn
  );
}

function WelcomeOverride({
  entry,
  props,
}: {
  entry: NonNullable<ChatScalarSnapshot["welcome.render"]>;
  props: WelcomeRenderProps;
}) {
  const onSubmit = usePluginCallback(entry, props.onSubmit);
  return entry.value!({ ...props, onSubmit });
}
