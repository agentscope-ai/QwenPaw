/**
 * hostSdk/install.ts — attach `window.QwenPaw.chat`, `window.QwenPaw.host.*`
 * (hooks + fetch), and `window.QwenPaw.audit` to the global namespace.
 *
 * Call AFTER `installHostExternals()` from main.tsx.
 *
 * Public chat API (3 verbs to cover all intents):
 *   - set(pluginId, partial)  → shallow-merge specific option fields
 *   - render(pluginId, node)  → whole-section replacement (welcome / leftHeader)
 *   - add(pluginId, item)     → append to additive lists (rightHeader / sender.prefix / actions / …)
 */
import type React from "react";
import { chatExtensions } from "../registry/chatExtensions";
import { harnessNamespace } from "../harnesses";
import { auditStore } from "../registry/audit";
import { combineDisposables } from "../registry/types";
import {
  ChatScalar,
  EXTENDED_THEME_TOKENS,
  ThemeTokens,
} from "../registry/slotKeys";
import { getPluginSdkDeclaration } from "../registry/pluginSdk";
import type {
  ChatInputTrigger,
  ChatComposerControlTarget,
  ChatComposerControlRenderer,
  ChatActionSpec,
  ChatActionTarget,
  ChatApprovalRendererItem,
  ChatNodeItem,
  ChatRequestPayloadTransform,
  ChatRequestPayloadTransformItem,
  ChatRequestRenderFn,
  ChatRequestSlotFn,
  ChatResponseRenderFn,
  ChatResponseSlotFn,
  ChatScalarField,
  ChatScalarValues,
  ChatSlotItem,
  ChatSuggestionsItem,
  Disposable,
  OverrideRecord,
  ThemeTokenKey,
  ThemeTokenOverrides,
  WelcomeRenderFn,
} from "../registry/types";
import {
  useHostTheme,
  useHostLocale,
  useHostSelectedAgent,
  useHostCurrentSession,
  getSelectedAgentId,
  getCurrentSessionId,
} from "./hooks";
import { hostFetch } from "./fetch";
import { submitChat } from "./chatSubmit";
import { composer } from "./composer";
import { selectAgent } from "./selectAgent";
import { openExternalLink } from "../../utils/openExternalLink";
import type { ChatCodeBlockProps, ChatSubmitInput } from "../types/qwenpaw";

// ─────────────────────────────────────────────────────────────────────────────
// Plugin-facing API surface
// ─────────────────────────────────────────────────────────────────────────────

export type WelcomeRenderValue = WelcomeRenderFn | React.ReactNode;

interface WelcomePartial {
  greeting?: ChatScalarValues["welcome.greeting"];
  description?: ChatScalarValues["welcome.description"];
  avatar?: ChatScalarValues["welcome.avatar"];
  nick?: ChatScalarValues["welcome.nick"];
  prompts?: ChatScalarValues["welcome.prompts"];
}

interface LeftHeaderPartial {
  logo?: ChatScalarValues["header.leftLogo"];
  title?: ChatScalarValues["header.leftTitle"];
}

interface ThemePartial {
  colorPrimary?: ChatScalarValues["theme.colorPrimary"];
}

const THEME_TOKEN_KEYS: ReadonlySet<string> = new Set(
  Object.values(ThemeTokens),
);
const EXTENDED_THEME_TOKEN_KEYS: ReadonlySet<string> = new Set(
  Object.values(EXTENDED_THEME_TOKENS),
);
/** Capability a plugin must declare before using those roles. */
const EXTENDED_THEME_TOKENS_CAPABILITY = "themeTokens";

/**
 * Reject anything the token layer cannot honour.
 *
 * Unknown keys are an error rather than being ignored: silently dropping a
 * typo would leave the plugin author staring at an unchanged UI, and letting
 * arbitrary `--app-*` names through would widen a deliberately closed API.
 */
