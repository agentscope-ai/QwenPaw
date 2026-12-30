/** Stable host contracts distributed in @qwenpaw/plugin-sdk. */
import type React from "react";

export type Localized<T> = T | ((locale: string) => T);

export interface Disposable {
  dispose(): void;
}

export type HostThemeMode = "light" | "dark";

export interface HostAgentInfo {
  id: string;
}

export interface HostSessionInfo {
  id: string;
}

/** Candidates only edit the current composer; they never submit a request. */
export interface ChatTriggerCandidate {
  id: string;
  label: React.ReactNode;
  insertText: string;
  description?: React.ReactNode;
  continueQuery?: boolean;
}

export type ChatTriggerScope = Readonly<
  Pick<ComposerSnapshot, "agentId" | "chatId" | "sessionId">
>;

/** Next conversation UI only. Lower priority values run first; default is 100. */
export interface ChatInputTrigger {
  id: string;
  trigger: string;
  position: "start" | "word";
  priority?: number;
  enabled?(scope: ChatTriggerScope): boolean;
  acceptsQuery?(query: string): boolean;
  search(
    query: string,
    signal: AbortSignal,
    scope: ChatTriggerScope,
  ): Promise<readonly ChatTriggerCandidate[]>;
}

export interface ChatPromptItem {
  label?: React.ReactNode;
  value: string;
}

export interface ChatSuggestionItem {
  label?: React.ReactNode;
  value: string;
}

/** Explicit action identity; overrides apply only to existing actions in the new chat. */
/** Display-only controls. State and commands remain owned by QwenPaw. */
export type ChatComposerControlTarget = "send" | "stop" | "model";
export interface ChatComposerControlProps {
  readonly target: ChatComposerControlTarget;
  readonly label: string;
  readonly disabled: boolean;
  readonly pending: boolean;
  readonly defaultControl: React.ReactNode;
  /** Invoke the current host action; stale/disabled registrations are ignored. */
  readonly activate: () => Promise<void>;
}
export type ChatComposerControlRenderer = (
  props: ChatComposerControlProps,
) => React.ReactNode;

export type ChatActionTarget =
  | { builtin: "copy" | "fork" }
  | { pluginId: string; id: string };

export interface ChatActionSpec {
  /** Stable id, used for dispose tracking and deduplication. */
  id: string;
  icon?: React.ReactElement;
  /** Either `render` or `onClick` (render wins if both supplied). */
  render?: (ctx: { data: unknown }) => React.ReactElement;
  onClick?: (ctx: { data: unknown }) => void;
}

export interface OverrideRecord {
  kind: string;
  field: string;
  pluginId: string;
  supersededPluginId?: string;
  detail?: string;
  timestamp: number;
}

export interface WelcomeRenderProps {
  greeting?: React.ReactNode;
  description?: React.ReactNode;
  avatar?: string | React.ReactNode;
  prompts?: ChatPromptItem[];
  onSubmit: (data: { query: string; fileList?: unknown[] }) => void;
}

/** Plugin-supplied welcome render: either a fn (receives SDK props) or a plain node. */
export type WelcomeRenderValue =
  | ((props: WelcomeRenderProps) => React.ReactElement)
  | React.ReactNode;

/** Opaque request/response data. Plugin authors can cast if they need strong typing. */
export type ChatRequestData = Record<string, unknown>;
export type ChatResponseData = Record<string, unknown>;

export type ChatRequestRenderFn = (ctx: {
  data: ChatRequestData;
  fallback: () => React.ReactElement;
}) => React.ReactNode;

export type ChatResponseRenderFn = (ctx: {
  data: ChatResponseData;
  isLast?: boolean;
  fallback: () => React.ReactElement;
}) => React.ReactNode;

export type ChatRequestSlotFn = (ctx: {
  data: ChatRequestData;
}) => React.ReactNode;
export type ChatResponseSlotFn = (ctx: {
  data: ChatResponseData;
  isLast?: boolean;
}) => React.ReactNode;

