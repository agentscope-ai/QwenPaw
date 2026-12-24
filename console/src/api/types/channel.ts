export interface BaseChannelConfig {
  enabled: boolean;
  bot_prefix: string;
  show_tool_calls?: boolean;
  show_tool_results?: boolean;
  tool_call_max_length?: number;
  tool_result_max_length?: number;
  show_thinking?: boolean;
  dm_policy?: "open" | "allowlist";
  group_policy?: "open" | "allowlist";
  allow_from?: string[];
  require_mention?: boolean;
  no_text_debounce?: boolean;
}

export interface IMessageChannelConfig extends BaseChannelConfig {
  db_path: string;
  poll_sec: number;
}

export interface DiscordConfig extends BaseChannelConfig {
  bot_token: string;
  http_proxy: string;
  http_proxy_auth: string;
  accept_bot_messages?: boolean;
  streaming_enabled?: boolean;
  media_dir?: string;
}

export interface DingTalkConfig extends BaseChannelConfig {
  client_id: string;
  client_secret: string;
  message_type: string;
  cron_message_type: string;
  card_template_id: string;
  card_template_key: string;
  robot_code: string;
  at_sender_on_reply?: boolean;
  card_auto_layout?: boolean;
  streaming_enabled?: boolean;
  share_session_in_group?: boolean;
  endpoint?: string;
}

export interface FeishuConfig extends BaseChannelConfig {
  app_id: string;
  app_secret: string;
  encrypt_key: string;
  verification_token: string;
  media_dir: string;
  domain?: "feishu" | "lark";
  streaming_enabled?: boolean;
  share_session_in_group?: boolean;
  ignore_mention_all?: boolean;
  auto_collapse_thinking?: boolean;
  message_merge_enabled?: boolean;
  message_merge_delay_ms?: number | null;
}

export interface QQConfig extends BaseChannelConfig {
  app_id: string;
  client_secret: string;
  ack_message?: string;
  user_openid?: string;
  streaming_enabled?: boolean;
}

export interface TelegramConfig extends BaseChannelConfig {
  bot_token: string;
  base_url: string;
  http_proxy: string;
  http_proxy_auth: string;
  show_typing?: boolean;
  streaming_enabled?: boolean;
}

export interface SlackConfig extends BaseChannelConfig {
  bot_token: string;
  app_token: string;
  proxy?: string;
  streaming_enabled?: boolean;
}

export interface MQTTConfig extends BaseChannelConfig {
  host: string;
  port: number;
  transport: string;
  clean_session: boolean;
  qos: number;
  username: string;
  password: string;
  subscribe_topic: string;
  publish_topic: string;
  tls_enabled?: boolean;
  tls_ca_certs?: string;
  tls_certfile?: string;
  tls_keyfile?: string;
}

export interface MatrixConfig extends BaseChannelConfig {
  homeserver: string;
  user_id: string;
  access_token: string;
  share_session_in_group?: boolean;
  streaming_enabled?: boolean;
}

export interface MattermostConfig extends BaseChannelConfig {
  url: string;
  bot_token: string;
  media_dir?: string;
  show_typing?: boolean;
  thread_follow_without_mention?: boolean;
}

export interface WecomConfig extends BaseChannelConfig {
  bot_id: string;
  secret: string;
  media_dir?: string;
  welcome_text?: string;
  share_session_in_group?: boolean;
  max_reconnect_attempts?: number;
  streaming_enabled?: boolean;
}

export type ConsoleConfig = BaseChannelConfig;

export interface VoiceChannelConfig extends BaseChannelConfig {
  twilio_account_sid: string;
  twilio_auth_token: string;
  phone_number: string;
  phone_number_sid: string;
  tts_provider: string;
  tts_voice: string;
  stt_provider: string;
  language: string;
  welcome_greeting: string;
}

export interface SIPChannelConfig extends BaseChannelConfig {
  sip_mode: string;
  sip_host: string;
  sip_port: number;
  sip_username: string;
  sip_password: string;
  sip_server: string;
  sip_transport: string;
  rtp_port_low: number;
  rtp_port_high: number;
  dashscope_api_key: string;
  tts_provider: string;
  tts_voice: string;
  stt_provider: string;
  language: string;
  welcome_greeting: string;
  call_timeout: number;
  livekit_url: string;
  livekit_api_key: string;
  livekit_api_secret: string;
  livekit_sip_trunk_id: string;
  livekit_room_name: string;
}

export interface XiaoYiConfig extends BaseChannelConfig {
  ak: string;
  sk: string;
  agent_id: string;
  task_timeout_ms?: number;
  streaming_enabled?: boolean;
}

export interface WeChatConfig extends BaseChannelConfig {
  bot_token: string;
  bot_token_file: string;
  base_url: string;
  media_dir?: string;
  message_merge_enabled?: boolean;
  message_merge_delay_ms?: number;
}

export interface YuanbaoConfig extends BaseChannelConfig {
  app_id: string;
  app_secret: string;
  api_domain: string;
  media_dir?: string;
  accept_bot_messages?: boolean;
}

export interface OneBotConfig extends BaseChannelConfig {
  ws_host: string;
  ws_port: number;
  access_token: string;
  media_dir?: string;
  media_base64: boolean;
  media_base64_max_mb: number;
  media_download_max_mb: number;
  share_session_in_group: boolean;
}

export interface ChannelConfig {
  imessage: IMessageChannelConfig;
  discord: DiscordConfig;
  dingtalk: DingTalkConfig;
  feishu: FeishuConfig;
  qq: QQConfig;
  telegram: TelegramConfig;
  slack: SlackConfig;
  mqtt: MQTTConfig;
  matrix: MatrixConfig;
  mattermost: MattermostConfig;
  wecom: WecomConfig;
  console: ConsoleConfig;
  voice: VoiceChannelConfig;
  sip: SIPChannelConfig;
  xiaoyi: XiaoYiConfig;
  yuanbao: YuanbaoConfig;
  wechat: WeChatConfig;
  onebot: OneBotConfig;
}

export type SingleChannelConfig =
  | IMessageChannelConfig
  | DiscordConfig
  | DingTalkConfig
  | FeishuConfig
  | QQConfig
  | ConsoleConfig
  | TelegramConfig
  | SlackConfig
  | MQTTConfig
  | MatrixConfig
  | MattermostConfig
  | WecomConfig
  | WeChatConfig
  | VoiceChannelConfig
  | SIPChannelConfig
  | XiaoYiConfig
  | YuanbaoConfig
  | OneBotConfig;