function validateThemeTokens(
  pluginId: string,
  tokens: ThemeTokenOverrides,
): ThemeTokenOverrides {
  const validated: ThemeTokenOverrides = {};
  for (const [key, value] of Object.entries(tokens)) {
    if (!THEME_TOKEN_KEYS.has(key)) {
      throw new Error(
        `[QwenPaw] chat.theme.overrideTokens: unknown token "${key}" from plugin "${pluginId}". ` +
          `Allowed tokens: ${Array.from(THEME_TOKEN_KEYS).join(", ")}.`,
      );
    }
    const light = value?.light;
    const dark = value?.dark;
    if (
      typeof light !== "string" ||
      light === "" ||
      typeof dark !== "string" ||
      dark === ""
    ) {
      throw new Error(
        `[QwenPaw] chat.theme.overrideTokens: token "${key}" from plugin "${pluginId}" ` +
          `must provide both "light" and "dark" values.`,
      );
    }
    // The semantic roles are newer than the original six, so using one is a
    // declaration: the plugin must say it was built for an SDK that has them.
    if (EXTENDED_THEME_TOKEN_KEYS.has(key)) {
      const declaration = getPluginSdkDeclaration(pluginId);
      if (!declaration) {
        throw new Error(
          `[QwenPaw] chat.theme.overrideTokens: token "${key}" from plugin "${pluginId}" ` +
            `requires the "${EXTENDED_THEME_TOKENS_CAPABILITY}" capability, ` +
            `but the plugin declares no SDK.`,
        );
      }
      // The backend already validated `sdk.version` against this capability
      // table, using PEP 440 semantics — `0!1.2.0` is the same release as
      // `1.2.0`. Re-parsing the raw string here rejected versions the backend
      // had accepted, so only the capability is checked.
      if (
        !declaration.capabilities.includes(EXTENDED_THEME_TOKENS_CAPABILITY)
      ) {
        throw new Error(
          `[QwenPaw] chat.theme.overrideTokens: token "${key}" from plugin "${pluginId}" ` +
            `requires the "${EXTENDED_THEME_TOKENS_CAPABILITY}" capability in ` +
            `sdk.capabilities, but the plugin does not declare it.`,
        );
      }
    }
    validated[key as ThemeTokenKey] = { light, dark };
  }
  return validated;
}

interface SenderPartial {
  placeholder?: ChatScalarValues["sender.placeholder"];
  disclaimer?: ChatScalarValues["sender.disclaimer"];
}

interface ResponsePartial {
  avatar?: ChatScalarValues["welcome.avatar"];
  nick?: ChatScalarValues["welcome.nick"];
}

