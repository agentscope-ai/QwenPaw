import React, {
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";
import { Alert, App, Button, Tooltip } from "antd";
import { AudioLines, Mic, MicOff, PhoneOff, VolumeX, X } from "lucide-react";
import type { ChatPanelProps } from "@qwenpaw/plugin-sdk";
import {
  refreshModel,
  subscribeModel,
  voiceApi,
  type VoiceCapabilities,
} from "./api";
import { useTranslation } from "./locale";
import { VoiceCall } from "./voiceCall";
import styles from "./VoicePanel.module.less";

// The button lives in the composer, the call and its state in the panel.
let entryTarget: HTMLElement | null = null;
const targetListeners = new Set<() => void>();
const subscribeTarget = (listener: () => void) => {
  targetListeners.add(listener);
  return () => void targetListeners.delete(listener);
};

export function VoiceEntry() {
  return (
    <span
      ref={(element) => {
        entryTarget = element;
        targetListeners.forEach((listener) => listener());
      }}
    />
  );
}

export function VoicePanel(props: ChatPanelProps) {
  const { agentId, chatId, approvalLevel } = props;
  const { t } = useTranslation();
  const { message } = App.useApp();
  const target = useSyncExternalStore(subscribeTarget, () => entryTarget);
  const [capabilities, setCapabilities] = useState<VoiceCapabilities>();
  const [call, setCall] = useState<VoiceCall>();
  const latest = useRef(props);
  latest.current = props;
  // A -> B -> A is a new visit of A, also if nothing else has changed.
  const visit = useMemo(() => ({}), [agentId, chatId]);
  const latestVisit = useRef(visit);
  latestVisit.current = visit;
  // The visit of a call that has no chat yet: it is still setting its
  // microphone up.
  const micVisit = useRef<object>();

  // A new selection is only shown. A call keeps the provider that it was
  // started for, and the user has to call again to reach another one.
  useEffect(() => {
    let current = true;
    let asked = 0;
    let shown = 0;
    const load = () => {
      const order = ++asked;
      voiceApi.capabilities(agentId).then(
        (value) => {
          if (!current || order < shown) return;
          shown = order;
          setCapabilities(value);
        },
        () => undefined,
      );
    };
    setCapabilities(undefined);
    load();
    const unsubscribe = subscribeModel(load);
    return () => {
      current = false;
      unsubscribe();
    };
  }, [agentId]);

  // A call belongs to one chat. Leaving the chat or the page hangs up.
  useEffect(() => {
    const leftSetup = micVisit.current && micVisit.current !== visit;
    if (leftSetup || (call?.chatId && call.chatId !== chatId)) call?.hangup();
  }, [call, chatId, visit]);
  useEffect(() => () => call?.hangup(), [call, agentId]);
  useEffect(() => call?.setApprovalLevel(approvalLevel), [call, approvalLevel]);

  if (!capabilities?.enabled) return null;

  const start = () => {
    if (!capabilities.configured) {
      void message.warning(t("notConfigured"));
      refreshModel(); // another tab may have chosen one by now
      return;
    }
    micVisit.current = visit;
    setCall(
      new VoiceCall({
        agentId,
        capabilities,
        approvalLevel,
        // The microphone prompt can outlast the visit it was answered for.
        chat: async () => {
          if (latestVisit.current !== visit)
            throw new DOMException("Chat changed", "AbortError");
          micVisit.current = undefined; // from here the call's chat decides
          return chatId ?? props.createChat(t("title"));
        },
        onHistoryChanged: (id) => {
          if (latest.current.chatId === id) latest.current.refreshHistory();
        },
      }),
    );
  };
  const hint = t(capabilities.configured ? "entryHint" : "notConfigured", {
    provider: capabilities.provider_name ?? "",
  });
  return (
    <>
      {target &&
        createPortal(<Entry call={call} hint={hint} onStart={start} />, target)}
      {call && <CallCard call={call} hint={hint} onRetry={start} />}
    </>
  );
}

const useCall = (call: VoiceCall) =>
  useSyncExternalStore(call.subscribe, call.getState);

const idle = { subscribe: () => () => {}, getState: () => undefined };

function Entry({
  call,
  hint,
  onStart,
}: {
  call?: VoiceCall;
  hint: string;
  onStart: () => void;
}) {
  const { t } = useTranslation();
  const { subscribe, getState } = call ?? idle;
  const phase = useSyncExternalStore(subscribe, getState)?.phase;
  const active = phase === "connecting" || phase === "live";
  const label = t(active ? "hangup" : "entry");
  return (
    <Tooltip title={active ? label : hint}>
      <button
        type="button"
        className={styles.entry}
        aria-label={label}
        aria-pressed={active}
        onClick={active ? () => call!.hangup() : onStart}
      >
        <AudioLines size={18} aria-hidden />
      </button>
    </Tooltip>
  );
}

function CallCard({
  call,
  hint,
  onRetry,
}: {
  call: VoiceCall;
  hint: string;
  onRetry: () => void;
}) {
  const { t } = useTranslation();
  const state = useCall(call);
  const live = state.phase === "live";
  if (state.phase === "ended") return null;
  const status = state.speaking
    ? "speaking"
    : live && state.muted
    ? "muted"
    : state.phase;
  const action = (
    key: string,
    icon: React.ReactNode,
    onClick: () => void,
    props = {},
  ) => (
    <Tooltip title={t(key)}>
      <Button
        type="text"
        shape="circle"
        aria-label={t(key)}
        icon={icon}
        onClick={onClick}
        {...props}
      />
    </Tooltip>
  );
  return (
    <section className={styles.panel} aria-label={t("title")}>
      <header>
        <AudioLines size={17} aria-hidden />
        <span aria-live="polite">{t(`status.${status}`)}</span>
        {live && (
          <>
            {action(
              "stopSpeaking",
              <VolumeX size={17} />,
              () => call.stopSpeaking(),
              { disabled: !state.speaking },
            )}
            {action(
              state.muted ? "unmute" : "mute",
              state.muted ? <MicOff size={17} /> : <Mic size={17} />,
              () => call.toggleMute(),
            )}
          </>
        )}
        {action(
          state.phase === "failed" ? "close" : "hangup",
          state.phase === "failed" ? <X size={17} /> : <PhoneOff size={17} />,
          () => call.hangup(),
          { danger: true },
        )}
      </header>
      {state.failure && (
        <Alert
          type="warning"
          showIcon
          message={t(`failure.${state.failure}`)}
          action={
            <Tooltip title={hint}>
              <Button size="small" onClick={onRetry}>
                {t("retry")}
              </Button>
            </Tooltip>
          }
        />
      )}
      {(["user", "assistant"] as const).map(
        (role) =>
          state[role] && (
            <p key={role} className={styles.caption}>
              <strong>{t(role)}</strong> {state[role]}
            </p>
          ),
      )}
      {state.notice && (
        <Alert
          key={state.notice}
          type="info"
          showIcon
          closable
          message={state.notice}
          onClose={() => call.dismissNotice()}
        />
      )}
    </section>
  );
}