export type ChatRequestPayloadTransform = (ctx: {
  payload: Record<string, unknown>;
  sessionId: string;
  selectedAgent: string;
}) => Record<string, unknown> | void;

/** Detached presentation data for an expanded, read-only tool step. */
export interface ChatToolSnapshotProps {
  readonly source: Readonly<
    | { kind: "chat"; agentId: string; chatId: string }
    | { kind: "inbox-run"; agentId: string; runId: string }
  >;
  readonly toolName: string;
  readonly status:
    | "running"
    | "completed"
    | "failed"
    | "interrupted"
    | "unknown";
  readonly input: unknown;
  readonly output: unknown;
}

export interface ChatToolRenderOptions {
  /** Adds a command-free summary above the built-in snapshot details. */
  renderSnapshot?: React.ComponentType<ChatToolSnapshotProps>;
}

/** An assistant fenced block. Identity stays stable as source grows. */
export interface ChatCodeBlockProps {
  source: string;
  language: string;
  isStreaming: boolean;
  messageId: string;
  /** Stable during append-only streaming and Markdown reparsing, not a persistence key. */
  blockId: string;
  agentId: string;
  /** SDK session identity; the host resolves the backend identity on submit. */
  sessionId: string;
  fallback: () => React.ReactElement;
}

export interface ChatSubmitInput {
  query: string;
  agentId: string;
  sessionId: string;
}

/** @since 1.2.0 A model identity without provider credentials. */
export interface ModelSelection {
  readonly provider_id: string;
  readonly model_id: string;
}

/** @since 1.2.0 Host-issued draft snapshot; pass the original object to replace. */
export interface ComposerSnapshot {
  readonly agentId: string;
  readonly sessionId: string | null;
  readonly chatId: string | null;
  readonly text: string;
  readonly revision: number;
}

/**
 * Theme roles a plugin may override: `styles/tokens.css` roles without the
 * `--app-` prefix. The set is closed on purpose — the remaining `--app-*`
 * roles stay host implementation details.
 *
 * The first six shipped with the original slice. The semantic colour roles
 * below them require `sdk.version >= 1.2.0` and the `themeTokens` capability.
 */
export type ThemeTokenKey =
  | "bg"
  | "surface"
  | "surface-raised"
  | "border"
  | "text"
  | "text-secondary"
  // Semantic colour surface — requires sdk.version >= 1.2.0.
  | "surface-subtle"
  | "surface-sunken"
  | "shell-bg"
  | "text-tertiary"
  | "text-quaternary"
  | "border-subtle"
  | "border-strong"
  | "accent"
  | "accent-hover"
  | "accent-active"
  | "accent-soft"
  | "accent-soft-hover"
  | "accent-faint"
  | "accent-ring"
  | "accent-border"
  | "accent-text"
  | "success"
  | "success-bg"
  | "success-border"
  | "success-text"
  | "warning"
  | "warning-bg"
  | "warning-border"
  | "warning-text"
  | "error"
  | "error-bg"
  | "error-border"
  | "error-text"
  | "info-bg"
  | "info-border"
  | "info-text";

/** Both schemes are required, so a theme can never leave one unreadable. */
export interface ThemeTokenValue {
  light: string;
  dark: string;
}

export type ThemeTokenOverrides = Partial<
  Record<ThemeTokenKey, ThemeTokenValue>
>;