export interface QwenPawChatNamespace {
  composer: typeof composer;
  codeBlock(
    pluginId: string,
    language: string,
    component: React.ComponentType<ChatCodeBlockProps>,
  ): Disposable;
  submit(pluginId: string, input: ChatSubmitInput): Promise<void>;
  welcome: {
    set(pluginId: string, partial: WelcomePartial): Disposable;
    render(pluginId: string, value: WelcomeRenderValue): Disposable;
  };
  theme: {
    set(pluginId: string, partial: ThemePartial): Disposable;
    /**
     * Override semantic theme roles for light and dark schemes at once.
     * Keys are `styles/tokens.css` roles without the `--app-` prefix; each
     * value must carry both schemes. Later registrations win per token.
     */
    overrideTokens(pluginId: string, tokens: ThemeTokenOverrides): Disposable;
  };
  leftHeader: {
    set(pluginId: string, partial: LeftHeaderPartial): Disposable;
    render(pluginId: string, node: React.ReactNode): Disposable;
  };
  rightHeader: {
    add(
      pluginId: string,
      node: React.ReactNode,
      opts?: { id?: string; order?: number },
    ): Disposable;
  };
  sender: {
    renderControl(
      pluginId: string,
      target: ChatComposerControlTarget,
      renderer: ChatComposerControlRenderer | null,
    ): Disposable;
    addTrigger(pluginId: string, trigger: ChatInputTrigger): Disposable;
    set(pluginId: string, partial: SenderPartial): Disposable;
    addPrefix(
      pluginId: string,
      node: React.ReactNode,
      opts?: { id?: string; order?: number },
    ): Disposable;
    addSuggestion(
      pluginId: string,
      item: { id?: string; items: ChatSuggestionsItem["items"] },
    ): Disposable;
  };
  actions: {
    add(pluginId: string, spec: ChatActionSpec): Disposable;
    override(
      pluginId: string,
      target: ChatActionTarget,
      replacement: ChatActionSpec | null,
    ): Disposable;
  };
  requestActions: {
    add(pluginId: string, spec: ChatActionSpec): Disposable;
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
    /** Whole-bubble replacement for the user request card. Wins over host default; prepend/append still render around it. */
    render(pluginId: string, fn: ChatRequestRenderFn): Disposable;
    /** Append a custom component above the user bubble. Returning null skips this bubble. */
    prepend(
      pluginId: string,
      fn: ChatRequestSlotFn,
      opts?: { id?: string; order?: number },
    ): Disposable;
    /** Append a custom component below the user bubble. */
    append(
      pluginId: string,
      fn: ChatRequestSlotFn,
      opts?: { id?: string; order?: number },
    ): Disposable;
  };
  response: {
    /** Configure the default assistant identity. Reuses welcome.avatar/nick because the vendor ResponseCard reads those fields. */
    set(pluginId: string, partial: ResponsePartial): Disposable;
    /** Whole-bubble replacement for the assistant response card. */
    render(pluginId: string, fn: ChatResponseRenderFn): Disposable;
    /** Append a custom component above the AI bubble. */
    prepend(
      pluginId: string,
      fn: ChatResponseSlotFn,
      opts?: { id?: string; order?: number },
    ): Disposable;
    /** Append a custom component below the AI bubble. */
    append(
      pluginId: string,
      fn: ChatResponseSlotFn,
      opts?: { id?: string; order?: number },
    ): Disposable;
  };
  toolRender: import("../types/qwenpaw").QwenPawChatNamespace["toolRender"];
  approval: {
    render(
      pluginId: string,
      sourceType: string,
      render: ChatApprovalRendererItem["render"],
    ): Disposable;
  };
  card(
    pluginId: string,
    cardName: string,
    render: React.FC<Record<string, unknown>>,
  ): Disposable;
  disposeAll(pluginId: string): void;
}

export interface QwenPawAuditNamespace {
  overrides(): OverrideRecord[];
}

// ─────────────────────────────────────────────────────────────────────────────
// Internal helpers
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Apply a `set(partial)` call by fanning out to setScalar() per field.
 * Returns a combined Disposable that reverts every field this call wrote.
 * Fields are stored independently in their own LIFO stacks, so different
 * fields from different plugins coexist without overwriting each other.
 */
function applyPartial<T extends object>(
  pluginId: string,
  partial: T,
  fieldMap: Record<keyof T, ChatScalarField>,
): Disposable {
  const disposables: Disposable[] = [];
  for (const k of Object.keys(partial) as Array<keyof T>) {
    const value = (partial as Record<keyof T, unknown>)[k];
    if (value === undefined) continue;
    const field = fieldMap[k];
    // The runtime carries the typed value through to setScalar — but TS
    // can't see the structural mapping, so we cast at the boundary.
    disposables.push(
      chatExtensions.setScalar(
        pluginId,
        field,
        value as unknown as ChatScalarValues[typeof field],
      ),
    );
  }
  return combineDisposables(...disposables);
}

/** Normalize a plugin-supplied welcome.render value into the SDK's fn shape. */
function normalizeWelcomeRender(value: WelcomeRenderValue): WelcomeRenderFn {
  if (typeof value === "function") {
    return value as WelcomeRenderFn;
  }
  // Plain ReactNode → wrap into a fn that ignores SDK props and renders the node verbatim.
  const node = value;
  return (() => node as unknown as React.ReactElement) as WelcomeRenderFn;
}

