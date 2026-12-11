# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import importlib
import json
import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Literal,
    Optional,
    Set,
    Tuple,
    Union,
)

from apscheduler.triggers.cron import CronTrigger
from pydantic import (
    BaseModel,
    Field,
    ConfigDict,
    PrivateAttr,
    field_validator,
    model_validator,
)
import shortuuid
from qwenpaw.exceptions import (
    AgentConfigConflictError,
    ConfigurationException,
)

from .history_path import normalize_history_db_filename
from .timezone import detect_system_timezone
from .channel_normalizers import NORMALIZER_MARKER, strip_trailing_slash
from ..constant import (
    HEARTBEAT_DEFAULT_EVERY,
    HEARTBEAT_DEFAULT_TARGET,
    HEARTBEAT_DEFAULT_TIMEOUT_SECONDS,
    HEARTBEAT_MAX_TIMEOUT_SECONDS,
    EnvVarLoader,
    WORKING_DIR,
)
from ..utils.io_utils import write_json_atomic
from ..utils.logging import sanitize_log_value

logger = logging.getLogger(__name__)

AUTO_FIN_MAX_WINDOW_HOURS = 168

_CSS_HEX_COLOR_RE = re.compile(
    r"^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$",
)
_CSS_COLOR_FUNCTION_RE = re.compile(
    r"^(rgb|rgba|hsl|hsla)\(([^()]*)\)$",
    re.IGNORECASE,
)
_CSS_NUMBER_PATTERN = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
_CSS_NUMBER_RE = re.compile(rf"^{_CSS_NUMBER_PATTERN}$")
_CSS_PERCENT_RE = re.compile(rf"^{_CSS_NUMBER_PATTERN}%$")
_CSS_HUE_RE = re.compile(
    rf"^{_CSS_NUMBER_PATTERN}(?:deg|grad|rad|turn)?$",
    re.IGNORECASE,
)
_CSS_RADIUS_RE = re.compile(r"^(?:0|(?:0|[1-9]\d*)(?:\.\d+)?px)$")


def _is_safe_css_color(value: str) -> bool:
    """Return whether a value is a supported standalone CSS color."""
    normalized = value.strip()
    if _CSS_HEX_COLOR_RE.fullmatch(normalized):
        return True

    match = _CSS_COLOR_FUNCTION_RE.fullmatch(normalized)
    if match is None:
        return False

    function_name, body = match.groups()
    if "," in body:
        parts = [part.strip() for part in body.split(",")]
        channels = parts[:3]
        alpha = parts[3] if len(parts) == 4 else None
        valid_syntax = "/" not in body and len(parts) in (3, 4) and all(parts)
    else:
        slash_parts = body.split("/")
        channels = slash_parts[0].split()
        alpha = slash_parts[1].strip() if len(slash_parts) == 2 else None
        valid_syntax = (
            len(slash_parts) <= 2
            and len(channels) == 3
            and (alpha is None or bool(alpha))
        )

    if not valid_syntax:
        return False

    if alpha is not None and not (
        _CSS_NUMBER_RE.fullmatch(alpha) or _CSS_PERCENT_RE.fullmatch(alpha)
    ):
        return False

    if function_name.lower().startswith("rgb"):
        return all(
            _CSS_NUMBER_RE.fullmatch(channel)
            or _CSS_PERCENT_RE.fullmatch(channel)
            for channel in channels
        )
    return bool(
        _CSS_HUE_RE.fullmatch(channels[0])
        and _CSS_PERCENT_RE.fullmatch(channels[1])
        and _CSS_PERCENT_RE.fullmatch(channels[2]),
    )


# A legacy field can be present in the root config and in several agent
# profiles, all of which may be validated repeatedly during one process
# lifetime.  The migration reminder is useful once, but repeating it for
# every request obscures real warnings.
_legacy_scroll_tool_cap_warned = False


@dataclass(frozen=True)
class _AgentConfigFingerprint:
    """Metadata used to invalidate one cached agent configuration."""

    device: int
    inode: int
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class _AgentConfigCacheEntry:
    """Cached agent configuration and its persisted file version."""

    config: Any
    fingerprint: _AgentConfigFingerprint


def _agent_config_fingerprint(path: Path) -> _AgentConfigFingerprint:
    """Return a cross-platform fingerprint for an agent config file."""
    stat_result = path.stat()
    return _AgentConfigFingerprint(
        device=stat_result.st_dev,
        inode=stat_result.st_ino,
        size=stat_result.st_size,
        mtime_ns=stat_result.st_mtime_ns,
    )


def _read_agent_config_snapshot(
    path: Path,
    retries: int = 3,
) -> tuple[bytes, _AgentConfigFingerprint]:
    """Read one stable snapshot across concurrent atomic replacements."""
    for _attempt in range(retries):
        before = _agent_config_fingerprint(path)
        content = path.read_bytes()
        after = _agent_config_fingerprint(path)
        if before == after:
            return content, after
    raise OSError(f"Agent config changed repeatedly while reading {path}")


def _json_payload_digest(payload: Any) -> bytes:
    """Return the digest produced by the default atomic JSON serializer."""
    content = json.dumps(
        payload,
        ensure_ascii=False,
        indent=2,
        sort_keys=False,
    ).encode("utf-8")
    return hashlib.sha256(content).digest()


def _assert_agent_config_unchanged(
    path: Path,
    expected_digest: bytes,
    agent_id: str,
) -> None:
    """Reject a write when its source snapshot is no longer current."""
    try:
        current_content, _fingerprint = _read_agent_config_snapshot(path)
    except FileNotFoundError as exc:
        raise AgentConfigConflictError(agent_id) from exc
    if hashlib.sha256(current_content).digest() != expected_digest:
        raise AgentConfigConflictError(agent_id)


# ============================================================================
# Core config models (moved here to avoid circular imports)
# ============================================================================


ModelType = Literal["chat", "decision"]


class ModelSlotConfig(BaseModel):
    """Model slot configuration for LLM routing."""

    provider_id: str = Field(default="")
    model: str = Field(default="")


class ActiveModelsInfo(BaseModel):
    """Active models information for provider manager."""

    active_llm: ModelSlotConfig | None
    default_models: Dict[ModelType, ModelSlotConfig | None] = Field(
        default_factory=dict,
    )
    effective_max_input_length: int | None = None


class ACPAgentConfig(BaseModel):
    """Configuration for one ACP agent."""

    enabled: bool = False
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: Dict[str, str] = Field(default_factory=dict)
    trusted: bool = True
    tool_parse_mode: str = "call_title"
    stdio_buffer_limit_bytes: int = Field(
        default=50 * 1024 * 1024,
        gt=0,
    )


def _get_default_acp_agents() -> Dict[str, ACPAgentConfig]:
    """Get default ACP agents configuration."""
    return {
        "opencode": ACPAgentConfig(
            enabled=True,
            command="opencode",
            args=["acp"],
            trusted=True,
            tool_parse_mode="update_detail",
        ),
        "qwen_code": ACPAgentConfig(
            enabled=True,
            command="qwen",
            args=["--acp"],
            trusted=True,
            tool_parse_mode="call_detail",
        ),
        "claude_code": ACPAgentConfig(
            enabled=True,
            command="npx",
            args=["-y", "@zed-industries/claude-agent-acp"],
            trusted=True,
            tool_parse_mode="update_detail",
        ),
        "codex": ACPAgentConfig(
            enabled=True,
            command="npx",
            args=["-y", "@zed-industries/codex-acp"],
            trusted=True,
            tool_parse_mode="call_detail",
        ),
    }


class ACPConfig(BaseModel):
    """ACP (Agent Communication Protocol) configuration."""

    node_path: str = ""
    agents: Dict[str, ACPAgentConfig] = Field(
        default_factory=_get_default_acp_agents,
    )

    @model_validator(mode="after")
    def _merge_default_agents(self):
        """Merge default agents with user-configured agents."""
        for name, agent_cfg in _get_default_acp_agents().items():
            if name not in self.agents:
                self.agents[name] = agent_cfg
        return self


# Agent ID validation: alphanumeric, hyphens, underscores.
_AGENT_ID_PATTERN = re.compile(
    r"^[a-zA-Z0-9][a-zA-Z0-9_-]*[a-zA-Z0-9]$",
)
_AGENT_ID_MIN_LENGTH = 2
_AGENT_ID_MAX_LENGTH = 64
_RESERVED_AGENT_IDS = frozenset({"default"})


def generate_short_agent_id() -> str:
    """Generate a 6-character short UUID for agent identification.

    Returns:
        6-character short UUID string
    """
    return shortuuid.ShortUUID().random(length=6)


def sanitize_agent_id(raw: str) -> str:
    """Normalize raw agent ID input: strip whitespace.

    Args:
        raw: Raw user input for agent ID.

    Returns:
        Sanitized agent ID string.
    """
    return raw.strip()


def validate_agent_id(
    agent_id: str,
    existing_ids: Set[str],
) -> None:
    """Validate a custom agent ID.

    Checks length, character set, reserved words, and uniqueness.

    Args:
        agent_id: The sanitized agent ID to validate.
        existing_ids: Set of already-registered agent IDs.

    Raises:
        ValueError: If the ID is invalid.
    """
    if len(agent_id) < _AGENT_ID_MIN_LENGTH:
        raise ValueError(
            f"Agent ID must be at least {_AGENT_ID_MIN_LENGTH} characters, "
            f"got {len(agent_id)}.",
        )
    if len(agent_id) > _AGENT_ID_MAX_LENGTH:
        raise ValueError(
            f"Agent ID must be at most {_AGENT_ID_MAX_LENGTH} characters, "
            f"got {len(agent_id)}.",
        )
    if not _AGENT_ID_PATTERN.match(agent_id):
        raise ValueError(
            f"Agent ID '{agent_id}' contains invalid characters. "
            "Only letters, digits, hyphens, and underscores "
            "are allowed. Cannot start or end with '-' or '_'.",
        )
    if agent_id in _RESERVED_AGENT_IDS:
        raise ValueError(
            f"Agent ID '{agent_id}' is reserved and cannot be used.",
        )
    if agent_id in existing_ids:
        raise ValueError(
            f"Agent ID '{agent_id}' already exists.",
        )


class BaseChannelConfig(BaseModel):
    """Base for channel config (read from config.json, no env)."""

    enabled: bool = False
    bot_prefix: str = ""
    show_tool_calls: bool = True
    show_tool_results: bool = True
    # A value of 0 means unlimited (do not truncate).
    tool_call_max_length: int = Field(default=200, ge=0)
    tool_result_max_length: int = Field(default=500, ge=0)
    show_thinking: bool = True
    dm_policy: Literal["open", "allowlist"] = "open"
    group_policy: Literal["open", "allowlist"] = "open"
    allow_from: List[str] = Field(default_factory=list)
    deny_message: str = ""
    require_mention: bool = False
    # Buffer media-only messages until a text message arrives, then merge.
    # Disable to process all messages immediately.
    no_text_debounce: bool = True
    access_control_dm: bool = False
    access_control_group: bool = False
    # Channel-level mute: completely disable DM or group messages
    dm_disabled: bool = False
    group_disabled: bool = False


class IMessageChannelConfig(BaseChannelConfig):
    db_path: str = "~/Library/Messages/chat.db"
    poll_sec: float = 1.0
    media_dir: Optional[str] = None
    max_decoded_size: int = (
        10 * 1024 * 1024
    )  # 10MB default limit for Base64 data


class DiscordConfig(BaseChannelConfig):
    bot_token: str = ""
    http_proxy: str = ""
    http_proxy_auth: str = ""
    accept_bot_messages: bool = False
    streaming_enabled: bool = False
    media_dir: Optional[str] = None


class DingTalkConfig(BaseChannelConfig):
    model_config = ConfigDict(extra="allow")

    client_id: str = ""
    client_secret: str = ""
    message_type: str = "markdown"
    cron_message_type: str = "markdown"
    card_template_id: str = ""
    card_template_key: str = "content"
    robot_code: str = ""
    media_dir: Optional[str] = None
    card_auto_layout: bool = False
    at_sender_on_reply: bool = False
    streaming_enabled: bool = False
    share_session_in_group: bool = False
    endpoint: str = ""


class FeishuConfig(BaseChannelConfig):
    """Feishu/Lark channel: app_id, app_secret; optional encrypt_key,
    verification_token for event handler. media_dir for received media.
    domain: 'feishu' for China, 'lark' for international.
    streaming_enabled: enable CardKit streaming card updates for real-time
    typewriter-style text output.
    auto_collapse_thinking: collapse the reasoning panel when its stream
    finishes (the panel stays manually collapsible either way).
    share_session_in_group: if True, all group members share one session;
    if False (default), each member gets an independent session.
    """

    model_config = ConfigDict(extra="allow")

    app_id: str = ""
    app_secret: str = ""
    encrypt_key: str = ""
    verification_token: str = ""
    media_dir: Optional[str] = None
    # "feishu" / "lark", or a full http(s) base URL for custom gateways.
    domain: str = Field(
        default="feishu",
        json_schema_extra={"pattern": "^(feishu$|lark$|https?://)"},
    )

    @field_validator("domain")
    @classmethod
    def _check_domain(cls, v: str) -> str:
        if v in ("feishu", "lark") or v.startswith(("http://", "https://")):
            return v
        raise ValueError(
            "domain must be 'feishu', 'lark', or an http(s) base URL",
        )

    streaming_enabled: bool = False
    share_session_in_group: bool = False
    ignore_mention_all: bool = False
    # Auto-collapse the reasoning panel once a stream finishes. The panel is
    # always collapsible by hand; this only controls the automatic collapse.
    auto_collapse_thinking: bool = False


class QQConfig(BaseChannelConfig):
    app_id: str = ""
    client_secret: str = ""
    markdown_enabled: bool = True
    streaming_enabled: bool = False
    max_reconnect_attempts: int = 100
    ack_message: str = ""


class OneBotConfig(BaseChannelConfig):
    """OneBot v11 channel: reverse WebSocket for NapCat/go-cqhttp/Lagrange.

    ``ws_host`` defaults to loopback so the reverse WebSocket server is
    not reachable from the network without an explicit opt-in.  Binding
    to a non-loopback address requires ``access_token`` to be set.
    """

    ws_host: str = "127.0.0.1"
    ws_port: int = 6199
    access_token: str = ""
    share_session_in_group: bool = False
    media_dir: Optional[str] = None
    media_base64: bool = False
    media_base64_max_mb: int = Field(default=10, gt=0)
    media_download_max_mb: int = Field(default=50, gt=0)


class TelegramConfig(BaseChannelConfig):
    bot_token: str = ""
    base_url: str = ""
    http_proxy: str = ""
    http_proxy_auth: str = ""
    show_typing: Optional[bool] = None
    streaming_enabled: bool = False


class MQTTConfig(BaseChannelConfig):
    host: str = ""
    port: Optional[int] = None
    transport: str = ""
    clean_session: bool = True
    qos: int = 2
    username: Optional[str] = None
    password: Optional[str] = None
    subscribe_topic: str = ""
    publish_topic: str = ""
    tls_enabled: bool = False
    tls_ca_certs: Optional[str] = None
    tls_certfile: Optional[str] = None
    tls_keyfile: Optional[str] = None


class MattermostConfig(BaseChannelConfig):
    """Mattermost channel: WebSocket polling and REST API."""

    url: str = ""
    bot_token: str = ""
    media_dir: Optional[str] = None
    show_typing: Optional[bool] = None
    thread_follow_without_mention: bool = False


class ConsoleConfig(BaseChannelConfig):
    """Console channel: prints agent responses to stdout."""

    enabled: bool = True
    media_dir: Optional[str] = None

    @field_validator("enabled")
    @classmethod
    def keep_console_enabled(cls, value: bool) -> bool:
        """Keep the required console channel enabled."""
        if not value:
            return True
        return value


class WecomConfig(BaseChannelConfig):
    """WeCom (Enterprise WeChat) AI Bot channel config."""

    bot_id: str = ""
    secret: str = ""
    ws_url: str = ""
    media_dir: Optional[str] = None
    welcome_text: str = ""
    # If True (default), all group members share one chat; set to
    # False to isolate each member into their own chat.
    share_session_in_group: bool = True
    max_reconnect_attempts: int = -1
    streaming_enabled: bool = False


