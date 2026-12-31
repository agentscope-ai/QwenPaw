import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";
import { Alert, Button, Modal, Popover, Tooltip } from "antd";
import { AudioLines, Mic, MicOff, PhoneOff, VolumeX, X } from "lucide-react";
import type { ChatPanelProps } from "@qwenpaw/plugin-sdk";
import { subscribeModel, voiceApi, type VoiceCapabilities } from "./api";
import { useTranslation } from "./locale";
import { VoiceCall } from "./voiceCall";
import VoiceSettings from "./VoiceSettings";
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
  // Unmount the whole panel on a switch, including any open setup dialog.
  const harness = props.selection?.expected_session_backend;
  if (harness && harness !== "qwenpaw") return null;
  return <CallPanel {...props} />;
}

const idle = { subscribe: () => () => {}, getState: () => undefined };

function CallPanel(props: ChatPanelProps) {
  const { agentId, chatId, approvalLevel, selection } = props;
  const { t } = useTranslation();
  const target = useSyncExternalStore(subscribeTarget, () => entryTarget);
  const [capabilities, setCapabilities] = useState<VoiceCapabilities>();
  const [settings, setSettings] = useState<"first" | "change">();
  const closeSettings = useCallback(() => setSettings(undefined), []);
  const [call, setCall] = useState<VoiceCall>();
  const { subscribe, getState } = call ?? idle;
  const phase = useSyncExternalStore(subscribe, () => getState()?.phase);
  const activeCall =
    phase === "connecting" || phase === "live" ? call : undefined;
  // Saving a new chat can temporarily unset its selection. Keep the live
  // controls until the host has read back the chat's actual Harness.
  const harness =
    selection === null
      ? activeCall?.harness
      : selection?.expected_session_backend;
  const latest = useRef(props);
  latest.current = props;
  // A -> B -> A is a new visit of A, also if nothing else has changed.
  const picks = JSON.stringify(selection);
  const visit = useMemo(() => ({}), [agentId, chatId, picks]);
  const latestVisit = useRef(visit);
  latestVisit.current = visit;
  // The visit of a call that has no chat yet: it is still setting its
  // microphone up.
  const micVisit = useRef<object>();

  // A new selection is only shown. A call keeps the provider that it was
  // started for, and the user has to call again to reach another one.
  const waiting = selection === null && !harness;
  useEffect(() => {
    if (waiting) return;
    let current = true;
    let asked = 0;
    let shown = 0;
    const load = () => {
      const order = ++asked;
      voiceApi.capabilities(agentId, harness).then(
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
  }, [agentId, harness, waiting]);

  // A call belongs to one chat. Leaving the chat or the page hangs up.
  useEffect(() => {
    const leftSetup = micVisit.current && micVisit.current !== visit;
    if (leftSetup || (call?.chatId && call.chatId !== chatId)) call?.hangup();
  }, [call, chatId, visit]);
  useEffect(() => () => call?.hangup(), [call, agentId]);
  useEffect(() => call?.setApprovalLevel(approvalLevel), [call, approvalLevel]);

  if (!capabilities?.enabled || waiting) return null;

  const start = () => {
    if (selection === null) return;
    if (!capabilities.configured) {
      setSettings("first");
      return;
    }
    micVisit.current = visit;
    setCall(
      new VoiceCall({
        agentId,
        capabilities,
        selection,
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
    model: capabilities.model ?? "",
  });
  const changeModel = () => setSettings("change");
  return (
    <>
      {target &&
        createPortal(
          <Entry
            active={!!activeCall}
            hint={hint}
            onClick={activeCall ? () => activeCall.hangup() : start}
            onChange={capabilities.configured ? changeModel : undefined}
          />,
          target,
        )}
      {call && (
        <CallCard
          call={call}
          hint={hint}
          onRetry={start}
          onChange={changeModel}
        />
      )}
      {settings && (
        <Modal
          open
          title={t("settings.title")}
          footer={null}
          onCancel={closeSettings}
        >
          <VoiceSettings
            firstSetup={settings === "first"}
            onClose={closeSettings}
          />
        </Modal>
      )}
    </>
  );
}

const useCall = (call: VoiceCall) =>
  useSyncExternalStore(call.subscribe, call.getState);

function Entry({
  active,
  hint,
  onClick,
  onChange,
}: {
  active: boolean;
  hint: string;
  onClick: () => void;
  onChange?: () => void;
}) {
  const { t } = useTranslation();
  const label = t(active ? "hangup" : "entry");
  return (
    <Popover
      trigger={["hover", "focus"]}
      content={
        <div style={{ maxWidth: 280 }}>
          {active ? label : hint}
          {!active && onChange && (
            <Button type="link" size="small" onClick={onChange}>
              {t("settings.change")}
            </Button>
          )}
        </div>
      }
    >
      <button
        type="button"
        className={styles.entry}
        aria-label={label}
        aria-pressed={active}
        onClick={onClick}
      >
        <AudioLines size={18} aria-hidden />
      </button>
    </Popover>
  );
}

function CallCard({
  call,
  hint,
  onRetry,
  onChange,
}: {
  call: VoiceCall;
  hint: string;
  onRetry: () => void;
  onChange: () => void;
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
            <>
              {state.failure === "session" && (
                <Button type="link" size="small" onClick={onChange}>
                  {t("settings.change")}
                </Button>
              )}
              <Tooltip title={hint}>
                <Button size="small" onClick={onRetry}>
                  {t("retry")}
                </Button>
              </Tooltip>
            </>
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