// ─────────────────────────────────────────────────────────────────────────────
// Build the namespace
// ─────────────────────────────────────────────────────────────────────────────

function makeChatNamespace(): QwenPawChatNamespace {
  let anonSeq = 0;
  const anonId = (kind: string) => {
    anonSeq += 1;
    return `${kind}.anon.${anonSeq}`;
  };

  const welcomeFieldMap: Record<keyof WelcomePartial, ChatScalarField> = {
    greeting: ChatScalar.welcomeGreeting,
    description: ChatScalar.welcomeDescription,
    avatar: ChatScalar.welcomeAvatar,
    nick: ChatScalar.welcomeNick,
    prompts: ChatScalar.welcomePrompts,
  };

  const leftHeaderFieldMap: Record<keyof LeftHeaderPartial, ChatScalarField> = {
    logo: ChatScalar.headerLeftLogo,
    title: ChatScalar.headerLeftTitle,
  };

  const themeFieldMap: Record<keyof ThemePartial, ChatScalarField> = {
    colorPrimary: ChatScalar.themeColorPrimary,
  };

  const senderFieldMap: Record<keyof SenderPartial, ChatScalarField> = {
    placeholder: ChatScalar.senderPlaceholder,
    disclaimer: ChatScalar.senderDisclaimer,
  };

  const responseFieldMap: Record<keyof ResponsePartial, ChatScalarField> = {
    avatar: ChatScalar.welcomeAvatar,
    nick: ChatScalar.welcomeNick,
  };

  return {
    welcome: {
      set: (pid, partial) => applyPartial(pid, partial, welcomeFieldMap),
      render: (pid, value) =>
        chatExtensions.setScalar(
          pid,
          ChatScalar.welcomeRender,
          normalizeWelcomeRender(value),
        ),
    },
    theme: {
      set: (pid, partial) => applyPartial(pid, partial, themeFieldMap),
      overrideTokens: (pid, tokens) =>
        chatExtensions.setThemeTokens(pid, validateThemeTokens(pid, tokens)),
    },
    leftHeader: {
      set: (pid, partial) => applyPartial(pid, partial, leftHeaderFieldMap),
      render: (pid, node) =>
        chatExtensions.setScalar(pid, ChatScalar.headerLeftHeaderRender, node),
    },
    rightHeader: {
      add: (pid, node, opts) => {
        const item: ChatNodeItem = {
          id: opts?.id ?? anonId(`${pid}.rightHeader`),
          node,
          order: opts?.order,
        };
        return chatExtensions.addRightHeader(pid, item);
      },
    },
    sender: {
      renderControl: (pid, target, renderer) =>
        chatExtensions.renderComposerControl(pid, target, renderer),
      addTrigger: (pid, trigger) =>
        chatExtensions.addSenderTrigger(pid, trigger),
      set: (pid, partial) => applyPartial(pid, partial, senderFieldMap),
      addPrefix: (pid, node, opts) => {
        const item: ChatNodeItem = {
          id: opts?.id ?? anonId(`${pid}.senderPrefix`),
          node,
          order: opts?.order,
        };
        return chatExtensions.addSenderPrefix(pid, item);
      },
      addSuggestion: (pid, { id, items }) => {
        const sug: ChatSuggestionsItem = {
          id: id ?? anonId(`${pid}.suggestion`),
          items,
        };
        return chatExtensions.addSenderSuggestions(pid, sug);
      },
    },
    actions: {
      add: (pid, action) => chatExtensions.addAction(pid, action),
      override: (pid, target, replacement) =>
        chatExtensions.overrideAction(pid, "response", target, replacement),
    },
    requestActions: {
      add: (pid, action) => chatExtensions.addRequestAction(pid, action),
      override: (pid, target, replacement) =>
        chatExtensions.overrideAction(pid, "request", target, replacement),
    },
    requestPayload: {
      add: (pid, fn, opts) => {
        const item: ChatRequestPayloadTransformItem = {
          id: opts?.id ?? anonId(`${pid}.request.payloadTransform`),
          transform: fn,
          order: opts?.order,
        };
        return chatExtensions.addRequestPayloadTransform(pid, item);
      },
    },
    request: {
      render: (pid, fn) =>
        chatExtensions.setScalar(pid, ChatScalar.requestRender, fn),
      prepend: (pid, fn, opts) => {
        const item: ChatSlotItem<ChatRequestSlotFn> = {
          id: opts?.id ?? anonId(`${pid}.request.prepend`),
          render: fn,
          order: opts?.order,
        };
        return chatExtensions.addRequestPrepend(pid, item);
      },
      append: (pid, fn, opts) => {
        const item: ChatSlotItem<ChatRequestSlotFn> = {
          id: opts?.id ?? anonId(`${pid}.request.append`),
          render: fn,
          order: opts?.order,
        };
        return chatExtensions.addRequestAppend(pid, item);
      },
    },
    response: {
      set: (pid, partial) => applyPartial(pid, partial, responseFieldMap),
      render: (pid, fn) =>
        chatExtensions.setScalar(pid, ChatScalar.responseRender, fn),
      prepend: (pid, fn, opts) => {
        const item: ChatSlotItem<ChatResponseSlotFn> = {
          id: opts?.id ?? anonId(`${pid}.response.prepend`),
          render: fn,
          order: opts?.order,
        };
        return chatExtensions.addResponsePrepend(pid, item);
      },
      append: (pid, fn, opts) => {
        const item: ChatSlotItem<ChatResponseSlotFn> = {
          id: opts?.id ?? anonId(`${pid}.response.append`),
          render: fn,
          order: opts?.order,
        };
        return chatExtensions.addResponseAppend(pid, item);
      },
    },
    codeBlock: (pid, language, component) =>
      chatExtensions.addCodeBlock(pid, language, component),
    submit: submitChat,
    composer,
    toolRender: (pid, toolName, render, options) =>
      chatExtensions.addToolRender(pid, toolName, render, options),
    approval: {
      render: (pid, sourceType, render) =>
        chatExtensions.addApprovalRenderer(pid, sourceType, render),
    },
    card: (pid, cardName, render) =>
      chatExtensions.addCard(pid, cardName, render),
    disposeAll: (pid) => chatExtensions.disposeAll(pid),
  };
}