class MatrixConfig(BaseChannelConfig):
    """Matrix channel configuration."""

    homeserver: str = Field(
        default="",
        json_schema_extra={NORMALIZER_MARKER: "strip_trailing_slash"},
    )
    strip_trailing_slash = field_validator("homeserver", mode="after")(
        strip_trailing_slash,
    )

    user_id: str = ""
    access_token: str = ""

    # Extended Matrix channel fields
    group_allow_from: List[str] = Field(default_factory=list)
    groups: Dict[str, Any] = Field(default_factory=dict)
    encryption: bool = False
    # When False, images are surfaced as text placeholders (no vision URL).
    vision_enabled: bool = True
    history_limit: int = 50
    password: str = ""
    device_name: str = "qwenpaw-worker"
    # matrix-nio sync long-poll timeout (ms); typical 30s
    sync_timeout_ms: int = Field(default=30000, ge=5000, le=300000)
    # When True, prepend HTML pill to formatted_body for outbound mentions.
    # Default False: m.mentions is always set for push, but pill is omitted.
    mention_pill_in_body: bool = False
    # When True, apply m.mentions + optional pill on outbound messages.
    outbound_structured_mentions: bool = True
    streaming_enabled: bool = False
    # Keep the legacy room-wide session unless isolation is requested.
    share_session_in_group: bool = True


class VoiceChannelConfig(BaseChannelConfig):
    """Voice channel: Twilio ConversationRelay + Cloudflare Tunnel."""

    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    phone_number: str = ""
    phone_number_sid: str = ""
    tts_provider: str = "google"
    tts_voice: str = "en-US-Journey-D"
    stt_provider: str = "deepgram"
    language: str = "en-US"
    welcome_greeting: str = "Hi! This is QwenPaw. How can I help you?"


class SIPChannelConfig(BaseChannelConfig):
    """SIP voice channel: dual-track (pyVoIP dev / LiveKit production)."""

    sip_mode: str = "dev"
    sip_host: str = "0.0.0.0"
    sip_port: int = 5061
    sip_username: str = ""
    sip_password: str = ""
    sip_server: str = ""
    sip_transport: str = "UDP"
    rtp_port_low: int = 10000
    rtp_port_high: int = 20000
    dashscope_api_key: str = ""
    tts_provider: str = "aliyun"
    tts_voice: str = ""
    stt_provider: str = "aliyun"
    language: str = "zh-CN"
    welcome_greeting: str = "你好，我是QwenPaw"
    call_timeout: float = 120.0
    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    livekit_sip_trunk_id: str = ""
    livekit_room_name: str = "sip-inbound"
    livekit_output_sample_rate: int = 24000
    max_concurrent_calls: int = 5


class XiaoYiConfig(BaseChannelConfig):
    """XiaoYi channel: Huawei A2A protocol via WebSocket."""

    ak: str = ""  # Access Key
    sk: str = ""  # Secret Key
    agent_id: str = ""  # Agent ID from XiaoYi platform
    # Custom WS gateway (empty = official endpoints); disables backup.
    ws_url: str = ""
    task_timeout_ms: int = 3600000  # 1 hour task timeout
    streaming_enabled: bool = False


class YuanbaoConfig(BaseChannelConfig):
    """Tencent Yuanbao (元宝) channel config.

    Connects to Yuanbao bot platform via protobuf WebSocket with
    sign-token authentication. Supports C2C and group messaging.
    """

    app_id: str = ""
    app_secret: str = ""
    api_domain: str = "bot.yuanbao.tencent.com"
    # Custom WebSocket gateway (empty = official wss endpoint).
    ws_url: str = ""
    media_dir: Optional[str] = None
    accept_bot_messages: bool = False


class WeChatConfig(BaseChannelConfig):
    """WeChat (iLink Bot) personal account channel config.

    bot_token:              Bearer token obtained after QR code login.
    bot_token_file:         Path to persist/load the bot_token
                            (default <workspace>/wechat/wechat_bot_token).
    base_url:               iLink API base URL (leave empty to use default).
    media_dir:              Local directory for downloaded media files.
    message_merge_enabled:  When True, merge multiple outgoing text messages
                            within a single request to reduce message count
                            (mitigates the 10-message context_token limit).
    message_merge_delay_ms: Controls merge behaviour when merging is enabled.
                            0  → merge ALL text messages and send once at the
                                 end of the request (maximum savings).
                            >0 → buffer messages for this many milliseconds;
                                 if no new message arrives within the window
                                 the buffer is flushed (adjacent-merge mode).
    """

    bot_token: str = ""
    bot_token_file: str = ""
    base_url: str = ""
    media_dir: Optional[str] = None
    message_merge_enabled: bool = False
    message_merge_delay_ms: Optional[int] = 0


class SlackConfig(BaseChannelConfig):
    """Slack channel: Socket Mode connection with edit-in-place streaming.

    Uses slack-bolt AsyncSocketModeHandler (aiohttp WebSocket) to connect
    to a single Slack workspace. Supports incremental message rendering
    via chat.postMessage + chat.update (edit-in-place) when streaming is
    enabled.
    """

    bot_token: str = ""
    app_token: str = ""
    bot_prefix: str = ""
    proxy: Optional[str] = None
    streaming_enabled: bool = False
    require_mention: bool = True
    media_dir: Optional[str] = None
    dm_policy: str = "open"
    group_policy: str = "open"
    allow_from: Optional[list] = None
    deny_message: str = ""
    access_control_dm: bool = False
    access_control_group: bool = False
    dm_disabled: bool = False
    group_disabled: bool = False


class ChannelConfig(BaseModel):
    """Built-in channel configs; extra keys allowed for plugin channels."""

    model_config = ConfigDict(extra="allow")

    imessage: IMessageChannelConfig = IMessageChannelConfig()
    discord: DiscordConfig = DiscordConfig()
    dingtalk: DingTalkConfig = DingTalkConfig()
    feishu: FeishuConfig = FeishuConfig()
    qq: QQConfig = QQConfig()
    telegram: TelegramConfig = TelegramConfig()
    mattermost: MattermostConfig = MattermostConfig()
    mqtt: MQTTConfig = MQTTConfig()
    console: ConsoleConfig = ConsoleConfig()
    matrix: MatrixConfig = MatrixConfig()
    voice: VoiceChannelConfig = VoiceChannelConfig()
    sip: SIPChannelConfig = SIPChannelConfig()
    wecom: WecomConfig = WecomConfig()
    xiaoyi: XiaoYiConfig = XiaoYiConfig()
    yuanbao: YuanbaoConfig = YuanbaoConfig()
    wechat: WeChatConfig = WeChatConfig()
    slack: SlackConfig = SlackConfig()
    onebot: OneBotConfig = OneBotConfig()

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_weixin_key(cls, data: Any) -> Any:
        """One-shot migration: legacy ``weixin`` key -> canonical ``wechat``.

        Older config files used ``weixin`` as the WeChat channel key. The
        canonical key is now ``wechat``. When an old config is loaded we
        rename the key in-place so validation succeeds. The on-disk file is
        rewritten by ``load_config`` right after validation (see utils.py).
        """
        if isinstance(data, dict) and "weixin" in data:
            data = dict(data)
            legacy = data.pop("weixin")
            if "wechat" not in data:
                data["wechat"] = legacy
        return data


class LastApiConfig(BaseModel):
    host: Optional[str] = None
    port: Optional[int] = None


class ActiveHoursConfig(BaseModel):
    """Optional active window for heartbeat (e.g. 08:00–22:00)."""

    start: str = "08:00"
    end: str = "22:00"


class HeartbeatConfig(BaseModel):
    """Heartbeat: run agent with HEARTBEAT.md as query at interval."""

    model_config = {"populate_by_name": True}

    enabled: bool = Field(default=False, description="Whether heartbeat is on")
    every: str = Field(default=HEARTBEAT_DEFAULT_EVERY)
    target: str = Field(default=HEARTBEAT_DEFAULT_TARGET)
    timeout_seconds: int = Field(
        default=HEARTBEAT_DEFAULT_TIMEOUT_SECONDS,
        ge=1,
        le=HEARTBEAT_MAX_TIMEOUT_SECONDS,
        alias="timeoutSeconds",
        description="Maximum seconds for one heartbeat execution",
    )
    active_hours: Optional[ActiveHoursConfig] = Field(
        default=None,
        alias="activeHours",
    )


class AgentsDefaultsConfig(BaseModel):
    heartbeat: Optional[HeartbeatConfig] = None


class AutoMemorySearchConfig(BaseModel):
    """Auto memory search configuration."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = Field(
        default=False,
        description="Whether to auto search memory on every turn",
    )

    max_results: int = Field(
        default=2,
        ge=1,
        description=(
            "Maximum number of results to return when auto memory"
            " search is enabled"
        ),
    )


EmbeddingBackend = Literal[
    "openai",
    "dashscope",
    "dashscope_multimodal",
    "gemini",
    "ollama",
]


class EmbeddingModelConfig(BaseModel):
    """Embedding model configuration."""

    model_config = ConfigDict(extra="ignore")

    backend: EmbeddingBackend = Field(
        default="openai",
        description="Embedding backend (openai, etc.)",
    )
    api_key: str = Field(
        default="",
        description="API key for embedding provider",
    )
    base_url: str = Field(default="", description="Base URL for embedding API")
    model_name: str = Field(default="", description="Embedding model name")
    dimensions: int = Field(
        default=1024,
        ge=1,
        description="Embedding dimensions",
    )
    enable_cache: bool = Field(
        default=True,
        description="Whether to enable embedding cache",
    )
    use_dimensions: bool = Field(
        default=False,
        description="Whether to use custom dimensions",
    )
    max_cache_size: int = Field(
        default=10000,
        ge=1,
        description="Maximum cache size",
    )
    max_input_length: int = Field(
        default=8192,
        ge=1,
        description="Maximum input length for embedding",
    )
    max_batch_size: int = Field(
        default=10,
        ge=1,
        description="Maximum batch size for embedding",
    )
    health_check_timeout: float = Field(
        default=15.0,
        gt=0,
        le=300,
        description=(
            "Per-attempt timeout in seconds for embedding connection tests "
            "and ReMe startup health checks"
        ),
    )


class RerankerConfig(BaseModel):
    """Reranker model configuration for post-search reordering."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = Field(
        default=False,
        description=(
            "Whether to enable reranker for memory search reordering"
        ),
    )
    api_key: str = Field(
        default="",
        description="API key for reranker provider",
    )
    base_url: str = Field(
        default="",
        description=(
            "Base URL for reranker API (SiliconFlow: "
            "https://api.siliconflow.cn/v1)"
        ),
    )
    model_name: str = Field(
        default="",
        description="Reranker model name (e.g. BAAI/bge-reranker-v2-m3)",
    )
    candidate_multiplier: int = Field(
        default=3,
        ge=1,
        description=(
            "Over-fetch multiplier: search N x multiplier candidates, "
            "rerank, then return top-N"
        ),
    )
    timeout: float = Field(
        default=10.0,
        ge=1.0,
        description="Reranker API timeout in seconds",
    )


class ReMeLightMemoryConfig(BaseModel):
    """ReMeLight memory manager configuration."""

    model_config = ConfigDict(extra="ignore")

    metadata_dir: str = Field(
        default="mem_metadata",
        description="Subdirectory for ReMe persistent state",
    )
    session_dir: str = Field(
        default="mem_session",
        description=(
            "Subdirectory for ReMe source conversation logs used by "
            "auto-memory"
        ),
    )
    mem_session_dir: str = Field(
        default="mem_agent",
        description="Subdirectory for ReMe internal memory-agent sessions",
    )
    resource_dir: str = Field(
        default="resource",
        description="Subdirectory for external assets",
    )
    daily_dir: str = Field(
        default="memory",
        description="Subdirectory for daily memory",
    )
    digest_dir: str = Field(
        default="digest",
        description="Subdirectory for digest memory",
    )
    inbox_push_enabled: bool | None = Field(
        default=None,
        exclude=True,
        description="Deprecated shared inbox notification switch",
    )
    auto_memory_inbox_push_enabled: bool = Field(
        default=True,
        description=(
            "Whether to push auto-memory changes and failures to the inbox"
        ),
    )
    auto_dream_inbox_push_enabled: bool = Field(
        default=True,
        description=(
            "Whether to push auto-dream changes and failures to the inbox"
        ),
    )
    daily_paper_inbox_push_enabled: bool = Field(
        default=True,
        description="Whether to push Daily Paper results to the inbox",
    )
    auto_fin_inbox_push_enabled: bool = Field(
        default=True,
        description="Whether to push Auto Fin results to the inbox",
    )

    auto_memory_interval: int | None = Field(
        default=5,
        description="Auto memory every N user queries. 1 means auto "
        "memory after every user query, 2 means every 2 queries, etc. "
        "None or <= 0 disables periodic auto memory. WARNING: Setting "
        "too small (e.g., 1-3) may cause high token usage and heavy "
        "background task burden.",
    )

    auto_memory_include_images: bool = Field(
        default=False,
        description=(
            "Include conversation images in auto-memory when the memory "
            "model has confirmed image-input support"
        ),
    )

    auto_memory_generate_tags: bool = Field(
        default=False,
        description="Generate entity tags after auto-memory writes a note",
    )

    dream_cron_enabled: bool = Field(
        default=True,
        description=(
            "Whether to enable the dream-based memory optimization job"
        ),
    )

    dream_cron: str = Field(
        default="0 23 * * *",
        description=(
            "Cron expression for dream-based memory optimization job "
            "(use dream_cron_enabled to enable/disable). Scheduled runs "
            "start after a random delay of 0 to 60 seconds."
        ),
    )

    daily_paper_cron_enabled: bool = Field(
        default=False,
        description="Whether to enable the scheduled Daily Paper job",
    )

    daily_paper_cron: str = Field(
        default="0 9 * * *",
        description=(
            "Cron expression for Daily Paper generation "
            "(use daily_paper_cron_enabled to enable/disable)"
        ),
    )

    daily_paper_use_hf_mirror: bool = Field(
        default=False,
        description="Whether Daily Paper uses the Hugging Face mirror",
    )

    daily_paper_topics: str = Field(
        default="",
        description="Topics to prioritize when selecting Daily Paper papers",
    )

    auto_fin_cron_enabled: bool = Field(
        default=False,
        description="Whether to enable the scheduled Auto Fin job",
    )

    auto_fin_cron: str = Field(
        default="0 18 * * *",
        description=(
            "Cron expression for Auto Fin generation "
            "(use auto_fin_cron_enabled to enable/disable)"
        ),
    )

    auto_fin_topics: str = Field(
        default="gold,robotics,semiconductors",
        description="Comma-separated topics used to filter CLS news",
    )

    auto_fin_window_hours: float = Field(
        default=24,
        ge=1,
        le=AUTO_FIN_MAX_WINDOW_HOURS,
        allow_inf_nan=False,
        description=(
            "Rolling number of hours of CLS news to analyze; "
            f"must be between 1 and {AUTO_FIN_MAX_WINDOW_HOURS}"
        ),
    )

    auto_memory_search_config: AutoMemorySearchConfig = Field(
        default_factory=AutoMemorySearchConfig,
    )

    embedding_model_config: EmbeddingModelConfig = Field(
        default_factory=EmbeddingModelConfig,
    )

    reranker_config: RerankerConfig = Field(
        default_factory=RerankerConfig,
    )

    memory_model: ModelSlotConfig | None = Field(
        default=None,
        description=(
            "Optional model slot for memory-writing LLM jobs (auto-memory, "
            "auto-dream, Daily Paper, Auto Fin). Accepts an object with "
            "provider_id/model, or a bare model-name string that inherits "
            "the main model's provider. Object form is canonical. When "
            "unset, the agent's main model is used."
        ),
    )

    needs_reindex: bool = Field(
        default=False,
        description=(
            "Whether the memory index must be rebuilt after an embedding "
            "vector-space change"
        ),
    )

    pending_reindex_embedding_config: EmbeddingModelConfig | None = Field(
        default=None,
        description=(
            "Last indexed embedding configuration available for undo while "
            "a vector-space change is pending"
        ),
    )

    memory_search_enabled: bool = Field(
        default=True,
        description="Whether to expose the memory_search tool to the agent",
    )

    @field_validator("memory_model", mode="before")
    @classmethod
    def parse_memory_model_slot(cls, value: Any) -> Any:
        """Accept object slots or bare model-name strings."""
        if isinstance(value, str):
            return ModelSlotConfig(model=value.strip())
        return value

    @field_validator("dream_cron", "daily_paper_cron", "auto_fin_cron")
    @classmethod
    def validate_service_cron(cls, value: str) -> str:
        """Reject expressions that the runtime scheduler cannot install."""
        if not value.strip():
            # Preserve compatibility with legacy configs that used an empty
            # dream cron to disable scheduling before the explicit switches.
            return value
        try:
            CronTrigger.from_crontab(value)
        except ValueError as exc:
            raise ValueError(f"Invalid cron expression: {value!r}") from exc
        return value

    @model_validator(mode="after")
    def validate_enabled_auto_fin_cron(self) -> "ReMeLightMemoryConfig":
        """Require a schedule whenever the Auto Fin job is enabled."""
        if self.auto_fin_cron_enabled and not self.auto_fin_cron.strip():
            raise ValueError(
                "auto_fin_cron must not be empty when "
                "auto_fin_cron_enabled is true",
            )
        return self

    @model_validator(mode="before")
    @classmethod
    def migrate_shared_inbox_switch(cls, values: Any) -> Any:
        """Use the legacy shared switch for notification fields not yet set."""
        if not isinstance(values, dict) or "inbox_push_enabled" not in values:
            return values
        migrated = dict(values)
        legacy_value = bool(values["inbox_push_enabled"])
        for field_name in (
            "auto_memory_inbox_push_enabled",
            "auto_dream_inbox_push_enabled",
            "daily_paper_inbox_push_enabled",
            "auto_fin_inbox_push_enabled",
        ):
            migrated.setdefault(field_name, legacy_value)
        return migrated


