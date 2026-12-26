import React from "react";
import { AudioLines } from "lucide-react";
import { createPortal } from "react-dom";
import type { ChatPanelProps } from "@qwenpaw/plugin-sdk";
import { useTranslation } from "./locale";
import { VoiceEntry, VoicePanel } from "./VoicePanel";
import styles from "./VoicePanel.module.less";
import VoiceSettings from "./VoiceSettings";

declare const VOICE_STYLES: string;
type SpokenMessage = {
  metadata?: { qwenpaw_voice?: { interrupted: boolean } } | null;
};
const PLUGIN = "voice-chat";
const SETTINGS = "voice-chat.settings";

function Panel(props: ChatPanelProps) {
  return (
    <>
      {createPortal(<style>{VOICE_STYLES}</style>, document.head)}
      <VoicePanel {...props} />
    </>
  );
}

/** Mark replies that were spoken by the voice model, not by the agent. */
function SpokenLabel({ interrupted }: { interrupted: boolean }) {
  const { t } = useTranslation();
  return (
    <div className={styles.label}>
      {t(interrupted ? "interrupted" : "spoken")}
    </div>
  );
}

const { chat, menu, route } = window.QwenPaw;
chat.panel(PLUGIN, Panel);
chat.sender.addPrefix(PLUGIN, <VoiceEntry />, { id: "voice-chat.entry" });
chat.response.prepend(
  PLUGIN,
  ({ data }) => {
    const [message] = (data.output ?? []) as SpokenMessage[];
    const voice = message?.metadata?.qwenpaw_voice;
    return voice ? <SpokenLabel interrupted={!!voice.interrupted} /> : null;
  },
  { id: "voice-chat.label" },
);
route.add(PLUGIN, {
  id: SETTINGS,
  path: "/voice-chat/settings",
  component: VoiceSettings,
  meta: {
    domain: "settings",
    title: "Voice Chat",
    scope: "global",
    layout: "standard",
    navigation: "settings",
  },
});
menu.add(PLUGIN, {
  id: SETTINGS,
  location: "primary.settings",
  label: "Voice Chat",
  icon: <AudioLines size={18} />,
  route: SETTINGS,
});