// ─────────────────────────────────────────────────────────────────────────────
// Install
// ─────────────────────────────────────────────────────────────────────────────

export function installHostSdk(): void {
  if (typeof window === "undefined") return;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const ns = (window.QwenPaw as any) ?? ((window as any).QwenPaw = {});
  ns.harnesses = harnessNamespace;

  if (!ns.chat) {
    ns.chat = makeChatNamespace();
  }

  if (!ns.audit) {
    const auditNamespace: QwenPawAuditNamespace = {
      overrides: () => auditStore.overrides(),
    };
    ns.audit = auditNamespace;
  }

  // Extend window.QwenPaw.host with hooks + fetch.
  // hostExternals.ts attaches host first; we add new fields without
  // overwriting React / antd / antdIcons / getApiUrl / getApiToken.
  const host = ns.host ?? (ns.host = {});
  if (!host.useTheme) host.useTheme = useHostTheme;
  if (!host.useLocale) host.useLocale = useHostLocale;
  if (!host.useSelectedAgent) host.useSelectedAgent = useHostSelectedAgent;
  if (!host.useCurrentSession) host.useCurrentSession = useHostCurrentSession;
  if (!host.getSelectedAgentId) host.getSelectedAgentId = getSelectedAgentId;
  if (!host.selectAgent) host.selectAgent = selectAgent;
  if (!host.getCurrentSessionId) host.getCurrentSessionId = getCurrentSessionId;
  if (!host.fetch) host.fetch = hostFetch;
  if (!host.openExternalLink) host.openExternalLink = openExternalLink;
}