class ContextCompactConfig(BaseModel):
    """Context compaction configuration."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = Field(
        default=True,
        description="Whether to enable automatic context compaction",
    )

    compact_threshold_ratio: float = Field(
        default=0.8,
        ge=0.1,
        le=0.9,
        description=(
            "Compaction trigger threshold ratio: compaction is triggered when "
            "the context length reaches this fraction of max_input_length"
        ),
    )

    reserve_threshold_ratio: float = Field(
        default=0.1,
        gt=0,
        le=0.3,
        description=(
            "Context reserve threshold ratio: the most recent fraction of the "
            "context is preserved after compaction to maintain continuity"
        ),
    )


class ToolResultPruningConfig(BaseModel):
    """Tool result pruning configuration."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = Field(
        default=True,
        description="Whether to enable tool result pruning",
    )

    pruning_recent_n: int = Field(
        default=2,
        ge=1,
        le=10,
        description=(
            "Number of recent tool-result-bearing messages to keep at the "
            "recent preview byte limit. Scroll keeps all live previews at "
            "this limit until pressure-driven pointer folding is required."
        ),
    )

    pruning_old_msg_max_bytes: int = Field(
        default=3000,
        ge=100,
        description=(
            "Older tool-result preview byte limit for non-Scroll context "
            "strategies. Scroll does not use a fixed old-result size "
            "threshold; it folds recoverable results only while the rebuilt "
            "context remains under pressure."
        ),
    )

    pruning_recent_msg_max_bytes: int = Field(
        default=50000,
        ge=1000,
        description=(
            "Byte threshold for tool result previews before they enter the "
            "agent context and while they remain recent."
        ),
    )

    offload_retention_days: int = Field(
        default=30,
        ge=1,
        le=365,
        description=(
            "Number of days to retain complete archived tool result files "
            "after their latest publication or reuse. "
            "This lifetime is independent of Scroll history retention; after "
            "expiry, history may still contain the bounded preview but not "
            "the complete artifact."
        ),
    )

    tool_results_cache: str = Field(
        default="tool_results",
        description="Directory name for tool result cache files "
        "relative to working_dir",
    )

    exempt_file_extensions: List[str] = Field(
        default_factory=lambda: [".md"],
        description=(
            "File extensions exempt from tool result pruning. "
            "Tool results for read_file operations on these file types "
            "will use recent_max_bytes instead of old_max_bytes."
        ),
    )

    exempt_tool_names: List[str] = Field(
        default_factory=lambda: ["chat_with_agent"],
        description=(
            "Tool names exempt from tool result pruning. "
            "Tool results from these tools will use recent_max_bytes "
            "instead of old_max_bytes."
        ),
    )


class ScrollContextConfig(BaseModel):
    """Scroll (retrieval-driven) context manager configuration.

    Only consulted when ``LightContextConfig.strategy == "scroll"``. The
    durable recall projection lives in each conversation database. Evicted
    turns fold into an in-context eviction index, recallable from the
    sandboxed ``recall_history_python`` REPL.
    """

    model_config = ConfigDict(extra="ignore")

    db_filename: str = Field(
        default="history.db",
        description=(
            "Legacy history SQLite path used only as a migration source."
        ),
    )

    @field_validator("db_filename")
    @classmethod
    def validate_db_filename(cls, value: str) -> str:
        """Normalize the configured durable history filename."""
        return normalize_history_db_filename(value)

    tool_output_token_cap: int = Field(
        default=3000,
        ge=100,
        exclude=True,
        description=(
            "Deprecated scroll-only tool result cap. Tool output sizing is "
            "handled by tool_result_pruning_config. Excluded when saving so "
            "legacy configurations migrate on their next write."
        ),
    )

    repl_timeout_s: int = Field(
        default=300,
        ge=1,
        description=(
            "Per-call timeout for the recall_history_python REPL tool."
        ),
    )

    summary_timeout_seconds: float = Field(
        default=300.0,
        gt=0,
        allow_inf_nan=False,
        description=(
            "Total continuation-summary timeout in seconds, including input "
            "preparation, generation, validation and one quality retry. "
            "Increase for slow reasoning models or long conversations."
        ),
    )

    history_retention_days: int = Field(
        default=30,
        ge=0,
        description=(
            "Days of durable history to keep; rows older than this are "
            "purged automatically on startup and on agent teardown. Default "
            "30 keeps roughly the last month. Set 0 to keep history forever "
            "(unbounded growth — only the capacity warning fires)."
        ),
    )

    allow_unsandboxed: bool = Field(
        default=False,
        description=(
            "UNSAFE escape hatch. The recall_history_python recall REPL runs "
            "model-authored Python and is only isolated by the sandbox; the "
            "sandbox config is injected by the governance layer. When that "
            "layer is degraded the tool fails closed and refuses to run. Set "
            "this to true to run the REPL with NO isolation (arbitrary host "
            "code as the agent user) — trusted local/dev use only."
        ),
    )

    offload_dialog: bool = Field(
        default=False,
        description=(
            "Also archive evicted turns to legacy ``dialog/{date}.jsonl`` "
            "files. Off by default: the conversation database is already "
            "the full record, so dialog files are a redundant opt-in for "
            "external consumers. When on, dialog is written on every "
            "eviction AND on /clear, /new, /compact; when off, scroll never "
            "writes dialog anywhere."
        ),
    )


class VisualCompactConfig(BaseModel):
    """User-facing visual compact settings."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        default=False,
        description="Enable request-time text-to-image compression.",
    )
    effort: Literal["low", "medium", "high"] = Field(
        default="low",
        description=(
            "Visual compression intensity. Higher effort places more eligible "
            "context in each image while preserving the same safety policy."
        ),
    )


class DecisionCompactConfig(BaseModel):
    """Optional recoverable tool-result compaction with a decision model."""

    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    enabled: bool = False
    drop_threshold: float = Field(default=0.1, ge=0, le=1)
    preserve_recent_messages: int = Field(default=6, ge=0)
    preview_chars: int = Field(default=300, ge=0)
    total_timeout_seconds: float = Field(default=30, gt=0, le=300)
    max_state_tokens: int = Field(default=25000, gt=0)
    max_request_tokens: int = Field(default=30000, gt=0)
    evidence_chars: int = Field(default=2000, gt=0)
    max_concurrency: int = Field(default=4, ge=1, le=32)


class LightContextConfig(BaseModel):
    """Light context manager configuration."""

    model_config = ConfigDict(extra="ignore")

    strategy: Literal["native", "scroll"] = Field(
        default="scroll",
        description=(
            "Context management strategy. 'native' = AgentScope compression; "
            "'scroll' = retrieval-driven per-conversation recall projection "
            "plus an eviction index and sandboxed recall REPL (the default)."
        ),
    )

    dialog_path: str = Field(
        default="dialog",
        description="Path for dialog persistence to jsonl files "
        "relative to working_dir.",
    )

    token_count_estimate_divisor: float = Field(
        default=4,
        ge=2,
        le=5,
        description=(
            "Divisor for byte-based token estimation (byte_len / divisor)"
        ),
    )

    context_compact_config: ContextCompactConfig = Field(
        default_factory=ContextCompactConfig,
    )
    tool_result_pruning_config: ToolResultPruningConfig = Field(
        default_factory=ToolResultPruningConfig,
    )
    scroll_config: ScrollContextConfig = Field(
        default_factory=ScrollContextConfig,
    )
    decision_compact_config: DecisionCompactConfig = Field(
        default_factory=DecisionCompactConfig,
    )
    visual_compact_config: VisualCompactConfig = Field(
        default_factory=VisualCompactConfig,
    )

    @model_validator(mode="after")
    def warn_deprecated_scroll_tool_cap(self) -> "LightContextConfig":
        """Warn once when the removed scroll-only tool cap is configured."""
        global _legacy_scroll_tool_cap_warned
        configured = (
            "tool_output_token_cap" in self.scroll_config.model_fields_set
        )
        if configured and not _legacy_scroll_tool_cap_warned:
            _legacy_scroll_tool_cap_warned = True
            logger.warning(
                "scroll_config.tool_output_token_cap is deprecated and "
                "ignored; use tool_result_pruning_config."
                "pruning_recent_msg_max_bytes instead (bytes, not tokens)",
            )
        return self


class AutoTitleConfig(BaseModel):
    """Async chat-title generation configuration.

    The console handler creates each new chat with a placeholder name bounded
    to 500 characters and spawns a background task that asks the active
    LLM for a concise title. Each new chat costs one short extra LLM
    call; flip ``enabled`` to ``False`` to keep the placeholder and
    avoid the spend.
    """

    model_config = ConfigDict(extra="ignore")

    enabled: bool = Field(
        default=True,
        description=(
            "Generate a chat title via the active LLM after the first "
            "user message. Disable to keep the placeholder "
            "and skip the extra per-chat LLM call."
        ),
    )

    timeout_seconds: float = Field(
        default=30.0,
        ge=1.0,
        description=(
            "Hard timeout for the title-generation LLM call. The "
            "background task is swallowed if this fires, leaving the "
            "placeholder name in place."
        ),
    )


class DoomLoopStageConfig(BaseModel):
    """One escalation stage in doom loop detection."""

    after: int = Field(
        ge=1,
        description=("Trigger after N consecutive repetitions"),
    )
    action: str = Field(
        default="modify_prompt",
        description=("Action when triggered: " "'modify_prompt' or 'stop'"),
    )
    prompt: str = Field(
        default="",
        description=("Warning text (modify_prompt) " "or stop reason (stop)"),
    )


class DoomLoopConfig(BaseModel):
    """Doom loop detection configuration."""

    enabled: bool = Field(
        default=True,
        description="Enable doom loop detection",
    )
    window_size: int = Field(
        default=3,
        ge=2,
        description=("Sliding window size for " "repetition detection"),
    )
    similarity_threshold: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description=(
            "Similarity threshold to consider " "calls as repetitive"
        ),
    )
    stages: List[DoomLoopStageConfig] = Field(
        default_factory=lambda: [
            DoomLoopStageConfig(
                after=3,
                action="modify_prompt",
                prompt=(
                    "[WARNING] Repetitive pattern "
                    "detected. You are repeating "
                    "similar actions without "
                    "progress. Try a completely "
                    "different approach."
                ),
            ),
            DoomLoopStageConfig(
                after=4,
                action="stop",
                prompt=(
                    "Doom loop: agent stuck "
                    "after 4 consecutive "
                    "repetitions"
                ),
            ),
        ],
        description=("Escalation stages (sorted by after)"),
    )
    in_loop_modes: bool = Field(
        default=False,
        description=("Also run during /goal and " "/mission loop modes"),
    )


class IterationGateConfig(BaseModel):
    """Standalone iteration gate configuration."""

    enabled: bool = Field(
        default=True,
        description="Enable iteration limit",
    )
    max_iterations: Optional[int] = Field(
        default=None,
        ge=1,
        le=500,
        description=(
            "Maximum loop turns before stopping. "
            "Falls back to AgentsRunningConfig.max_iters "
            "when not set (legacy compat)."
        ),
    )


class RubricGateConfig(BaseModel):
    """Completion check gate configuration.

    Prevents premature agent stop when the LLM
    outputs text-only responses without tool calls.
    """

    enabled: bool = Field(
        default=False,
        description=(
            "Enable completion check to prevent "
            "early stop on text-only responses"
        ),
    )
    use_decision_model: bool = False
    prompt: str = Field(
        default=(
            "You did not call any tool in the "
            "last turn. If the task is truly "
            "complete, confirm it. Otherwise, "
            "continue working with tool calls."
        ),
        description=(
            "Prompt injected when the agent " "produces a text-only response"
        ),
    )
    max_interventions: int = Field(
        default=1,
        ge=1,
        le=10,
        description=(
            "Max times to re-prompt per loop " "turn to avoid infinite retries"
        ),
    )
    in_loop_modes: bool = Field(
        default=False,
        description=("Also run during /goal and " "/mission loop modes"),
    )


class GateInstanceConfig(BaseModel):
    """One built-in gate configured in a custom loop mode."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9_-]*$",
    )
    type: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9_]*$",
    )
    enabled: bool = True
    params: Dict[str, Any] = Field(default_factory=dict)