export interface QwenPawChatNamespace {
  /** @since 1.2.0 No active composer yields null; stale replacement returns false. */
  composer: {
    read(): ComposerSnapshot | null;
    replace(snapshot: ComposerSnapshot, text: string): boolean;
    /** Current draft's QwenPaw provider model. External engines and stale selections can return null. */
    model(): Promise<ModelSelection | null>;
  };
  /** Last registration for a language wins; disposing it restores the previous one. */
  codeBlock(
    pluginId: string,
    language: string,
    component: React.ComponentType<ChatCodeBlockProps>,
  ): Disposable;
  /** Resolves on queue admission, not on completion. Never consumes the composer. */
  submit(pluginId: string, input: ChatSubmitInput): Promise<void>;
  welcome: {
    set(
      pluginId: string,
      partial: Partial<{
        greeting: Localized<React.ReactNode>;
        description: Localized<React.ReactNode>;
        avatar: Localized<string | React.ReactNode>;
        nick: Localized<string | React.ReactNode>;
        prompts: Localized<ChatPromptItem[]>;
      }>,
    ): Disposable;
    /** Whole-section replacement. Wins over set() fields. */
    render(pluginId: string, value: WelcomeRenderValue): Disposable;
  };
  theme: {
    set(
      pluginId: string,
      partial: Partial<{ colorPrimary: string }>,
    ): Disposable;
    /**
     * Override semantic theme roles for light and dark schemes at once.
     * Later registrations win per token; disposing falls back to the
     * registration below it.
     */
    overrideTokens(pluginId: string, tokens: ThemeTokenOverrides): Disposable;
  };
  leftHeader: {
    set(
      pluginId: string,
      partial: Partial<{
        logo: Localized<string | React.ReactNode>;
        title: Localized<React.ReactNode>;
      }>,
    ): Disposable;
    /** Whole-section replacement. Wins over set() fields. */
    render(pluginId: string, node: React.ReactNode): Disposable;
  };
  rightHeader: {
    /** Append-only — host's default header controls (session/model/history) always render. */
    add(
      pluginId: string,
      node: React.ReactNode,
      opts?: { id?: string; order?: number },
    ): Disposable;
  };
  sender: {
    /** Next page only. Null hides the control without unmounting its owner. */
    renderControl(
      pluginId: string,
      target: ChatComposerControlTarget,
      renderer: ChatComposerControlRenderer | null,
    ): Disposable;
    addTrigger(pluginId: string, trigger: ChatInputTrigger): Disposable;
    set(
      pluginId: string,
      partial: Partial<{
        placeholder: Localized<string>;
        disclaimer: Localized<React.ReactNode>;
      }>,
    ): Disposable;
    addPrefix(
      pluginId: string,
      node: React.ReactNode,
      opts?: { id?: string; order?: number },
    ): Disposable;
    addSuggestion(
      pluginId: string,
      item: { id?: string; items: Localized<ChatSuggestionItem[]> },
    ): Disposable;
  };
  actions: {
    add(pluginId: string, spec: ChatActionSpec): Disposable;
    /** New chat only. null hides; disposal restores the previous registration. */
    override(
      pluginId: string,
      target: ChatActionTarget,
      replacement: ChatActionSpec | null,
    ): Disposable;
  };
  requestActions: {
    add(pluginId: string, spec: ChatActionSpec): Disposable;
    /** New chat only. null hides; disposal restores the previous registration. */
    override(
      pluginId: string,
      target: ChatActionTarget,
      replacement: ChatActionSpec | null,
    ): Disposable;
  };
  requestPayload: {
    add(
      pluginId: string,
      fn: ChatRequestPayloadTransform,
      opts?: { id?: string; order?: number },
    ): Disposable;
  };
  request: {
    /** Whole-bubble replacement for the user request card. */
    render(pluginId: string, fn: ChatRequestRenderFn): Disposable;
    /** Insert a custom component above the user bubble. Returning null skips this bubble. */
    prepend(
      pluginId: string,
      fn: ChatRequestSlotFn,
      opts?: { id?: string; order?: number },
    ): Disposable;
    /** Insert a custom component below the user bubble. */
    append(
      pluginId: string,
      fn: ChatRequestSlotFn,
      opts?: { id?: string; order?: number },
    ): Disposable;
  };
  response: {
    /**
     * Configure the default assistant identity shown by the response card.
     * This intentionally reuses welcome.avatar/nick because the default
     * ResponseCard reads those fields.
     */
    set(
      pluginId: string,
      partial: Partial<{
        avatar: Localized<string | React.ReactNode>;
        nick: Localized<string | React.ReactNode>;
      }>,
    ): Disposable;
    /** Whole-bubble replacement for the assistant response card. */
    render(pluginId: string, fn: ChatResponseRenderFn): Disposable;
    /** Insert a custom component above the AI bubble. */
    prepend(
      pluginId: string,
      fn: ChatResponseSlotFn,
      opts?: { id?: string; order?: number },
    ): Disposable;
    /** Insert a custom component below the AI bubble. */
    append(
      pluginId: string,
      fn: ChatResponseSlotFn,
      opts?: { id?: string; order?: number },
    ): Disposable;
  };
  toolRender(
    pluginId: string,
    toolName: string,
    render: React.FC<Record<string, unknown>>,
    options?: ChatToolRenderOptions,
  ): Disposable;
  approval: {
    render(
      pluginId: string,
      sourceType: string,
      render: React.FC<{
        approval: {
          requestId: string;
          sessionId: string;
          rootSessionId?: string;
          agentId: string;
          toolName: string;
          severity: string;
          findingsCount: number;
          findingsSummary: string;
          toolParams: Record<string, unknown>;
          createdAt: number;
          timeoutSeconds: number;
          sourceType: string;
        };
        onResolved: () => void;
      }>,
    ): Disposable;
  };
  card(
    pluginId: string,
    cardName: string,
    render: React.FC<Record<string, unknown>>,
  ): Disposable;
  /** Tear down every registration from this plugin. Useful for future hot-unload. */
  disposeAll(pluginId: string): void;
}

