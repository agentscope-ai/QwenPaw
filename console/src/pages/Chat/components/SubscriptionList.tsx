import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "antd";
import { ChevronDown, ChevronRight, X } from "lucide-react";
import { chatApi, type ChatSubscription } from "@/api/modules/chat";
import styles from "../index.module.less";

function labels(rule: ChatSubscription) {
  return [
    ...Object.values(rule.parameters ?? {}),
    ...Object.values(rule.match ?? {}),
    rule.topic,
  ]
    .filter(
      (value): value is string | number =>
        typeof value === "number" ||
        (typeof value === "string" && !!value.trim()),
    )
    .map(String);
}

function matches(rule: ChatSubscription, selector: string) {
  if (!selector) return true;
  const key = selector.toLowerCase();
  return key.startsWith("#")
    ? labels(rule).some((label) => label.toLowerCase() === key.slice(1))
    : rule.id.startsWith(key);
}

interface Props {
  chatId?: string;
  agentId: string;
  selector: string;
  onClose: () => void;
}

export default function SubscriptionList({
  chatId,
  agentId,
  selector,
  onClose,
}: Props) {
  const { t } = useTranslation();
  const [rules, setRules] = useState<ChatSubscription[]>();
  const [failed, setFailed] = useState(false);
  const [expanded, setExpanded] = useState<string>();
  const [removing, setRemoving] = useState<string>();

  useEffect(() => {
    let current = true;
    if (!chatId) {
      setRules([]);
      return;
    }
    void chatApi.getSubscriptions(chatId, agentId).then(
      ({ subscriptions }) => {
        if (!current) return;
        const items = subscriptions.filter((rule) => matches(rule, selector));
        setRules(items);
        setExpanded(selector && items.length === 1 ? items[0].id : undefined);
      },
      () => {
        if (current) setFailed(true);
      },
    );
    return () => {
      current = false;
    };
  }, [chatId, agentId, selector]);

  async function unsubscribe(id: string) {
    if (!chatId || removing) return;
    setRemoving(id);
    setFailed(false);
    try {
      await chatApi.unsubscribe(chatId, agentId, id);
      setRules((previous) => previous?.filter((rule) => rule.id !== id));
      setExpanded(undefined);
    } catch {
      setFailed(true);
    } finally {
      setRemoving(undefined);
    }
  }

  return (
    <section
      className={styles.subscriptions}
      aria-label={t("events.subscriptions")}
    >
      <header>
        <strong>
          {t("events.subscriptions")}
          {rules && ` · ${rules.length}`}
        </strong>
        {rules?.length ? (
          <code>
            /subscribe {rules[0].id.slice(0, 8)} · /subscribe #
            {labels(rules[0])[0]}
          </code>
        ) : null}
        <Button
          type="text"
          size="small"
          aria-label={t("common.close")}
          icon={<X size={14} />}
          onClick={onClose}
        />
      </header>
      {failed && <div role="alert">{t("events.updateFailed")}</div>}
      {!failed && !rules && t("common.loading")}
      {rules?.length === 0 && t(selector ? "events.notFound" : "events.empty")}
      {rules?.map((rule) => {
        const label = labels(rule)[0];
        const open = expanded === rule.id;
        const Chevron = open ? ChevronDown : ChevronRight;
        return (
          <div key={rule.id}>
            <button
              type="button"
              aria-expanded={open}
              onClick={() => setExpanded(open ? undefined : rule.id)}
            >
              <Chevron size={14} aria-hidden />
              <span>
                <bdi>#{label}</bdi> {label !== rule.topic && rule.topic}
              </span>
              {t(`events.${rule.status}`)}
              <code title={rule.id}>{rule.id.slice(0, 8)}</code>
            </button>
            {open && (
              <>
                <SubscriptionDetails params={rule} />
                <Button
                  size="small"
                  disabled={!!removing}
                  loading={removing === rule.id}
                  onClick={() => unsubscribe(rule.id)}
                >
                  {t("events.unsubscribe")}
                </Button>
              </>
            )}
          </div>
        );
      })}
    </section>
  );
}

function SubscriptionDetails({ params }: { params: ChatSubscription }) {
  const { t } = useTranslation();
  const { source, topic, parameters, match, once, expires_at } = params;
  const hint =
    params.target === "inbox"
      ? "events.notifyOnly"
      : params.mode === "follow_up"
      ? "events.followUp"
      : "events.saveOnly";
  const lifetime = [
    once && t("events.once"),
    expires_at &&
      t("events.until", {
        date: new Date(Number(expires_at) * 1000).toLocaleString(),
      }),
    !once && !expires_at && t("events.ongoing"),
  ]
    .filter(Boolean)
    .join(" · ");
  const fields = [
    [t("approval.source"), [source, topic].join(" · ")],
    [t("approval.parameters"), describeFields(parameters)],
    [t("events.fields"), describeFields(match)],
    [t("events.lifetime"), lifetime],
  ];
  return (
    <>
      {hint && <p>{t(hint)}</p>}
      {fields.map(
        ([label, value]) =>
          typeof value === "string" &&
          value && (
            <div key={String(label)}>
              <span>{String(label)} · </span>
              <bdi>{value}</bdi>
            </div>
          ),
      )}
    </>
  );
}

function describeFields(fields: unknown): string {
  return Object.entries(fields ?? {})
    .map(
      ([key, value]) =>
        key +
        " = " +
        (typeof value === "string" ? value : JSON.stringify(value)),
    )
    .join(" · ");
}