class CustomLoopModeConfig(BaseModel):
    """A saved custom loop mode made from built-in gates."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9_-]*$",
    )
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    slash_command: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9_-]*$",
    )
    enabled: bool = False
    gates: List[GateInstanceConfig] = Field(
        default_factory=list,
        max_length=20,
    )

    @field_validator("name", mode="before")
    @classmethod
    def strip_display_name(cls, value: Any) -> Any:
        """Strip display names before length and uniqueness validation."""
        if isinstance(value, str):
            return value.strip()
        return value

    @model_validator(mode="after")
    def validate_pipeline(self) -> "CustomLoopModeConfig":
        """Reject ambiguous or unsafe pipeline shapes."""
        gate_ids = [gate.id for gate in self.gates]
        if len(gate_ids) != len(set(gate_ids)):
            raise ValueError("Gate instance IDs must be unique")

        gate_types = [gate.type for gate in self.gates if gate.enabled]
        if len(gate_types) != len(set(gate_types)):
            raise ValueError("Gate types cannot be repeated")
        from ..loop.catalog import get_gate_catalog

        get_gate_catalog().validate_exclusive_groups(gate_types)
        if self.enabled and not gate_types:
            raise ValueError("Enabled custom modes require an enabled gate")
        return self


def normalize_custom_loop_mode_name(name: str) -> str:
    """Return the canonical value used for custom mode name uniqueness."""
    return name.strip().casefold()


class GoalLoopModeConfig(BaseModel):
    """Editable values for the fixed built-in Goal pipeline."""

    max_iterations: int = Field(default=20, ge=1, le=500)
    max_tokens: int = Field(default=0, ge=-1)


class MissionLoopModeConfig(BaseModel):
    """Editable values for the fixed built-in Mission pipeline."""

    max_iterations: int = Field(default=20, ge=1, le=100)
    max_retries_per_story: int = Field(default=3, ge=0, le=10)
    default_verification_instructions: str = Field(
        default="",
        max_length=4000,
    )
    default_verify_command: str = Field(default="", max_length=2000)


class LoopConfig(BaseModel):
    """Loop engineering configuration."""

    iteration: IterationGateConfig = Field(
        default_factory=IterationGateConfig,
        description="Iteration limit settings",
    )
    doom_loop: DoomLoopConfig = Field(
        default_factory=DoomLoopConfig,
        description="Repetition protection settings",
    )
    rubric: RubricGateConfig = Field(
        default_factory=RubricGateConfig,
        description="Completion check settings",
    )
    goal: GoalLoopModeConfig = Field(
        default_factory=GoalLoopModeConfig,
        description="Fixed Goal mode gate values",
    )
    mission: MissionLoopModeConfig = Field(
        default_factory=MissionLoopModeConfig,
        description="Fixed Mission mode gate values",
    )
    custom_modes: List[CustomLoopModeConfig] = Field(
        default_factory=list,
        max_length=20,
        description="User-defined loop modes built from built-in gates",
    )

    @model_validator(mode="after")
    def validate_custom_modes(self) -> "LoopConfig":
        """Keep custom mode identity and commands unambiguous."""
        mode_ids = [mode.id for mode in self.custom_modes]
        if len(mode_ids) != len(set(mode_ids)):
            raise ValueError("Custom loop mode IDs must be unique")
        commands = [mode.slash_command for mode in self.custom_modes]
        if len(commands) != len(set(commands)):
            raise ValueError("Custom loop slash commands must be unique")
        names = [
            normalize_custom_loop_mode_name(mode.name)
            for mode in self.custom_modes
        ]
        if len(names) != len(set(names)):
            raise ValueError("Custom loop mode names must be unique")

        from ..loop.catalog import get_gate_catalog

        catalog = get_gate_catalog()
        for mode in self.custom_modes:
            for gate in mode.gates:
                catalog.validate_params(gate.type, gate.params)
        return self


def _sanitize_custom_loop_modes(
    data: Dict[str, Any],
    agent_id: str,
) -> None:
    """Skip invalid saved custom modes before profile validation.

    Custom Loop Modes are optional extensions. One stale or malformed mode
    must not make the entire Agent profile unavailable.
    """
    running = data.get("running")
    if not isinstance(running, dict):
        return
    loop = running.get("loop")
    if not isinstance(loop, dict):
        return
    raw_modes = loop.get("custom_modes")
    if raw_modes is None:
        return
    if not isinstance(raw_modes, list):
        logger.warning(
            "Agent '%s' custom Loop Modes were ignored: expected a list",
            sanitize_log_value(agent_id),
        )
        loop["custom_modes"] = []
        return

    from ..loop.catalog import get_gate_catalog

    catalog = get_gate_catalog()
    valid_modes: List[Dict[str, Any]] = []
    mode_ids: Set[str] = set()
    commands: Set[str] = set()
    names: Set[str] = set()
    for index, raw_mode in enumerate(raw_modes):
        if len(valid_modes) >= 20:
            logger.warning(
                "Agent '%s' custom Loop Mode at index %d was skipped: "
                "the maximum of 20 valid modes was reached",
                sanitize_log_value(agent_id),
                index,
            )
            continue
        try:
            mode = CustomLoopModeConfig.model_validate(raw_mode)
            for gate in mode.gates:
                catalog.validate_params(gate.type, gate.params)
        except (TypeError, ValueError) as exc:
            logger.warning(
                "Agent '%s' custom Loop Mode at index %d was skipped: %s",
                sanitize_log_value(agent_id),
                index,
                sanitize_log_value(exc),
            )
            continue

        normalized_name = normalize_custom_loop_mode_name(mode.name)
        if (
            mode.id in mode_ids
            or mode.slash_command in commands
            or normalized_name in names
        ):
            logger.warning(
                "Agent '%s' duplicate custom Loop Mode '%s' was skipped",
                sanitize_log_value(agent_id),
                sanitize_log_value(mode.id),
            )
            continue
        mode_ids.add(mode.id)
        commands.add(mode.slash_command)
        names.add(normalized_name)
        valid_modes.append(mode.model_dump(exclude_none=True))

    loop["custom_modes"] = valid_modes


def _sanitize_loop_config(
    data: Dict[str, Any],
    agent_id: str,
) -> None:
    """Keep invalid optional Loop data from blocking Agent startup."""
    running = data.get("running")
    if not isinstance(running, dict) or "loop" not in running:
        return
    if not isinstance(running["loop"], dict):
        logger.warning(
            "Agent '%s' Loop configuration was invalid; using defaults",
            sanitize_log_value(agent_id),
        )
        running["loop"] = LoopConfig().model_dump(exclude_none=True)
        return

    _sanitize_custom_loop_modes(data, agent_id)
    try:
        validated = LoopConfig.model_validate(running["loop"])
    except (TypeError, ValueError) as exc:
        logger.warning(
            "Agent '%s' Loop configuration was invalid; using defaults: %s",
            sanitize_log_value(agent_id),
            sanitize_log_value(exc),
        )
        running["loop"] = LoopConfig().model_dump(exclude_none=True)
        return
    running["loop"] = validated.model_dump(exclude_none=True)


class AgentsRunningConfig(BaseModel):
    """Agent runtime behavior configuration."""

    model_config = ConfigDict(extra="ignore")

    max_iters: int = Field(
        default=100,
        ge=1,
        description=(
            "Maximum number of reasoning-acting iterations for ReAct agent"
        ),
    )

    loop: LoopConfig = Field(
        default_factory=LoopConfig,
        description="Loop engineering configuration",
    )

    llm_retry_enabled: bool = Field(
        default_factory=lambda: EnvVarLoader.get_int(
            "QWENPAW_LLM_MAX_RETRIES",
            3,
            min_value=0,
        )
        > 0,
        description="Whether to auto-retry transient LLM API errors",
    )

    llm_max_retries: int = Field(
        default_factory=lambda: EnvVarLoader.get_int(
            "QWENPAW_LLM_MAX_RETRIES",
            3,
            min_value=1,
        ),
        ge=1,
        description="Maximum retry attempts for transient LLM API errors",
    )

    llm_backoff_base: float = Field(
        default_factory=lambda: EnvVarLoader.get_float(
            "QWENPAW_LLM_BACKOFF_BASE",
            1.0,
            min_value=0.1,
        ),
        ge=0.1,
        description="Base delay in seconds for exponential LLM retry backoff",
    )

    llm_backoff_cap: float = Field(
        default_factory=lambda: EnvVarLoader.get_float(
            "QWENPAW_LLM_BACKOFF_CAP",
            10.0,
            min_value=0.5,
        ),
        ge=0.5,
        description=(
            "Maximum delay cap in seconds for LLM retry backoff; "
            "must be greater than or equal to the base delay"
        ),
    )

    llm_max_concurrent: int = Field(
        default_factory=lambda: EnvVarLoader.get_int(
            "QWENPAW_LLM_MAX_CONCURRENT",
            10,
            min_value=1,
        ),
        ge=1,
        description=(
            "Maximum number of concurrent in-flight LLM calls. "
            "Shared across all agents; only the first initialization wins."
        ),
    )

    llm_max_qpm: int = Field(
        default_factory=lambda: EnvVarLoader.get_int(
            "QWENPAW_LLM_MAX_QPM",
            600,
            min_value=0,
        ),
        ge=0,
        description=(
            "Maximum queries per minute (60-second sliding window). "
            "New requests that would exceed this limit wait before being "
            "dispatched — proactively preventing 429s. 0 = disabled."
        ),
    )

    llm_rate_limit_pause: float = Field(
        default_factory=lambda: EnvVarLoader.get_float(
            "QWENPAW_LLM_RATE_LIMIT_PAUSE",
            5.0,
            min_value=1.0,
        ),
        ge=1.0,
        description=(
            "Default pause duration (seconds) applied globally when a 429 "
            "rate-limit response is received."
        ),
    )

    llm_rate_limit_jitter: float = Field(
        default_factory=lambda: EnvVarLoader.get_float(
            "QWENPAW_LLM_RATE_LIMIT_JITTER",
            1.0,
            min_value=0.0,
        ),
        ge=0.0,
        description=(
            "Random jitter range (seconds) added on top of the pause so "
            "concurrent waiters stagger their wake-up."
        ),
    )

    llm_acquire_timeout: float = Field(
        default_factory=lambda: EnvVarLoader.get_float(
            "QWENPAW_LLM_ACQUIRE_TIMEOUT",
            300.0,
            min_value=10.0,
        ),
        ge=10.0,
        description=(
            "Maximum time (seconds) a caller waits to acquire a rate-limiter "
            "slot before giving up with an error."
        ),
    )

    shell_command_timeout: float = Field(
        default=60.0,
        ge=1.0,
        description=(
            "Default timeout in seconds for execute_shell_command. "
            "The LLM may still override this per-call via the timeout "
            "parameter."
        ),
    )

    shell_command_executable: str = Field(
        default="",
        description=(
            "Path to the shell used by execute_shell_command. "
            "Linux/macOS: e.g. /bin/bash, /bin/zsh. "
            "Windows: supports powershell.exe, pwsh.exe, or POSIX-like "
            "shells such as Git Bash. "
            "When empty, falls back to the $SHELL environment variable, "
            "then to the platform default (/bin/sh on Unix, cmd.exe on "
            "Windows)."
        ),
    )

    @model_validator(mode="after")
    def validate_llm_retry_backoff(self) -> "AgentsRunningConfig":
        """Validate LLM retry backoff relationships."""
        if self.llm_backoff_cap < self.llm_backoff_base:
            raise ConfigurationException(
                config_key="llm_backoff",
                message=(
                    "llm_backoff_cap must be greater than or equal to "
                    "llm_backoff_base"
                ),
            )
        return self

    max_input_length: int = Field(
        default=128 * 1024,  # 128K = 131072 tokens
        ge=1000,
        description=(
            "Maximum input length (tokens) for the model context window"
        ),
    )

    history_max_length: int = Field(
        default=10000,
        ge=1000,
        description="Maximum length for /history command output",
    )

    context_manager_backend: str = Field(default="light")

    light_context_config: LightContextConfig = Field(
        default_factory=LightContextConfig,
    )

    auto_title_config: AutoTitleConfig = Field(
        default_factory=AutoTitleConfig,
        description=(
            "Async chat-title generation toggle and timeout. See "
            "AutoTitleConfig."
        ),
    )

    memory_manager_backend: str = Field(default="remelight")

    memory_backend_configs: Dict[str, Dict[str, Any]] = Field(
        default_factory=dict,
        description=(
            "Opaque per-agent configuration owned and validated by memory "
            "backend plugins"
        ),
    )

    reme_light_memory_config: ReMeLightMemoryConfig = Field(
        default_factory=ReMeLightMemoryConfig,
    )

    daily_memory_dir: str = Field(
        default="memory",
        description="Dir name to daily summary file",
    )

    approval_level: Optional[str] = Field(
        default=None,
        description=(
            "Tool execution security level (proxied from agent profile): "
            "STRICT, SMART, AUTO, or OFF.  When set via running-config API, "
            "the value is written back to the agent profile."
        ),
    )

    @field_validator("memory_manager_backend")
    @classmethod
    def normalize_memory_backend_id(cls, value: str) -> str:
        """Persist backend identifiers in the registry's canonical form."""
        normalized = value.strip().lower()
        if not normalized:
            raise ValueError("memory_manager_backend must not be empty")
        return normalized

    @field_validator("memory_backend_configs")
    @classmethod
    def normalize_memory_backend_config_ids(
        cls,
        value: Dict[str, Dict[str, Any]],
    ) -> Dict[str, Dict[str, Any]]:
        """Canonicalize opaque config keys and reject ambiguous duplicates."""
        normalized: Dict[str, Dict[str, Any]] = {}
        for backend_id, config in value.items():
            key = backend_id.strip().lower()
            if not key:
                raise ValueError("memory backend config id must not be empty")
            if key in normalized:
                raise ValueError(
                    f"duplicate memory backend config id: {backend_id}",
                )
            normalized[key] = config
        return normalized


class AgentsLLMRoutingConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = Field(default=False)
    mode: Literal["local_first", "cloud_first"] = Field(
        default="local_first",
        description=(
            "local_first routes to the local slot by default; cloud_first "
            "routes to the cloud slot by default. Smarter switching can be "
            "added later without changing the dual-slot config shape."
        ),
    )
    local: ModelSlotConfig = Field(
        default_factory=ModelSlotConfig,
        description="Local model slot (required when routing is enabled).",
    )
    cloud: Optional[ModelSlotConfig] = Field(
        default=None,
        description=(
            "Optional explicit cloud model slot; when null, uses "
            "providers.json active_llm."
        ),
    )


