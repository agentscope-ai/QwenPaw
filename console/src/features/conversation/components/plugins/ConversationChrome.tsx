import { Suspense, useRef, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  useChatListSnapshot,
  useChatScalarSnapshot,
} from "../../../../plugins/registry/useChatExtensions";
import { PluginSlotBoundary } from "../../../../plugins/registry/PluginSlotBoundary";
import { orderedNodes } from "./orderedPluginItems";
import {
  resolveLocalized,
  type Localized,
} from "../../../../plugins/registry/types";

function LocalizedNode({ value }: { value: Localized<ReactNode> | undefined }) {
  const { i18n } = useTranslation();
  return <>{resolveLocalized(value, i18n.language)}</>;
}

/** Re-registering the same plugin must recover a previously failed surface. */
export function ConversationPluginSurface({
  entry,
  field,
  fallback,
  children,
}: {
  entry: { pluginId: string };
  field: string;
  fallback?: ReactNode;
  children: ReactNode;
}) {
  const current = useRef({ entry, version: 0 });
  if (current.current.entry !== entry)
    current.current = { entry, version: current.current.version + 1 };
  return (
    <PluginSlotBoundary
      key={current.current.version}
      pluginId={entry.pluginId}
      slot={field}
      redactError
      fallback={fallback}
    >
      <Suspense fallback={fallback ?? null}>{children}</Suspense>
    </PluginSlotBoundary>
  );
}

export function ConversationPluginHeader({
  title,
  controls,
}: {
  title: string;
  controls?: ReactNode;
}) {
  const scalar = useChatScalarSnapshot();
  const replacement = scalar["header.leftHeader.render"];
  const label = scalar["header.leftTitle"];
  const logo = scalar["header.leftLogo"];
  const fallback = controls ?? <h1 title={title}>{title}</h1>;
  if (replacement)
    return (
      <ConversationPluginSurface
        entry={replacement}
        field="header.leftHeader.render"
        fallback={fallback}
      >
        {replacement.value}
      </ConversationPluginSurface>
    );
  return (
    <>
      {logo && (
        <ConversationPluginSurface entry={logo} field="header.leftLogo">
          <LocalizedLogo value={logo.value} />
        </ConversationPluginSurface>
      )}
      {label ? (
        <ConversationPluginSurface
          entry={label}
          field="header.leftTitle"
          fallback={fallback}
        >
          <h1>
            <LocalizedNode value={label.value} />
          </h1>
        </ConversationPluginSurface>
      ) : (
        fallback
      )}
    </>
  );
}
function LocalizedLogo({ value }: { value: Localized<ReactNode> | undefined }) {
  const { i18n } = useTranslation();
  const resolved = resolveLocalized(value, i18n.language);
  return typeof resolved === "string" ? (
    <img src={resolved} alt="" width={24} height={24} />
  ) : (
    <>{resolved}</>
  );
}

export function ConversationPluginNodes({
  field,
}: {
  field: "header.rightHeader" | "sender.prefix";
}) {
  const entries = useChatListSnapshot()[field];
  const nodes = orderedNodes(field, entries);
  return (
    <>
      {nodes.map(({ entry, value: node }) => (
        <ConversationPluginSurface
          key={entry.registrationId}
          entry={entry}
          field={field}
        >
          {node}
        </ConversationPluginSurface>
      ))}
    </>
  );
}

export function ConversationPluginDisclaimer() {
  const entry = useChatScalarSnapshot()["sender.disclaimer"];
  return entry ? (
    <ConversationPluginSurface entry={entry} field="sender.disclaimer">
      <LocalizedNode value={entry.value} />
    </ConversationPluginSurface>
  ) : null;
}
