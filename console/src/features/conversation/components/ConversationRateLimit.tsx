import { useEffect, useRef, useState } from "react";
import { Button } from "antd";
import { CircleAlert, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { providerApi } from "../../../api/modules/provider";
import { conversationActivity } from "../../conversation-host/activityGate";
import type { ConversationRef } from "../domain/history";
import type { ConversationStreamEvent } from "../transport/stream";
import styles from "./ConversationRateLimit.module.less";

interface Alternative {
  provider_id: string;
  model_id: string;
  model_name: string;
}

/** A user-selected Agent setting change, never an automatic retry. */
export function ConversationRateLimit({
  event,
  scope,
  disabled,
}: {
  event: ConversationStreamEvent;
  scope: ConversationRef;
  disabled: boolean;
}) {
  const { t } = useTranslation();
  const [dismissed, setDismissed] = useState<ConversationStreamEvent>();
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState<ConversationStreamEvent>();
  const [selected, setSelected] = useState<{
    event: ConversationStreamEvent;
    name: string;
  }>();
  const busy = useRef(false);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const alternatives = (
    Array.isArray(event.alternatives) ? event.alternatives : []
  )
    .filter((value): value is Alternative =>
      Boolean(
        value &&
          typeof value === "object" &&
          typeof value.provider_id === "string" &&
          value.provider_id.trim() &&
          typeof value.model_id === "string" &&
          value.model_id.trim() &&
          typeof value.model_name === "string" &&
          value.model_name.trim(),
      ),
    )
    .filter(
      (item, index, items) =>
        items.findIndex(
          (other) =>
            other.provider_id === item.provider_id &&
            other.model_id === item.model_id,
        ) === index,
    )
    .slice(0, 3);
  if (dismissed === event)
    return selected?.event === event ? (
      <p className={styles.success} role="status">
        {t("chat.rateLimitSwitched", { model: selected.name })}
      </p>
    ) : null;
  const select = async (alternative: Alternative) => {
    if (busy.current || disabled) return;
    const lease = conversationActivity.begin(scope, "agent-settings");
    if (!lease) return;
    busy.current = true;
    setPending(true);
    setFailed(undefined);
    try {
      await providerApi.setActiveLlm({
        provider_id: alternative.provider_id,
        model: alternative.model_id,
        scope: "agent",
        agent_id: scope.agentId,
      });
      if (mounted.current) {
        window.dispatchEvent(new CustomEvent("model-switched"));
        setSelected({ event, name: alternative.model_name });
        setDismissed(event);
      }
    } catch {
      if (mounted.current) setFailed(event);
    } finally {
      lease.release();
      busy.current = false;
      if (mounted.current) setPending(false);
    }
  };
  const guidance = t(
    alternatives.length ? "chat.rateLimitMessage" : "chat.rateLimitUnavailable",
  );
  return (
    <section className={styles.notice} aria-label={guidance}>
      <div className={styles.body}>
        <span className={styles.message} role="alert">
          <CircleAlert size={16} aria-hidden="true" />
          {guidance}
        </span>
        {alternatives.map((alternative) => (
          <Button
            key={JSON.stringify([
              alternative.provider_id,
              alternative.model_id,
            ])}
            className={styles.model}
            size="small"
            htmlType="button"
            autoInsertSpace={false}
            title={alternative.model_name}
            disabled={disabled || pending}
            onClick={() => void select(alternative)}
          >
            <span>{alternative.model_name}</span>
          </Button>
        ))}
        {failed === event && (
          <span className={styles.error} role="alert">
            {t("modelSelector.switchFailed")}
          </span>
        )}
      </div>
      <Button
        className={styles.close}
        type="text"
        htmlType="button"
        aria-label={t("common.close")}
        title={t("common.close")}
        icon={<X size={16} aria-hidden="true" />}
        disabled={pending}
        onClick={() => setDismissed(event)}
      />
    </section>
  );
}