export interface QwenPawHostNamespace {
  // ── Shared dependencies (attached by hostExternals.ts) ────────────────────
  React: typeof React;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  ReactDOM: any;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  antd: any;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  antdIcons: any;
  apiBaseUrl: string;
  getApiUrl(path: string): string;
  getApiToken(): string | null;
  prepareBrowserSession(appId: string): Promise<number | null>;
  usesBrowserSession(appId: string): boolean;

  // ── Hooks (call only inside plugin-supplied React components) ─────────────
  useTheme(): HostThemeMode;
  useLocale(): string;
  useSelectedAgent(): HostAgentInfo;
  useCurrentSession(): HostSessionInfo | null;

  // ── Imperative getters (safe outside React render) ────────────────────────
  getSelectedAgentId(): string;
  /** @since 1.2.0 Validate availability and perform the normal host selection. */
  selectAgent(agentId: string): Promise<void>;
  getCurrentSessionId(): string | null;
  openExternalLink(url: string): void;

  /** Auth-aware fetch. Automatically injects `Authorization` and `X-Agent-Id`. */
  fetch(path: string, init?: RequestInit): Promise<Response>;
}

export interface QwenPawAuditNamespace {
  overrides(): OverrideRecord[];
}

export interface MemoryBackendExtension {
  id: string;
  label: string;
  configPath?: string[];
  tabKey?: string;
  ConfigComponent?: React.ComponentType;
  available?: boolean;
}

export interface QwenPawMemoryBackendsNamespace {
  register(pluginId: string, extension: MemoryBackendExtension): Disposable;
}

/** @since 1.1.0 Harness frontend settings contributions. */
export interface HarnessSettingsProps {
  backendId: string;
  value: Record<string, unknown>;
  onChange(value: Record<string, unknown>): void;
  open: boolean;
}

/** @since 1.1.0 */
export interface HarnessFrontendExtension {
  backendId: string;
  SettingsComponent?: React.ComponentType<HarnessSettingsProps>;
}

/** @since 1.1.0 */
export interface QwenPawHarnessesNamespace {
  register(pluginId: string, extension: HarnessFrontendExtension): Disposable;
}

export interface PluginRouteDeclaration {
  path: string;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  component: React.ComponentType<any>;
  /** Resolved using the current Console language; callbacks must be pure. */
  label: Localized<string>;
  /** Optional localized page/browser title. Omit to retain the path fallback. */
  title?: Localized<string>;
  icon?: string;
  priority?: number;
}

export type MenuLocation =
  | "primary.agentScoped"
  | "primary.settings"
  | "userMenu";