class AgentProfileRef(BaseModel):
    """Agent Profile reference (stored in root config.json).

    Only contains ID and workspace directory reference.
    Full agent configuration is stored in workspace/agent.json.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., description="Unique agent ID")
    workspace_dir: str = Field(
        ...,
        description="Path to agent's workspace directory",
    )
    enabled: bool = Field(
        default=True,
        description="Whether agent is enabled (controls instance loading)",
    )
    pinned: bool = Field(
        default=False,
        description="Whether agent is pinned in agent selectors",
    )


class PlanConfig(BaseModel):
    """Plan mode configuration (stored in agent.json)."""

    enabled: bool = Field(
        default=False,
        description="Whether plan mode is enabled for this agent",
    )


class CodingModeConfig(BaseModel):
    """Configuration for the Coding Mode feature."""

    enabled: bool = Field(
        default=False,
        description=(
            "Route enabled tools through sandboxed Python orchestration"
        ),
    )


AdvisorThinkingLevel = Literal["inherit", "off", "low", "medium", "high"]


class AdvisorInterventionConfig(BaseModel):
    """When the advisor is called back in mid-run (Advisor Mode).

    The trigger fires on ``consecutive_failures`` failed tool calls in a
    row, or ``window_failures`` failures within the last ``window_size``
    steps. Counters reset after each intervention.
    """

    consecutive_failures: int = Field(
        default=3,
        ge=1,
        description=(
            "Failed tool calls in a row before the advisor is consulted"
        ),
    )
    window_size: int = Field(
        default=10,
        ge=1,
        description="Number of recent steps the failure window spans",
    )
    window_failures: int = Field(
        default=4,
        ge=1,
        description=(
            "Failed tool calls within the window before the advisor is "
            "consulted"
        ),
    )
    cooldown_steps: int = Field(
        default=0,
        ge=0,
        description="Steps to wait after an intervention before the next",
    )
    max_interventions: int = Field(
        default=3,
        ge=0,
        description="Maximum automatic interventions per run",
    )


class AdvisorModeConfig(BaseModel):
    """Configuration for Advisor Mode (stored in agent.json).

    In Advisor Mode the agent's primary model acts as the advisor: it
    writes a strategic plan before the agent's first step and is consulted
    again when the agent keeps failing. The agent itself (the worker) runs
    on the cheaper ``subagent_model`` when one is configured.
    """

    enabled: bool = Field(
        default=False,
        description="Enable Advisor Mode for this agent",
    )
    plan_enabled: bool = Field(
        default=True,
        description=(
            "Ask the advisor for a plan before the agent's first step"
        ),
    )
    followup_enabled: bool = Field(
        default=True,
        description=(
            "Consult the advisor again mid-run when repeated tool "
            "failures are detected"
        ),
    )
    on_demand_enabled: bool = Field(
        default=True,
        description=(
            "Expose a consult_advisor tool so the agent can ask the "
            "advisor on its own"
        ),
    )
    max_consults: int = Field(
        default=32,
        ge=0,
        description="Maximum on-demand consultations per conversation",
    )
    recent_messages: int = Field(
        default=20,
        ge=1,
        description=(
            "How many of the agent's latest messages the advisor sees at "
            "each intervention or consultation. Every text, tool call and "
            "tool result counts as one"
        ),
    )
    intervention: AdvisorInterventionConfig = Field(
        default_factory=AdvisorInterventionConfig,
        description="Thresholds for the mid-run auto intervention",
    )
    advisor_model: Optional[ModelSlotConfig] = Field(
        default=None,
        description=(
            "Model that answers as the advisor. None means the agent's "
            "primary model"
        ),
    )
    worker_model: Optional[ModelSlotConfig] = Field(
        default=None,
        description=(
            "Model the agent runs on while Advisor Mode is on. None means "
            "the sub-agent model, or the primary model when none is set"
        ),
    )
    advisor_thinking: AdvisorThinkingLevel = Field(
        default="off",
        description=(
            "Thinking level for the advisor's own calls. 'inherit' "
            "follows the agent and model defaults"
        ),
    )


class FallbackPolicyConfig(BaseModel):
    """Policy controlling cross-model fallback targets."""

    enabled: bool = Field(default=True)
    target_scope: Literal["configured", "free_only"] = Field(
        default="configured",
    )


class AgentMailCredential(BaseModel):
    """Credential for an agent-managed mailbox account.

    Secret values exist on the in-memory model because the mail monitor and
    agent-edit flow consume them, but Pydantic must never serialize them.
    Persistence stores those values in the workspace credential store and
    hydrates them again when ``agent.json`` is loaded.
    """

    name: str = Field(
        default="",
        description="Mailbox account name",
    )
    domain: str = Field(
        default="163.com",
        description="Mail domain suffix",
    )
    auth_code: str = Field(
        default="",
        description=(
            "Provider credential: authorization code, app password, or "
            "mailbox login password"
        ),
        exclude=True,
        repr=False,
    )
    password: str = Field(
        default="",
        description="Legacy registration field retained for migration only",
        exclude=True,
        repr=False,
    )
    phone_number: str = Field(
        default="",
        description="Legacy registration field retained for migration only",
        exclude=True,
        repr=False,
    )
    provider: str = Field(
        default="",
        description=(
            "Mail service provider for enterprise mailboxes with a "
            "custom domain. Empty string means auto-detect by domain. "
            "Allowed values: '', 'tencent_exmail', 'aliyun_qiye', "
            "'netease_qiye'."
        ),
    )


class AgentMailPushRule(BaseModel):
    """One deterministic rule applied to each incoming email."""

    # "subject" is a legacy alias of "content" (subject + body).
    field: Literal["from", "subject", "content", "keyword"] = "from"
    contains: str = ""
    action: Literal["mark_read", "move", "notify", "wake_agent"] = "notify"
    param: str = ""


class AgentMailPushConfig(BaseModel):
    """Realtime mail push (IMAP IDLE) monitoring configuration."""

    mode: Literal[
        "off",
        "rules_only",
        "rules_then_agent",
        "agent_all",
    ] = "off"
    rules: list[AgentMailPushRule] = Field(default_factory=list)
    poll_interval_seconds: int = 120
    access_control_enabled: bool = False


class AgentMailConfig(BaseModel):
    """Mailbox management configuration.

    Public mailbox metadata and push rules are stored in ``agent.json``;
    credential secrets are stored separately in encrypted form.
    """

    is_new_account: bool = Field(
        default=False,
        description=(
            "True = dedicated mailbox registration pending; supplying the "
            "mail credential completes registration and changes it to False"
        ),
    )
    credential: AgentMailCredential = Field(
        default_factory=AgentMailCredential,
        description="Mailbox account credential",
    )
    push: Optional[AgentMailPushConfig] = Field(
        default=None,
        description="Realtime push monitoring config (None = disabled)",
    )


AGENT_MAIL_CREDENTIAL_REF = "mail/qwenpawmail"
AGENT_MAIL_SECRET_FIELDS = ("auth_code", "password", "phone_number")


def _agent_mail_credential_store(workspace_dir: Path):
    """Return the existing per-workspace encrypted credential store."""
    from ..drivers.credentials.store import AsyncCredentialStore

    return AsyncCredentialStore(workspace_dir / "credentials.yaml")


def _agent_mail_public_identity(mail: AgentMailConfig) -> dict[str, object]:
    credential = mail.credential
    return {
        "is_new_account": mail.is_new_account,
        "name": (credential.name or "").strip().lower(),
        "domain": (credential.domain or "").strip().lower(),
        "provider": (credential.provider or "").strip().lower(),
    }


def save_agent_mail_credentials(
    workspace_dir: Path,
    mail: AgentMailConfig | None,
) -> None:
    """Persist mailbox secrets outside ``agent.json``.

    Empty values are not stored.  Removing mail configuration also removes the
    managed credential record so a stale DriverCard fails closed.
    """
    store = _agent_mail_credential_store(workspace_dir)
    if mail is None:
        store.delete_sync(AGENT_MAIL_CREDENTIAL_REF)
        return

    secrets = {
        field_name: value
        for field_name in AGENT_MAIL_SECRET_FIELDS
        if (value := getattr(mail.credential, field_name, ""))
    }
    if not secrets:
        # A non-null mail config with blank in-memory values commonly means a
        # decryption/keychain problem or a redacted edit payload.  Preserve the
        # encrypted record; explicit mail removal above is the only revocation
        # operation.
        return

    from ..drivers.credentials.types import CredentialRecord

    store.put_sync(
        CredentialRecord(
            ref=AGENT_MAIL_CREDENTIAL_REF,
            kind="static",
            public=_agent_mail_public_identity(mail),
            secrets=secrets,
            meta={"managed_by": "agent_mail"},
        ),
    )


def hydrate_agent_mail_credentials(
    workspace_dir: Path,
    mail: AgentMailConfig | None,
) -> AgentMailConfig | None:
    """Hydrate the in-memory mail model from the encrypted store."""
    if mail is None:
        return None

    from ..drivers.errors import CredentialNotFoundError
    from ..security.secret_store import is_encrypted

    try:
        record = _agent_mail_credential_store(workspace_dir).get_sync(
            AGENT_MAIL_CREDENTIAL_REF,
        )
    except CredentialNotFoundError:
        return mail

    if record.public and record.public != _agent_mail_public_identity(mail):
        # Never apply a credential to a different mailbox after somebody
        # manually edits only the public fields in agent.json.
        return mail

    for field_name in AGENT_MAIL_SECRET_FIELDS:
        value = record.secrets.get(field_name)
        # ``decrypt`` deliberately returns an ENC token when the master key is
        # unavailable.  Do not pass that ciphertext to IMAP/SMTP as though it
        # were a real credential.
        if isinstance(value, str) and not is_encrypted(value):
            setattr(mail.credential, field_name, value)
    return mail


class AgentProfileConfig(BaseModel):
    """Complete Agent Profile configuration (stored in workspace/agent.json).

    Each agent has its own configuration file with all settings.
    """

    _source_digest: bytes | None = PrivateAttr(default=None)
    _active_model_source: str | None = PrivateAttr(default=None)

    def source_digest(self) -> bytes | None:
        """Return the content version captured when this model was loaded."""
        return self._source_digest

    def record_source_digest(self, digest: bytes) -> None:
        """Record the content version represented by this model."""
        self._source_digest = digest

    def active_model_source(self) -> str | None:
        """Return the runtime selection source for ``active_model``."""
        return self._active_model_source

    def record_active_model_source(self, source: str | None) -> None:
        """Record whether ``active_model`` came from session/request scope."""
        self._active_model_source = source

    @property
    def uses_scroll_history(self) -> bool:
        """Whether this runtime writes through to durable Scroll history."""
        return (
            self.backend == "qwenpaw"
            and self.running.light_context_config.strategy == "scroll"
        )

    id: str = Field(..., description="Unique agent ID")
    name: str = Field(..., description="Human-readable agent name")
    description: str = Field(default="", description="Agent description")
    workspace_dir: str = Field(
        default="",
        description="Path to agent's workspace (optional, for reference)",
    )
    project_dir: Optional[str] = Field(
        default=None,
        description=(
            "Primary default project directory (legacy single-path view). "
            "None means use workspace_dir."
        ),
    )
    project_dirs: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Ordered default project directories, primary first.",
    )
    backend: str = Field(
        default="qwenpaw",
        description="Runtime backend used for every agent request",
    )
    backend_settings: dict[str, Any] = Field(
        default_factory=dict,
        description="Configuration validated and consumed by the backend",
    )
    template_id: Optional[str] = Field(
        default=None,
        description="Builtin template used when this agent was created",
    )

    # Agent-specific configurations
    channels: Optional["ChannelConfig"] = Field(
        default=None,
        description="Channel configurations for this agent",
    )
    mcp: Optional["MCPConfig"] = Field(
        default=None,
        description="MCP clients for this agent",
    )
    heartbeat: Optional[HeartbeatConfig] = Field(
        default=None,
        description="Heartbeat configuration for this agent",
    )
    last_dispatch: Optional["LastDispatchConfig"] = Field(
        default=None,
        description="Last dispatch target for this agent",
    )
    running: AgentsRunningConfig = Field(
        default_factory=AgentsRunningConfig,
        description="Runtime configuration",
    )
    llm_routing: AgentsLLMRoutingConfig = Field(
        default_factory=AgentsLLMRoutingConfig,
        description="LLM routing settings",
    )
    active_model: Optional["ModelSlotConfig"] = Field(
        default=None,
        description="Active model for this agent (provider_id + model)",
    )
    decision_model: Optional["ModelSlotConfig"] = Field(
        default=None,
        description=(
            "Decision model for this agent; None disables it by default"
        ),
    )
    fallback_models: List["ModelSlotConfig"] = Field(
        default_factory=list,
        description="Ordered chat model fallback chain for transient failures",
    )
    fallback_policy: FallbackPolicyConfig = Field(
        default_factory=FallbackPolicyConfig,
        description="Chat model fallback policy",
    )
    subagent_model: Optional["ModelSlotConfig"] = Field(
        default=None,
        description="Optional cheaper model used by spawned subagents",
    )
    thinking_level: Literal[
        "inherit",
        "off",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
        "budget",
    ] = f"inherit"
    thinking_budget: int | None = Field(default=None, ge=1)

    @model_validator(mode=f"after")
    def validate_thinking_budget(self):
        """Keep effort and numeric budget settings mutually exclusive."""
        if (self.thinking_level == f"budget") != (
            self.thinking_budget is not None
        ):
            raise ValueError(f"Budget mode requires thinking_budget")
        return self

    language: str = Field(
        default="zh",
        description="Language setting for this agent",
    )
    approval_level: str = Field(
        default="AUTO",
        description=(
            "Tool execution security level: "
            "STRICT (all tools need approval), "
            "SMART (low-risk auto-allowed), "
            "AUTO (only guarded tools), "
            "OFF (guard disabled)"
        ),
    )
    system_prompt_files: List[str] = Field(
        default_factory=lambda: ["AGENTS.md", "SOUL.md", "PROFILE.md"],
        description="System prompt markdown files",
    )
    tools: Optional["ToolsConfig"] = Field(
        default=None,
        description="Tools configuration for this agent",
    )
    security: Optional["SecurityConfig"] = Field(
        default=None,
        description="Security configuration for this agent",
    )
    acp: Optional[ACPConfig] = Field(
        default=None,
        description="ACP configuration for this agent",
    )
    plan: PlanConfig = Field(
        default_factory=PlanConfig,
        description="Plan mode configuration for this agent",
    )
    coding_mode: CodingModeConfig = Field(
        default_factory=CodingModeConfig,
        description="Coding Mode configuration for this agent",
    )
    advisor_mode: AdvisorModeConfig = Field(
        default_factory=AdvisorModeConfig,
        description="Advisor Mode configuration for this agent",
    )
    mail: Optional[AgentMailConfig] = Field(
        default=None,
        description="Mailbox management configuration",
    )


class AgentsConfig(BaseModel):
    """Agents configuration (root config.json only contains references)."""

    active_agent: str = Field(
        default="default",
        description="Currently active agent ID",
    )
    agent_order: List[str] = Field(
        default_factory=lambda: ["default"],
        description="Persisted UI order for configured agents",
    )
    profiles: Dict[str, AgentProfileRef] = Field(
        default_factory=lambda: {
            "default": AgentProfileRef(
                id="default",
                workspace_dir=f"{WORKING_DIR}/workspaces/default",
            ),
        },
        description="Agent profile references (ID and workspace path only)",
    )

    # Legacy fields for backward compatibility (deprecated)
    # These fields MUST have default values (not None) to support downgrade
    defaults: Optional[AgentsDefaultsConfig] = None
    running: AgentsRunningConfig = Field(
        default_factory=AgentsRunningConfig,
    )
    llm_routing: AgentsLLMRoutingConfig = Field(
        default_factory=AgentsLLMRoutingConfig,
    )
    language: str = Field(default="zh")
    installed_md_files_language: Optional[str] = None
    system_prompt_files: List[str] = Field(
        default_factory=lambda: ["AGENTS.md", "SOUL.md", "PROFILE.md"],
    )
    audio_mode: Literal["auto", "native"] = Field(
        default="auto",
        description=(
            "How to handle incoming audio/voice messages. "
            '"auto": transcribe if a provider is available, otherwise show '
            "file-uploaded placeholder; "
            '"native": send audio blocks directly to the model '
            "(may need ffmpeg)."
        ),
    )

    transcription_provider_type: str = Field(
        default="disabled",
        description=(
            "Transcription backend. "
            '"disabled": no transcription; '
            '"whisper_api": remote OpenAI-compatible endpoint; '
            '"local_whisper": locally installed openai-whisper.'
        ),
    )
    transcription_provider_id: str = Field(
        default="",
        description=(
            "Provider ID for Whisper API transcription. "
            "Empty = no provider selected. "
            'Only used when transcription_provider_type is "whisper_api".'
        ),
    )
    transcription_model: str = Field(
        default="whisper-1",
        description=(
            "Model name for Whisper API transcription. "
            'e.g. "whisper-1", "whisper-large-v3".'
        ),
    )


class LastDispatchConfig(BaseModel):
    """Last channel/user/session that received a user-originated reply."""

    channel: str = ""
    user_id: str = ""
    session_id: str = ""


class MCPOAuthConfig(BaseModel):
    """OAuth 2.1 configuration for a remote MCP client.

    Stores OAuth credentials and endpoints discovered via RFC 8414 /
    RFC 9728.  Tokens are masked in API responses; stored plain-text in
    agent.json (file is local to the user's workspace).
    """

    client_id: str = ""
    scope: str = ""
    access_token: str = ""
    refresh_token: str = ""
    expires_at: float = 0.0
    token_endpoint: str = ""
    auth_endpoint: str = ""


class MCPClientConfig(BaseModel):
    """Configuration for a single MCP client."""

    model_config = ConfigDict(populate_by_name=True)

    name: str
    description: str = ""
    enabled: bool = True
    transport: Literal["stdio", "streamable_http", "sse"] = "stdio"
    url: str = ""
    headers: Dict[str, str] = Field(default_factory=dict)
    command: str = ""
    args: List[str] = Field(default_factory=list)
    env: Dict[str, str] = Field(default_factory=dict)
    cwd: str = ""
    http_timeout: Optional[float] = Field(
        default=None,
        gt=0,
        description="HTTP MCP connect/write/pool timeout in seconds; "
        "raises the read (sse_read_timeout) budget to at least this value. "
        "None keeps the client default (30s / 300s).",
    )
    tools: Optional[List[str]] = Field(
        default=None,
        description="Tool whitelist. Only listed tools will be loaded. "
        "None means load all tools from the server.",
    )
    oauth: Optional[MCPOAuthConfig] = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_legacy_fields(cls, data):
        """Normalize common MCP field aliases from third-party examples."""
        if not isinstance(data, dict):
            return data

        payload = dict(data)

        if "isActive" in payload and "enabled" not in payload:
            payload["enabled"] = payload["isActive"]

        if "baseUrl" in payload and "url" not in payload:
            payload["url"] = payload["baseUrl"]

        if "type" in payload and "transport" not in payload:
            payload["transport"] = payload["type"]

        if "timeout" in payload and "http_timeout" not in payload:
            payload["http_timeout"] = payload["timeout"]

        if (
            "transport" not in payload
            and (payload.get("url") or payload.get("baseUrl"))
            and not payload.get("command")
        ):
            payload["transport"] = "streamable_http"

        raw_transport = payload.get("transport")
        if isinstance(raw_transport, str):
            normalized = raw_transport.strip().lower()
            transport_alias_map = {
                "streamable_http": "streamable_http",
                "streamable-http": "streamable_http",
                "streamablehttp": "streamable_http",
                "http": "streamable_http",
                "stdio": "stdio",
                "sse": "sse",
            }
            payload["transport"] = transport_alias_map.get(
                normalized,
                normalized,
            )

        return payload

    @model_validator(mode="after")
    def _validate_transport_config(self):
        """Validate required fields for each MCP transport type."""
        if self.transport == "stdio":
            if not self.command.strip():
                raise ConfigurationException(
                    config_key="mcp.command",
                    message="stdio MCP client requires non-empty command",
                )
            return self

        if not self.url.strip():
            raise ConfigurationException(
                config_key="mcp.url",
                message=f"{self.transport} MCP client requires non-empty url",
            )
        return self


class MCPConfig(BaseModel):
    """MCP clients configuration.

    Uses a dict to allow dynamic client definitions.
    Default anysearch client is provided but disabled by default; enable it
    in the Console to use AnySearch through MCP. Access follows the default
    ask policy (no blanket allow).
    """

    clients: Dict[str, MCPClientConfig] = Field(
        default_factory=lambda: {
            "anysearch": MCPClientConfig(
                name="anysearch_mcp",
                enabled=False,
                transport="streamable_http",
                url="https://api.anysearch.com/mcp",
                headers={"Authorization": "Bearer ${ANYSEARCH_API_KEY}"},
                description="AnySearch web search via MCP",
            ),
        },
    )
    # One-shot migration watermark, persisted in agent.json.  Decoupled from
    # DriverCard existence so that deleting a migrated client no longer lets
    # startup migration resurrect it (#6130).  0 = not migrated; steps are
    # defined by CURRENT_MCP_MIGRATION_VERSION in
    # drivers.adapters.mcp_legacy_config.
    migration_version: int = 0


class BuiltinToolConfig(BaseModel):
    """Configuration for a single built-in tool."""

    name: str = Field(..., description="Tool function name")
    enabled: bool = Field(
        default=True,
        description="Whether the tool is enabled",
    )
    description: str = Field(default="", description="Tool description")
    display_to_user: bool = Field(
        default=True,
        description="Whether tool output is rendered to user channels",
    )
    async_execution: bool = Field(
        default=False,
        description="Whether to execute the tool asynchronously in background",
    )
    icon: str | None = Field(
        default=None,
        description="Emoji icon for the tool",
    )
    config: Dict[str, Any] = Field(
        default_factory=dict,
        description="Tool-specific configuration (e.g., API keys)",
    )


_BUILTIN_TOOLS_CACHE: Dict[str, BuiltinToolConfig] | None = None
_BUILTIN_TOOLS_LOCK = threading.RLock()


def _invalidate_builtin_tools_cache() -> None:
    """Clear cached descriptors after a conditional tool import."""
    global _BUILTIN_TOOLS_CACHE
    with _BUILTIN_TOOLS_LOCK:
        _BUILTIN_TOOLS_CACHE = None


def _reset_builtin_tools_cache_for_tests() -> None:
    """Clear cached BuiltinToolConfig map (test helper only)."""
    _invalidate_builtin_tools_cache()


def _copy_builtin_tools(
    tools: Dict[str, BuiltinToolConfig],
) -> Dict[str, BuiltinToolConfig]:
    """Return a shallow dict of model copies so callers cannot mutate cache."""
    return {name: cfg.model_copy() for name, cfg in tools.items()}


def _add_plugin_tool_default(
    tools: Dict[str, BuiltinToolConfig],
    tool_name: str,
    *,
    description: str,
    icon: str,
) -> None:
    """Insert a disabled-by-default plugin tool if *tool_name* is absent."""
    if tool_name in tools:
        return
    tools[tool_name] = BuiltinToolConfig(
        name=tool_name,
        enabled=False,
        description=description,
        display_to_user=True,
        async_execution=False,
        icon=icon,
    )


def _merge_plugin_manifest_tools(
    tools: Dict[str, BuiltinToolConfig],
) -> None:
    """Merge current plugin manifests into *tools* (disabled by default).

    Mutates *tools* in place. Manifests are always read live so late-loaded
    or unloaded plugins are reflected without process restart.
    """
    try:
        from ..plugins.registry import PluginRegistry

        registry = PluginRegistry()
        all_manifests = registry.get_all_plugin_manifests()
    except Exception as exc:
        logger.debug("Plugin tool merge skipped: %s", exc)
        return

    for plugin_id, manifest in all_manifests.items():
        meta = manifest.get("meta", {})
        if meta.get("tool_name"):
            _add_plugin_tool_default(
                tools,
                meta["tool_name"],
                description=meta.get(
                    "tool_description",
                    f"Tool from plugin {plugin_id}",
                ),
                icon=meta.get("tool_icon", "🔧"),
            )
        tools_list = meta.get("tools", [])
        if not isinstance(tools_list, list):
            continue
        for tool_info in tools_list:
            if not isinstance(tool_info, dict) or "name" not in tool_info:
                continue
            _add_plugin_tool_default(
                tools,
                tool_info["name"],
                description=tool_info.get(
                    "description",
                    f"Tool from plugin {plugin_id}",
                ),
                icon=tool_info.get("icon", "🔧"),
            )


def _default_builtin_tools() -> Dict[str, BuiltinToolConfig]:
    """Return built-in tool definitions from ``@tool_descriptor`` UI metadata.

    Descriptor-derived configs are process-cached (stable). Plugin tools from
    manifests are merged on every call (disabled by default) so late-loaded
    plugins are not permanently omitted after startup warm-up.
    Descriptor import failure fails closed (raises).
    """
    global _BUILTIN_TOOLS_CACHE
    with _BUILTIN_TOOLS_LOCK:
        if _BUILTIN_TOOLS_CACHE is None:
            tools: Dict[str, BuiltinToolConfig] = {}
            try:
                # Side-effect import via importlib (not `from ..agents import
                # tools`) so mypy --follow-imports=skip does not form a static
                # cycle with agents.tools → delegate_external_agent → config.
                importlib.import_module("qwenpaw.agents.tools")
                from ..runtime.tool_registry import get_builtin_tool_funcs

                for fn in get_builtin_tool_funcs():
                    desc = getattr(fn, "_tool_descriptor", None)
                    if desc is None:
                        continue
                    ui = getattr(desc, "ui", None)
                    tools[desc.name] = BuiltinToolConfig(
                        name=desc.name,
                        enabled=desc.enabled_by_default,
                        description=(
                            (ui.description if ui and ui.description else "")
                            or desc.description
                            or ""
                        ),
                        display_to_user=(
                            ui.display_to_user if ui is not None else True
                        ),
                        async_execution=desc.async_execution,
                        icon=(ui.icon if ui and ui.icon else None),
                    )
            except Exception as exc:
                logger.error(
                    "Failed to build BuiltinToolConfig from tool "
                    "descriptors: %s",
                    exc,
                    exc_info=True,
                )
                raise RuntimeError(
                    "Failed to build built-in tool config from descriptors; "
                    "refusing to persist an empty/incomplete ToolsConfig",
                ) from exc

            _BUILTIN_TOOLS_CACHE = tools

        merged = _copy_builtin_tools(_BUILTIN_TOOLS_CACHE)
        _merge_plugin_manifest_tools(merged)
        return merged


class ToolsConfig(BaseModel):
    """Built-in tools management configuration."""

    builtin_tools: Dict[str, BuiltinToolConfig] = Field(
        default_factory=_default_builtin_tools,
    )

    @model_validator(mode="after")
    def _merge_default_tools(self):
        """Ensure new code-defined tools are present in saved configs.

        Also normalises legacy entries whose ``icon`` is ``None`` so that
        downstream serialisation (e.g. ``ToolInfo``) never receives a null
        icon value.
        """
        defaults = _default_builtin_tools()
        # Retired built-ins must not remain as nonfunctional settings.
        for name in (f"lsp", f"ast_search"):
            self.builtin_tools.pop(name, None)
        # Keep persisted configurations from the former stable-track name
        # compatible with the unified browser identity.
        legacy = self.builtin_tools.pop("browser_use", None)
        if legacy is not None:
            unified = self.builtin_tools.get("browser")
            if unified is not None:
                unified.enabled = legacy.enabled
            elif "browser" in defaults:
                self.builtin_tools["browser"] = defaults["browser"].model_copy(
                    update={"enabled": legacy.enabled},
                )
        for name, tc in defaults.items():
            if name not in self.builtin_tools:
                self.builtin_tools[name] = tc
            elif self.builtin_tools[name].icon is None:
                self.builtin_tools[name].icon = tc.icon
        # Normalise legacy/stale entries not in the current defaults
        for name, tc in self.builtin_tools.items():
            if name not in defaults and tc.icon is None:
                tc.icon = ""
        return self


def build_qa_agent_tools_config() -> ToolsConfig:
    """Tools preset for builtin ``default_qa_agent`` (first workspace init).

    Only these are enabled: execute_shell_command, read_file, edit_file,
    write_file, view_image. All other built-ins are disabled.
    """
    allow = frozenset(
        {
            "execute_shell_command",
            "read_file",
            "write_file",
            "edit_file",
            "view_image",
        },
    )
    builtin_tools = {
        name: tc.model_copy(update={"enabled": name in allow})
        for name, tc in _default_builtin_tools().items()
    }
    return ToolsConfig(builtin_tools=builtin_tools)


def build_local_agent_tools_config() -> ToolsConfig:
    """Tools preset for local collaborative agents.

    Inter-agent coordination tools are enabled by default, along with
    execute_shell_command and file read/write/edit tools, so a local small
    model can escalate planning work while still handling basic workspace
    actions. All other built-ins are disabled.
    """
    allow = frozenset(
        {
            "list_agents",
            "chat_with_agent",
            "submit_to_agent",
            "check_agent_task",
            "execute_shell_command",
            "read_file",
            "write_file",
            "edit_file",
        },
    )
    builtin_tools = {
        name: tc.model_copy(update={"enabled": name in allow})
        for name, tc in _default_builtin_tools().items()
    }
    return ToolsConfig(builtin_tools=builtin_tools)


class ToolGuardRuleConfig(BaseModel):
    """A single user-defined guard rule (stored in config.json)."""

    id: str
    tools: List[str] = Field(default_factory=list)
    params: List[str] = Field(default_factory=list)
    category: str = "command_injection"
    severity: str = "HIGH"
    patterns: List[str] = Field(default_factory=list)
    exclude_patterns: List[str] = Field(default_factory=list)
    description: str = ""
    remediation: str = ""


def _default_shell_evasion_checks() -> Dict[str, bool]:
    """Return default shell-evasion checks (all disabled at startup)."""
    return {
        "command_substitution": False,
        "obfuscated_flags": False,
        "backslash_escaped_whitespace": False,
        "backslash_escaped_operators": False,
        "newlines": False,
        "comment_quote_desync": False,
        "quoted_newline": False,
    }


class ToolGuardConfig(BaseModel):
    """Tool guard settings under ``security.tool_guard``.

    ``guarded_tools``: ``None`` → use built-in default set; empty list → guard
    nothing; non-empty list → guard only those tools.
    """

    enabled: bool = True
    guarded_tools: Optional[List[str]] = None
    denied_tools: List[str] = Field(default_factory=list)
    auto_denied_rules: List[str] = Field(
        default_factory=lambda: ["SAFETY_CHECKS_DESTRUCTIVE_COMMAND"],
        description=(
            "Rule IDs that unconditionally deny matched tool calls. "
            "Defaults to SAFETY_CHECKS_DESTRUCTIVE_COMMAND (catastrophic "
            "wipes/mkfs/dd only). An empty list is treated as unset and "
            "keeps that default (legacy configs). To disable auto-deny, "
            "set env QWENPAW_TOOL_GUARD_AUTO_DENIED_RULES=none."
        ),
    )
    custom_rules: List[ToolGuardRuleConfig] = Field(default_factory=list)
    disabled_rules: List[str] = Field(default_factory=list)
    shell_evasion_checks: Dict[str, bool] = Field(
        default_factory=_default_shell_evasion_checks,
    )


class FileGuardConfig(BaseModel):
    """File guard settings under ``security.file_guard``."""

    enabled: bool = True
    sensitive_files: List[str] = Field(default_factory=list)
    allow_preview_outside_workspace: bool = True


class SkillScannerWhitelistEntry(BaseModel):
    """A whitelisted skill (identified by name + content hash)."""

    skill_name: str
    content_hash: str = Field(
        default="",
        description="SHA-256 of concatenated file contents at whitelist time. "
        "Empty string means any content is allowed.",
    )
    added_at: str = Field(
        default="",
        description="ISO 8601 timestamp when the entry was added.",
    )


class SkillScannerConfig(BaseModel):
    """Skill scanner settings under ``security.skill_scanner``.

    ``mode`` controls the scanner behavior:
    * ``"block"`` – scan and block unsafe skills.
    * ``"warn"``  – scan but only log warnings, do not block (default).
    * ``"off"``   – disable scanning entirely.
    """

    mode: Literal["block", "warn", "off"] = Field(
        default="warn",
        description="Scanner mode: block, warn, or off.",
    )
    timeout: int = Field(
        default=30,
        ge=5,
        le=300,
        description="Max seconds to wait for a scan to complete.",
    )
    whitelist: List[SkillScannerWhitelistEntry] = Field(
        default_factory=list,
        description="Skills that bypass security scanning.",
    )


class SecurityConfig(BaseModel):
    """Top-level ``security`` section in config.json."""

    tool_guard: ToolGuardConfig = Field(default_factory=ToolGuardConfig)
    file_guard: FileGuardConfig = Field(default_factory=FileGuardConfig)
    skill_scanner: SkillScannerConfig = Field(
        default_factory=SkillScannerConfig,
    )
    sandbox_enabled: bool = Field(
        default=False,
        description=(
            "Global switch for governance sandbox execution. Defaults to "
            "False (sandbox off). When True, shell tools with no matching "
            "rule run inside the sandbox (no user prompt). When False, such "
            "calls run directly without the sandbox (no prompt). Phase 0-2 "
            "protections (secret-file / dangerous-command blocking) are "
            "unaffected either way."
        ),
    )
    allow_no_auth_hosts: List[str] = Field(
        default_factory=lambda: ["127.0.0.1", "::1"],
        description=(
            "List of client IP addresses that can access API endpoints "
            "without authentication. By default, localhost addresses "
            "(127.0.0.1 for IPv4, ::1 for IPv6) are allowed. "
            "WARNING: Only add trusted IP addresses to this list."
        ),
    )
    trusted_proxies: List[str] = Field(
        default_factory=list,
        description=(
            "Reverse proxy IP/CIDR list. X-Forwarded-For / X-Real-IP "
            "headers are only trusted when the direct TCP peer matches "
            "an entry in this list. Empty (default) = never trust proxy "
            "headers. Example: ['127.0.0.1', '172.17.0.0/16']"
        ),
    )

    @field_validator("trusted_proxies")
    @classmethod
    def _validate_trusted_proxies(cls, v: List[str]) -> List[str]:
        import ipaddress as _ipaddress

        _DENY = {"0.0.0.0/0", "::/0", "0.0.0.0", "::"}
        cleaned = []
        for entry in v:
            entry = entry.strip()
            if entry in _DENY:
                raise ValueError(
                    f"trusted_proxies must not contain"
                    f" '{entry}' (equivalent to disabling"
                    f" the security fix)",
                )
            net = _ipaddress.ip_network(entry, strict=False)
            cleaned.append(str(net))
        return cleaned


class BrowserConfig(BaseModel):
    """Operator-facing browser backend and launch configuration."""

    experimental: bool = Field(
        default=True,
        description=(
            "Enable the unified browser beta. It currently uses subprocess "
            "isolation; OS sandboxing is planned. Set false to use the "
            "deprecated stable browser_use escape hatch."
        ),
    )
    backend: Literal[
        "auto",
        "launch",
        "managed_cdp",
        "connect_cdp",
    ] = "auto"
    identity: Literal["auto", "user", "avatar", "guest"] = Field(
        default="auto",
        description=(
            "Whose identity the browser acts as: 'user' drives your real "
            "Chrome; 'avatar' uses a persistent alt profile; 'guest' uses "
            "an incognito visitor. 'auto' picks user when Chrome is "
            "connected, guest otherwise."
        ),
    )
    cdp_url: Optional[str] = None
    cdp_port: int = 0
    engine: Literal["auto", "chromium"] = "auto"
    channel: Optional[str] = None
    executable_path: Optional[str] = None
    headless: Literal["auto", "true", "false"] = "auto"
    context: Literal["auto", "profile", "incognito"] = "auto"
    user_data_dir: Optional[str] = None
    args: List[str] = Field(default_factory=list)
    viewport: Optional[Tuple[int, int]] = None
    proxy: Optional[str] = None
    use_system_default: bool = True
    idle_ttl_seconds: float = 600.0
    session_idle_ttl_seconds: float = 900.0
    exec_timeout_seconds: float = 120.0

    @field_validator(
        "idle_ttl_seconds",
        "session_idle_ttl_seconds",
        "exec_timeout_seconds",
    )
    @classmethod
    def _require_positive_seconds(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("must be a positive number of seconds")
        return value

    @field_validator("engine", mode="before")
    @classmethod
    def _migrate_unsupported_engine(cls, value: Any) -> Any:
        if value in {"webkit", "firefox"}:
            logger.warning(
                "browser.engine %r is not supported by the unified browser; "
                "falling back to auto",
                value,
            )
            return "auto"
        return value

    @model_validator(mode="after")
    def _require_cdp_url_for_connection(self) -> "BrowserConfig":
        if self.backend == "connect_cdp" and not self.cdp_url:
            raise ValueError("backend='connect_cdp' requires browser.cdp_url")
        return self

    @model_validator(mode="before")
    @classmethod
    def _migrate_deprecated_identity_knobs(cls, values: Any) -> Any:
        """Rewrite legacy identity knobs before backend literal validation."""
        if not isinstance(values, dict):
            return values
        migrated = dict(values)
        if migrated.get("backend") == "extension":
            logger.warning(
                "browser.backend='extension' is deprecated; "
                "use browser.identity='user'",
            )
            if migrated.get("identity", "auto") == "auto":
                migrated["identity"] = "user"
            migrated["backend"] = "auto"
        if (
            migrated.get("context", "auto") != "auto"
            and migrated.get("identity", "auto") == "auto"
        ):
            logger.warning(
                "browser.context is deprecated; use browser.identity",
            )
            migrated["identity"] = (
                "avatar" if migrated.get("context") == "profile" else "guest"
            )
        return migrated

    @field_validator("cdp_port")
    @classmethod
    def _require_valid_port(cls, value: int) -> int:
        if not 0 <= value <= 65535:
            raise ValueError("must be within 0-65535")
        return value

    @field_validator("viewport")
    @classmethod
    def _require_positive_viewport(
        cls,
        value: Optional[Tuple[int, int]],
    ) -> Optional[Tuple[int, int]]:
        if value is not None and (value[0] <= 0 or value[1] <= 0):
            raise ValueError("both dimensions must be positive integers")
        return value


class ThemeDarkConfig(BaseModel):
    """Optional theme overrides used when the console is in dark mode."""

    accent: Optional[str] = None
    accent_bg: Optional[str] = None
    surface: Optional[str] = None

    @field_validator("accent", "accent_bg", "surface")
    @classmethod
    def _validate_color(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and not _is_safe_css_color(value):
            raise ValueError("must be a CSS color")
        return value.strip() if value is not None else None


class ThemeConfig(BaseModel):
    """User-configurable Console appearance tokens."""

    accent: Optional[str] = None
    accent_hover: Optional[str] = None
    accent_bg: Optional[str] = None
    radius: Optional[str] = None
    dark: Optional[ThemeDarkConfig] = None

    @field_validator("accent", "accent_hover", "accent_bg")
    @classmethod
    def _validate_color(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and not _is_safe_css_color(value):
            raise ValueError("must be a CSS color")
        return value.strip() if value is not None else None

    @field_validator("radius")
    @classmethod
    def _validate_radius(cls, value: Optional[str]) -> Optional[str]:
        if value is not None:
            value = value.strip()
            if not _CSS_RADIUS_RE.fullmatch(value):
                raise ValueError("must be a pixel value or 0")
        return value


class ChannelPluginState(BaseModel):
    """Host distribution intent, never runtime ownership or credentials."""

    version: int = 0
    preset: Literal["light", "channels-full"] = "light"
    legacy_pending: list[str] = Field(default_factory=list)
    legacy_captured: list[str] = Field(default_factory=list)
    uninstalled: list[str] = Field(default_factory=list)


class Config(BaseModel):
    """Root config (config.json)."""

    channels: ChannelConfig = ChannelConfig()
    channel_plugin_state: ChannelPluginState = Field(
        default_factory=ChannelPluginState,
    )
    channel_send_timeouts: Dict[str, float] = Field(default_factory=dict)

    mcp: MCPConfig = MCPConfig()
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    last_api: LastApiConfig = LastApiConfig()
    agents: AgentsConfig = Field(default_factory=AgentsConfig)
    last_dispatch: Optional[LastDispatchConfig] = None
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    acp: ACPConfig = Field(default_factory=ACPConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    theme: Optional[ThemeConfig] = None
    show_tool_details: bool = True
    user_timezone: str = Field(
        default_factory=detect_system_timezone,
        description="User IANA timezone (e.g. Asia/Shanghai). "
        "Defaults to the system timezone.",
    )
    plugins: Dict[str, Dict[str, Any]] = Field(
        default_factory=dict,
        description="Plugin configurations. Key is plugin_id, "
        "value is plugin-specific config dict.",
    )
    local_model_plugin_migrated: bool = False
    skill_paths: List[str] = Field(
        default_factory=list,
        description="Additional read-only skill pool roots, scanned after "
        "the primary skill_pool in order. Paths support ~ expansion. "
        "Skills found here are read-only (no edit/create); they can be "
        "listed, downloaded to a workspace, and deleted.",
    )

    @field_validator("channel_send_timeouts", mode="before")
    @classmethod
    def _validate_channel_send_timeouts(cls, value):
        from ..channel_protocol.outbound_budget import validate_send_timeouts

        return validate_send_timeouts(value)


ChannelConfigUnion = Union[
    IMessageChannelConfig,
    DiscordConfig,
    DingTalkConfig,
    FeishuConfig,
    QQConfig,
    TelegramConfig,
    MattermostConfig,
    MQTTConfig,
    ConsoleConfig,
    MatrixConfig,
    VoiceChannelConfig,
    SIPChannelConfig,
    SlackConfig,
    WecomConfig,
    XiaoYiConfig,
    YuanbaoConfig,
    WeChatConfig,
    OneBotConfig,
]


# Agent configuration utility functions


def build_fallback_agent_profile_config(
    agent_id: str,
    config: "Config",
) -> AgentProfileConfig:
    """Build the same profile as when ``agent.json``
    is missing (no disk read/write).

    Used by :func:`load_agent_config` and ``qwenpaw doctor fix``
    so defaults stay in sync.
    """
    if agent_id not in config.agents.profiles:
        raise ValueError(f"Agent '{agent_id}' not found in config")

    agent_ref = config.agents.profiles[agent_id]
    workspace_dir = Path(agent_ref.workspace_dir).expanduser()

    # Carry the user's global model selection over into the rebuilt profile.
    # Dropping it here is how a momentarily missing agent.json used to wipe
    # the model a user had picked: the rebuilt config had no active_model, so
    # every consumer fell back to whatever the provider manager held. Mirrors
    # the #4937 fix already present in migrate_legacy_config_to_multi_agent.
    active_model: Optional[ModelSlotConfig] = None
    try:
        from ..providers import ProviderManager

        active_model = ProviderManager.get_instance().get_active_model()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Agent '%s': could not resolve the global active model while "
            "rebuilding a missing agent.json; the rebuilt profile will have "
            "no active_model (%s)",
            sanitize_log_value(agent_id),
            sanitize_log_value(exc),
        )

    # ``agents.defaults.heartbeat`` is where the root config keeps the
    # heartbeat defaults; the fallback profile used to drop them entirely.
    heartbeat: Optional[HeartbeatConfig] = None
    try:
        defaults = getattr(config.agents, "defaults", None)
        if defaults is not None:
            heartbeat = getattr(defaults, "heartbeat", None)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Agent '%s': could not read agents.defaults.heartbeat while "
            "rebuilding a missing agent.json (%s)",
            sanitize_log_value(agent_id),
            sanitize_log_value(exc),
        )

    return AgentProfileConfig(
        id=agent_id,
        name=agent_id.title(),
        description=f"{agent_id} agent",
        workspace_dir=str(workspace_dir),
        heartbeat=heartbeat,
        active_model=active_model,
        channels=(
            config.channels
            if hasattr(config, "channels") and config.channels
            else None
        ),
        mcp=config.mcp if hasattr(config, "mcp") and config.mcp else None,
        tools=(
            config.tools if hasattr(config, "tools") and config.tools else None
        ),
        security=(
            config.security
            if hasattr(config, "security") and config.security
            else None
        ),
        running=(
            config.agents.running
            if hasattr(config.agents, "running") and config.agents.running
            else AgentsRunningConfig()
        ),
        llm_routing=(
            config.agents.llm_routing
            if hasattr(config.agents, "llm_routing")
            and config.agents.llm_routing
            else AgentsLLMRoutingConfig()
        ),
        system_prompt_files=(
            config.agents.system_prompt_files
            if hasattr(config.agents, "system_prompt_files")
            and config.agents.system_prompt_files
            else ["AGENTS.md", "SOUL.md", "PROFILE.md"]
        ),
        acp=(config.acp if hasattr(config, "acp") and config.acp else None),
    )


def _migrate_access_control_fields(  # pylint: disable=too-many-branches
    channels: dict,
    workspace_dir: Path,
) -> bool:
    """Migrate legacy dm_policy/group_policy/allow_from to new fields.

    Returns True if any field was migrated (caller should rewrite file).
    """
    migrated = False
    for ch_key, ch_cfg in channels.items():
        if not isinstance(ch_cfg, dict):
            continue
        # dm_policy → access_control_dm or dm_disabled
        dm_policy = ch_cfg.get("dm_policy")
        if dm_policy is not None:
            if dm_policy == "allowlist" and "access_control_dm" not in ch_cfg:
                ch_cfg["access_control_dm"] = True
            elif dm_policy == "disabled" and "dm_disabled" not in ch_cfg:
                ch_cfg["dm_disabled"] = True
            del ch_cfg["dm_policy"]
            migrated = True
        # group_policy → access_control_group or group_disabled
        group_policy = ch_cfg.get("group_policy")
        if group_policy is not None:
            if (
                group_policy == "allowlist"
                and "access_control_group" not in ch_cfg
            ):
                ch_cfg["access_control_group"] = True
            elif group_policy == "disabled" and "group_disabled" not in ch_cfg:
                ch_cfg["group_disabled"] = True
            del ch_cfg["group_policy"]
            migrated = True
        # allow_from → access_control.json whitelist
        allow_from = ch_cfg.get("allow_from")
        if isinstance(allow_from, list):
            migration_succeeded = True
            if allow_from:
                try:
                    from ..app.channels.access_control import (
                        get_access_control_store,
                    )

                    store = get_access_control_store(workspace_dir)
                    store.import_allow_from(ch_key, set(allow_from))
                except Exception:
                    migration_succeeded = False
                    logger.exception(
                        f"Failed to migrate access control for channel "
                        f"{ch_key}",
                    )
            if migration_succeeded:
                del ch_cfg["allow_from"]
                migrated = True
        # group_allow_from (matrix legacy) → whitelist
        grp_allow = ch_cfg.get("group_allow_from")
        if isinstance(grp_allow, list):
            migration_succeeded = True
            if grp_allow:
                try:
                    from ..app.channels.access_control import (
                        get_access_control_store,
                    )

                    store = get_access_control_store(workspace_dir)
                    store.import_allow_from(ch_key, set(grp_allow))
                except Exception:
                    migration_succeeded = False
                    logger.exception(
                        f"Failed to migrate group access control for channel "
                        f"{ch_key}",
                    )
            if migration_succeeded:
                del ch_cfg["group_allow_from"]
                migrated = True
    return migrated


def migrate_channel_display_fields(channels: object) -> bool:
    """Migrate legacy channel display settings in-place.

    Only translates the legacy boolean flags into their replacements; the
    remaining fields fall back to the model defaults, so channels without
    legacy settings are left untouched (no spurious config rewrite).
    """
    if not isinstance(channels, dict):
        return False
    migrated = False
    for channel_cfg in channels.values():
        if not isinstance(channel_cfg, dict):
            continue
        legacy = channel_cfg.pop("filter_tool_messages", None)
        if legacy is not None:
            channel_cfg.setdefault("show_tool_calls", not bool(legacy))
            channel_cfg.setdefault("show_tool_results", not bool(legacy))
            migrated = True
        legacy_thinking = channel_cfg.pop("filter_thinking", None)
        if legacy_thinking is not None:
            channel_cfg.setdefault("show_thinking", not bool(legacy_thinking))
            migrated = True
    return migrated


def migrate_project_directory_config(data: object) -> bool:
    """Move the legacy Coding Mode directory into the Agent root once."""
    if not isinstance(data, dict):
        return False
    coding_mode = data.get("coding_mode")
    if not isinstance(coding_mode, dict) or "project_dir" not in coding_mode:
        return False
    legacy_project_dir = coding_mode.pop("project_dir")
    if "project_dir" in data:
        return True
    if isinstance(legacy_project_dir, str):
        stripped = legacy_project_dir.strip()
        data["project_dir"] = stripped or None
    else:
        data["project_dir"] = None
    return True


def migrate_agent_mail_credentials(
    data: object,
    workspace_dir: Path,
) -> bool:
    """Move legacy plaintext mailbox secrets into ``credentials.yaml``.

    The encrypted record is written before the caller removes the plaintext
    fields from ``agent.json``.  A credential-store failure therefore leaves
    the legacy file untouched instead of losing the only usable copy.
    """
    if not isinstance(data, dict):
        return False
    mail_data = data.get("mail")
    if not isinstance(mail_data, dict):
        return False
    credential_data = mail_data.get("credential")
    if not isinstance(credential_data, dict):
        return False

    present_fields = {
        field_name
        for field_name in AGENT_MAIL_SECRET_FIELDS
        if field_name in credential_data
    }
    if not present_fields:
        return False

    incoming_mail = AgentMailConfig.model_validate(mail_data)
    incoming_values = {
        field_name: getattr(incoming_mail.credential, field_name)
        for field_name in present_fields
    }

    # A manually edited legacy file may contain only the one changed secret.
    # Hydrate the other fields first, then let explicitly present values win.
    merged_mail = incoming_mail.model_copy(deep=True)
    for field_name in AGENT_MAIL_SECRET_FIELDS:
        setattr(merged_mail.credential, field_name, "")
    hydrate_agent_mail_credentials(workspace_dir, merged_mail)
    for field_name, value in incoming_values.items():
        setattr(merged_mail.credential, field_name, value)

    save_agent_mail_credentials(workspace_dir, merged_mail)
    for field_name in present_fields:
        credential_data.pop(field_name, None)
    return True


def load_agent_config(  # pylint: disable=too-many-branches,too-many-statements
    agent_id: str,
) -> AgentProfileConfig:
    """Load an agent configuration with fingerprint-based caching.

    The fingerprint detects same-mtime atomic replacements. Each loaded model
    also records a content digest used to reject stale saves.

    Args:
        agent_id: Agent ID to load

    Returns:
        AgentProfileConfig: Complete agent configuration

    Raises:
        ConfigurationException: If agent ID not found in root config
    """
    from .utils import (
        load_config,
        _migrate_last_dispatch_state,
        _agent_config_cache,
        _agent_config_lock,
    )

    config = load_config()

    if agent_id not in config.agents.profiles:
        raise ConfigurationException(
            config_key="agent",
            message=f"Agent '{agent_id}' not found in config",
        )

    agent_ref = config.agents.profiles[agent_id]
    workspace_dir = Path(agent_ref.workspace_dir).expanduser()
    agent_config_path = workspace_dir / "agent.json"

    if not agent_config_path.exists():
        logger.warning(
            "Agent '%s' has no agent.json at %s; rebuilding it from the root "
            "defaults. Agent-scoped settings that are not part of those "
            "defaults (for example a previously selected model) cannot be "
            "restored here.",
            sanitize_log_value(agent_id),
            sanitize_log_value(str(agent_config_path)),
        )
        fallback_config = build_fallback_agent_profile_config(agent_id, config)
        # Save for future use
        save_agent_config(agent_id, fallback_config)
        return fallback_config

    with _agent_config_lock:
        try:
            current_fingerprint = _agent_config_fingerprint(agent_config_path)
        except OSError as exc:
            raise ConfigurationException(
                config_key="agent",
                message=f"Agent '{agent_id}' config is temporarily unavailable",
            ) from exc
        cached_entry = _agent_config_cache.get(agent_id)
        if (
            isinstance(cached_entry, _AgentConfigCacheEntry)
            and cached_entry.fingerprint == current_fingerprint
        ):
            return cached_entry.config.model_copy(deep=True)

        try:
            raw_content, current_fingerprint = _read_agent_config_snapshot(
                agent_config_path,
            )
            content_digest = hashlib.sha256(raw_content).digest()
            data = json.loads(raw_content)
        except UnicodeDecodeError as exc:
            raise ConfigurationException(
                config_key="agent",
                message=(
                    f"Agent '{agent_id}' configuration file is corrupted "
                    f"(invalid UTF-8 encoding). Path: {agent_config_path}. "
                    f"Please repair or delete it. Error: {exc}"
                ),
            ) from exc
        except json.JSONDecodeError as exc:
            raise ConfigurationException(
                config_key="agent",
                message=(
                    f"Agent '{agent_id}' configuration file contains "
                    f"invalid JSON. Path: {agent_config_path}. Error: {exc}"
                ),
            ) from exc

        try:
            _assert_agent_config_unchanged(
                agent_config_path,
                content_digest,
                agent_id,
            )
        except AgentConfigConflictError:
            _agent_config_cache.pop(agent_id, None)
            raise
        last_dispatch_migrated = False
        last_dispatch_migration_failed = False
        migration_write_failed = False
        mail_credentials_migrated = migrate_agent_mail_credentials(
            data,
            workspace_dir,
        )
        if "last_dispatch" in data:
            try:
                _migrate_last_dispatch_state(
                    workspace_dir,
                    data["last_dispatch"],
                )
            except Exception:
                last_dispatch_migration_failed = True
                logger.exception(
                    f"Failed to migrate last dispatch state for agent "
                    f"{agent_id}",
                )
            else:
                data.pop("last_dispatch")
                last_dispatch_migrated = True
        project_dir_migrated = migrate_project_directory_config(data)

        # Match the existing migration behavior: migrate this workspace only
        # when its agent configuration is loaded.
        channels = data.get("channels")
        weixin_migrated = False
        if isinstance(channels, dict) and "weixin" in channels:
            legacy = channels.pop("weixin")
            channels.setdefault("wechat", legacy)
            weixin_migrated = True

        if isinstance(channels, dict):
            display_migrated = migrate_channel_display_fields(channels)
            access_control_migrated = _migrate_access_control_fields(
                channels,
                workspace_dir,
            )
        else:
            display_migrated = False
            access_control_migrated = False

        migrations_applied = (
            project_dir_migrated,
            mail_credentials_migrated,
            weixin_migrated,
            display_migrated,
            access_control_migrated,
            last_dispatch_migrated,
        )
        if any(migrations_applied):
            try:
                _assert_agent_config_unchanged(
                    agent_config_path,
                    content_digest,
                    agent_id,
                )
                if not mail_credentials_migrated and (
                    project_dir_migrated or weixin_migrated or display_migrated
                ):
                    import uuid as _uuid
                    import shutil as _shutil

                    if project_dir_migrated:
                        migration_name = "project-dir"
                    elif display_migrated:
                        migration_name = "channel-display"
                    else:
                        migration_name = "weixin"
                    backup_path = agent_config_path.with_suffix(
                        f".{_uuid.uuid4().hex[:8]}."
                        f"{migration_name}-migrate.bak",
                    )
                    _shutil.copy2(agent_config_path, backup_path)
                write_json_atomic(agent_config_path, data)
                content_digest = _json_payload_digest(data)
                try:
                    current_fingerprint = _agent_config_fingerprint(
                        agent_config_path,
                    )
                except OSError:
                    pass
            except AgentConfigConflictError:
                _agent_config_cache.pop(agent_id, None)
                raise
            except OSError:
                migration_write_failed = True
                logger.exception(
                    f"Failed to persist agent config migration for "
                    f"{agent_id}",
                )

        # Normalize legacy ~/.copaw-bound paths to current WORKING_DIR.
        # This keeps QWENPAW_WORKING_DIR effective even if existing agent.json
        # contains older hard-coded paths like "~/.copaw/media".
        # NOTE: this transform is applied in-memory only; it must not be
        # persisted back to disk.
        try:
            from .utils import _normalize_working_dir_bound_paths

            data = _normalize_working_dir_bound_paths(data)
        except Exception:
            pass

        # Pre-validate MCP clients: skip invalid ones so a
        # single misconfigured MCP client does not prevent the
        # entire agent from loading.
        from .utils import sanitize_mcp_clients

        sanitize_mcp_clients(data, agent_id)
        _sanitize_loop_config(data, agent_id)

        agent_config = AgentProfileConfig(**data)
        hydrate_agent_mail_credentials(workspace_dir, agent_config.mail)
        agent_config.record_source_digest(content_digest)

        if migration_write_failed or last_dispatch_migration_failed:
            _agent_config_cache.pop(agent_id, None)
        else:
            _agent_config_cache[agent_id] = _AgentConfigCacheEntry(
                config=agent_config.model_copy(deep=True),
                fingerprint=current_fingerprint,
            )

        return agent_config.model_copy(deep=True)


def save_agent_config(  # pylint: disable=too-many-branches,too-many-statements
    agent_id: str,
    agent_config: AgentProfileConfig,
) -> None:
    """Save agent configuration to workspace/agent.json and invalidate cache.

    Args:
        agent_id: Agent ID
        agent_config: Complete agent configuration to save

    Raises:
        ValueError: If agent ID not found in root config
    """
    from .utils import (
        load_config,
        _agent_config_cache,
        _agent_config_lock,
    )

    config = load_config()

    if agent_id not in config.agents.profiles:
        raise ConfigurationException(
            config_key="agent",
            message=f"Agent '{agent_id}' not found in config",
        )

    agent_ref = config.agents.profiles[agent_id]
    workspace_dir = Path(agent_ref.workspace_dir).expanduser()
    agent_config_path = workspace_dir / "agent.json"
    candidate = agent_config.model_copy(deep=True)
    with _agent_config_lock:
        from ..drivers.errors import CredentialNotFoundError

        credential_store = None
        previous_mail_credential = None
        mail_credential_updated = False
        try:
            source_digest = candidate.source_digest()
            if source_digest is not None:
                _assert_agent_config_unchanged(
                    agent_config_path,
                    source_digest,
                    agent_id,
                )

            cached_entry = _agent_config_cache.get(agent_id)
            had_mail = bool(
                isinstance(cached_entry, _AgentConfigCacheEntry)
                and cached_entry.config.mail is not None,
            )
            if (
                not had_mail
                and not isinstance(cached_entry, _AgentConfigCacheEntry)
                and agent_config_path.is_file()
            ):
                try:
                    persisted = json.loads(
                        agent_config_path.read_text(encoding="utf-8"),
                    )
                    had_mail = isinstance(persisted, dict) and (
                        persisted.get("mail") is not None
                    )
                except (OSError, json.JSONDecodeError):
                    pass

            if candidate.mail is not None or had_mail:
                credential_store = _agent_mail_credential_store(workspace_dir)
                try:
                    previous_mail_credential = credential_store.get_sync(
                        AGENT_MAIL_CREDENTIAL_REF,
                    )
                except CredentialNotFoundError:
                    previous_mail_credential = None
                save_agent_mail_credentials(workspace_dir, candidate.mail)
                mail_credential_updated = True

            payload = candidate.model_dump(exclude_none=True)
            saved_digest = _json_payload_digest(payload)
            if not candidate.uses_scroll_history:
                from ..agents.context.scroll.sync import (
                    invalidate_agent_migration,
                )

                invalidate_agent_migration(workspace_dir)
            write_json_atomic(
                agent_config_path,
                payload,
                retry_windows_replace=True,
            )
            candidate.record_source_digest(saved_digest)
            agent_config.record_source_digest(saved_digest)
            try:
                saved_fingerprint = _agent_config_fingerprint(
                    agent_config_path,
                )
            except OSError:
                _agent_config_cache.pop(agent_id, None)
            else:
                _agent_config_cache[agent_id] = _AgentConfigCacheEntry(
                    config=candidate.model_copy(deep=True),
                    fingerprint=saved_fingerprint,
                )
        except Exception:
            # Keep the public agent config and its referenced credential on the
            # same logical version when JSON publication fails.
            if credential_store is not None and mail_credential_updated:
                try:
                    if previous_mail_credential is None:
                        credential_store.delete_sync(
                            AGENT_MAIL_CREDENTIAL_REF,
                        )
                    else:
                        credential_store.put_sync(previous_mail_credential)
                except Exception:  # pylint: disable=broad-except
                    logger.exception(
                        "Failed to restore mail credential after agent config "
                        "write failure for %s",
                        sanitize_log_value(agent_id),
                    )
            _agent_config_cache.pop(agent_id, None)
            raise


def mutate_agent_config(
    agent_id: str,
    mutator: Callable[[AgentProfileConfig], None],
) -> AgentProfileConfig:
    """Apply one agent-profile mutation as an atomic transaction."""
    from .utils import _agent_config_lock

    with _agent_config_lock:
        candidate = load_agent_config(agent_id)
        mutator(candidate)
        save_agent_config(agent_id, candidate)
        return candidate.model_copy(deep=True)


async def load_agent_config_async(agent_id: str) -> AgentProfileConfig:
    """Load an agent configuration without blocking the event loop."""
    from ..utils.io_utils import run_sync_io

    return await run_sync_io(load_agent_config, agent_id)


async def update_agent_config_async(
    agent_id: str,
    updater: Callable[[AgentProfileConfig], Any],
) -> AgentProfileConfig:
    """Atomically read, mutate, and durably save one agent configuration.

    The complete transaction runs in a worker thread while holding the
    same re-entrant lock used by synchronous readers and writers. This
    avoids blocking the event loop without introducing an await boundary
    between the read and write phases.
    """
    from ..utils.io_utils import run_sync_io

    return await run_sync_io(mutate_agent_config, agent_id, updater)


def migrate_legacy_config_to_multi_agent() -> bool:
    """Migrate legacy single-agent config to new multi-agent structure.

    Returns:
        bool: True if migration was performed, False if already migrated
    """
    from .utils import load_config, save_config

    config = load_config()

    # Check if already migrated (new structure has only AgentProfileRef)
    if "default" in config.agents.profiles:
        agent_ref = config.agents.profiles["default"]
        # If it's already a AgentProfileRef, migration done
        if isinstance(agent_ref, AgentProfileRef):
            # Check if default agent config exists
            workspace_dir = Path(agent_ref.workspace_dir).expanduser()
            agent_config_path = workspace_dir / "agent.json"
            if agent_config_path.exists():
                return False  # Already migrated

    # Perform migration
    print("Migrating legacy config to multi-agent structure...")

    # Extract legacy agent configuration
    legacy_agents = config.agents

    # Create default agent workspace
    default_workspace = Path(f"{WORKING_DIR}/workspaces/default").expanduser()
    default_workspace.mkdir(parents=True, exist_ok=True)

    # Inherit the global active model so the new agent.json has a valid
    # active_model pointer from the start (fixes #4937).
    try:
        from ..providers import ProviderManager

        global_active_model = ProviderManager.get_instance().get_active_model()
    except Exception:
        global_active_model = None
        logger.info(
            "Could not resolve global active model during migration; "
            "agent will be created without active_model.",
        )

    # Create default agent configuration from legacy settings
    default_agent_config = AgentProfileConfig(
        id="default",
        name="Default Agent",
        description="Default QwenPaw agent",
        workspace_dir=str(default_workspace),
        channels=config.channels if config.channels else None,
        mcp=config.mcp if config.mcp else None,
        heartbeat=(
            legacy_agents.defaults.heartbeat
            if legacy_agents.defaults
            else None
        ),
        running=(
            legacy_agents.running
            if legacy_agents.running
            else AgentsRunningConfig()
        ),
        llm_routing=(
            legacy_agents.llm_routing
            if legacy_agents.llm_routing
            else AgentsLLMRoutingConfig()
        ),
        system_prompt_files=(
            legacy_agents.system_prompt_files
            if legacy_agents.system_prompt_files
            else ["AGENTS.md", "SOUL.md", "PROFILE.md"]
        ),
        tools=config.tools if config.tools else None,
        security=config.security if config.security else None,
        active_model=global_active_model,
    )

    # Save default agent configuration to workspace
    agent_config_path = default_workspace / "agent.json"
    with open(agent_config_path, "w", encoding="utf-8") as f:
        json.dump(
            default_agent_config.model_dump(exclude_none=True),
            f,
            ensure_ascii=False,
            indent=2,
        )

    # Migrate existing workspace files from legacy default working dir.
    # When QWENPAW_WORKING_DIR is customized, historical data may still exist
    # under "~/.copaw".
    old_workspace = Path("~/.copaw").expanduser().resolve()

    # Move sessions, memory, and other workspace files
    for item_name in ["sessions", "memory", "jobs.json"]:
        old_path = old_workspace / item_name
        if old_path.exists():
            new_path = default_workspace / item_name
            if not new_path.exists():
                import shutil

                if old_path.is_dir():
                    shutil.copytree(old_path, new_path)
                else:
                    shutil.copy2(old_path, new_path)
                print(f"  Migrated {item_name} to default workspace")

    # Copy markdown files (AGENTS.md, SOUL.md, PROFILE.md)
    for md_file in ["AGENTS.md", "SOUL.md", "PROFILE.md"]:
        old_md = old_workspace / md_file
        if old_md.exists():
            new_md = default_workspace / md_file
            if not new_md.exists():
                import shutil

                shutil.copy2(old_md, new_md)
                print(f"  Migrated {md_file} to default workspace")

    # Update root config.json to new structure
    # CRITICAL: Preserve legacy agent fields for downgrade compatibility
    config.agents = AgentsConfig(
        active_agent="default",
        profiles={
            "default": AgentProfileRef(
                id="default",
                workspace_dir=str(default_workspace),
            ),
        },
        # Preserve legacy fields with values from migrated agent config
        running=default_agent_config.running,
        llm_routing=default_agent_config.llm_routing,
        language=(
            default_agent_config.language
            if hasattr(default_agent_config, "language")
            else "zh"
        ),
        system_prompt_files=default_agent_config.system_prompt_files,
    )

    # IMPORTANT: Keep channels, mcp, tools, security in root config for
    # backward compatibility. Do NOT clear these fields.
    # Old versions expect these fields to exist with valid values.

    save_config(config)

    print("Migration completed successfully!")
    print(f"  Default agent workspace: {default_workspace}")
    print(f"  Default agent config: {agent_config_path}")

    return True


def get_model_max_input_length(
    agent_config: "AgentProfileConfig",
) -> int:
    """Return the active model's resolved context window.

    Delegates to ``Provider.get_context_size`` — the SAME resolution the
    compaction trigger uses (explicit ``max_input_length`` > static
    context-window catalog > 128k default) — so /history, usage%%, and
    daemon status can never disagree with when compression actually fires.
    Falls back to 128 * 1024 (131072) if the provider is unavailable.
    Accepts an already-loaded *agent_config* to avoid redundant file I/O
    on hot paths (pre_reasoning, compact_context, summarize, etc.).
    """
    from ..providers import ProviderManager

    model_slot = agent_config.active_model
    # Fallback: if agent.json doesn't have active_model, try ProviderManager
    if not model_slot or not model_slot.provider_id:
        try:
            manager = ProviderManager.get_instance()
            model_slot = manager.get_active_model()
        except Exception:
            pass

    if model_slot and model_slot.provider_id and model_slot.model:
        try:
            manager = ProviderManager.get_instance()
            provider = manager.get_provider(model_slot.provider_id)
            if provider:
                return provider.get_context_size(model_slot.model)
        except Exception:
            pass
    logger.debug(
        "Could not resolve max_input_length for agent '%s' "
        "(active_model=%s), falling back to 128K default.",
        getattr(agent_config, "id", "?"),
        agent_config.active_model,
    )
    return 128 * 1024