export interface MenuItem {
  id: string;
  location?: MenuLocation;
  parentId?: string;
  before?: string;
  after?: string;
  order?: number;
  label: string | (() => React.ReactNode);
  icon?: React.ComponentType<any> | React.ReactNode;
  route?: string;
  href?: string;
  visible?: () => boolean;
  isGroup?: boolean;
  divider?: boolean;
}
export type RouteDomain =
  | "chat"
  | "tasks"
  | "workspace"
  | "extensions"
  | "settings";
export type RouteScope = "global" | "agent" | "session" | "workspace";
export type RouteLayout = "standard" | "workbench" | "immersive";
export type RouteNavigation = "rail" | "context" | "settings" | "search-only";

export interface RouteMeta {
  domain: RouteDomain;
  title: Localized<string>;
  description?: Localized<string>;
  scope: RouteScope;
  layout: RouteLayout;
  navigation: RouteNavigation;
}

export interface Route {
  id: string;
  path: string;
  caseSensitive?: boolean;
  component: React.ComponentType<any>;
  meta?: RouteMeta;
}

export type RouteWrapper = (
  Inner: React.ComponentType<any>,
) => React.ComponentType<any>;

export type SlotName = string;
export type SlotKind = "fill" | "replace";
export interface SlotOpts {
  id?: string;
  order?: number;
  visible?: () => boolean;
  before?: string;
  after?: string;
}

export type SlotRenderer = (
  defaultContent?: React.ReactNode,
) => React.ReactNode;
export interface SlotInfo {
  name: SlotName;
  kind: SlotKind;
  source: string;
  id?: string;
  order?: number;
}
/** @since 1.2.0 */
export interface QwenPawMenuNamespace {
  add(pluginId: string, item: MenuItem | MenuItem[]): Disposable;
  replace(pluginId: string, targetId: string, item: MenuItem): Disposable;
  remove(targetId: string): void;
  snapshot(location?: MenuLocation): MenuItem[];
}
/** @since 1.2.0 */
export interface QwenPawRouteNamespace {
  add(pluginId: string, route: Route | Route[]): Disposable;
  replace(
    pluginId: string,
    targetId: string,
    component: React.ComponentType<any>,
  ): Disposable;
  wrap(pluginId: string, targetId: string, wrapper: RouteWrapper): Disposable;
  remove(targetId: string): void;
}
/** @since 1.2.0 */
export interface QwenPawSlotNamespace {
  fill(
    pluginId: string,
    name: SlotName,
    render: SlotRenderer,
    opts?: SlotOpts,
  ): Disposable;
  replace(
    pluginId: string,
    name: SlotName,
    render: SlotRenderer,
    opts?: SlotOpts,
  ): Disposable;
  snapshot(): SlotInfo[];
}

export interface QwenPawWindowNamespace {
  /** @since 1.2.0 */
  menu: QwenPawMenuNamespace;
  /** @since 1.2.0 */
  route: QwenPawRouteNamespace;
  /** @since 1.2.0 */
  slot: QwenPawSlotNamespace;
  host: QwenPawHostNamespace;
  chat: QwenPawChatNamespace;
  audit: QwenPawAuditNamespace;
  memoryBackends: QwenPawMemoryBackendsNamespace;
  /** @since 1.1.0 */
  harnesses: QwenPawHarnessesNamespace;
  modules: Record<string, Record<string, unknown>>;
  paw?: {
    forApp(appId: string): import("./paw.js").PawSdk;
  };
  registerRoutes?(
    pluginId: string,
    routes: PluginRouteDeclaration[],
  ): Disposable;
  registerToolRender?(
    pluginId: string,
    renderers: Record<string, React.FC<Record<string, unknown>>>,
  ): void;
}

/** @since 1.2.0 Menu registration in the host registry. */
export type PluginMenuItem = MenuItem;

/** @since 1.2.0 Page components receive no required host-private props. */
export type PluginRoute = Omit<Route, "component"> & {
  component: React.ComponentType;
};
