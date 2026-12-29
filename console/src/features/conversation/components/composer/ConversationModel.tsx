import { requestErrorMessage } from "../../transport/requestError";
import { useModelLauncherFocus } from "./useModelLauncherFocus";
import { SettingsFeedback } from "./SettingsFeedback";
import { Button, Popover } from "antd";
import {
  ArrowLeft,
  ChevronDown,
  Cpu,
  RotateCcw,
  Repeat2,
  X,
} from "lucide-react";
import { OsDrawer } from "../../../../os/OsOverlay";
import { useOverlayContainer } from "../../../../os/osWindowContainer";
import pickerStyles from "../../../../pages/Chat/ModelSelector/index.module.less";
import styles from "./ConversationModel.module.less";
import { ConversationComposerControl } from "../plugins/ConversationComposerControl";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useTranslation } from "react-i18next";
import {
  createModelSettings,
  InvalidModelSettings,
  type ModelSettingsScope,
} from "../../runtime/modelSettings";
import ModelSelector from "../../../../pages/Chat/ModelSelector";
import { useConversationCatalog } from "./useConversationCatalog";
import { OAuthConfirmModal } from "../../../../pages/Chat/ModelSelector/OAuthConfirmModal";
import { confirmFreeModelSwitch } from "../../../../utils/freeModelSwitchWarning";
import { ThinkingControl } from "../../../thinking/ThinkingControl";
import type { ThinkingView } from "../../../thinking/types";

type Controller = ReturnType<typeof createModelSettings>;
interface Props extends ModelSettingsScope {
  disabled: boolean;
  onBusy(busy: boolean): void;
  onView(view: ThinkingView): void;
}
function ModelControl({
  controller,
  disabled,
  onBusy,
  onView,
}: { controller: Controller } & Pick<Props, "disabled" | "onBusy" | "onView">) {
  const { t } = useTranslation();
  const state = useSyncExternalStore(
    controller.subscribe,
    controller.getSnapshot,
  );
  const catalog = useConversationCatalog();
  const [open, setOpen] = useState(false);
  const { bindLauncher, restoreFocus } = useModelLauncherFocus();
  const [choosing, setChoosing] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [oauth, setOAuth] = useState<{
    providerId: string;
    providerName: string;
    modelId: string;
  }>();
  const view = state.view;
  const picker = choosing || (!view?.model && !state.loading);
  const picking = open && picker;
  const selecting = useRef(false);
  const confirming = useRef(false);
  const pickerVisit = useRef<symbol>();
  useLayoutEffect(() => {
    if (!picking) return;
    pickerVisit.current = Symbol();
    return () => {
      pickerVisit.current = undefined;
    };
  }, [picking]);
  const live = useRef(true);
  const disabledRef = useRef(disabled);
  disabledRef.current = disabled;
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  useEffect(() => {
    onBusy(pending || state.saving || Boolean(oauth));
    return () => onBusy(false);
  }, [pending, state.saving, oauth, onBusy]);
  useEffect(() => {
    if (state.view) onView(state.view);
  }, [state.view, onView]);
  // The embedded selector reloads its catalog when onPick changes. Catalog
  // publications must not trigger another request.
  const { load } = catalog;
  const choose = useCallback(
    async (providerId: string, modelId: string, authorized = false) => {
      const visit = pickerVisit.current;
      if (
        !visit ||
        !live.current ||
        disabledRef.current ||
        selecting.current ||
        controller.getSnapshot().saving
      )
        return;
      selecting.current = true;
      setPending(true);
      setError("");
      try {
        const providers = await load(authorized);
        if (pickerVisit.current !== visit || disabledRef.current) return;
        const provider = providers.find((row) => row.id === providerId);
        const model = [
          ...(provider?.models ?? []),
          ...(provider?.extra_models ?? []),
          ...(provider?.discovered_models ?? []),
        ].find((row) => row.id === modelId);
        if (
          !provider ||
          provider.enabled === false ||
          !model ||
          (model.model_type ?? "chat") !== "chat"
        )
          throw new Error(
            t("modelSelector.loadFailed", "模型目录已变更，请刷新后重新选择。"),
          );
        if (
          !authorized &&
          provider.supports_oauth &&
          !provider.api_key &&
          !provider.oauth_connected
        ) {
          setOAuth({ providerId, providerName: provider.name, modelId });
          return;
        }
        confirming.current = true;
        const confirmed = await confirmFreeModelSwitch({ provider, model, t });
        confirming.current = false;
        if (!confirmed || pickerVisit.current !== visit || disabledRef.current)
          return;
        if (
          await controller.selectModel({
            provider_id: providerId,
            model: modelId,
          })
        ) {
          if (live.current) {
            setChoosing(false);
            setOpen(false);
          }
        }
      } catch (cause) {
        if (pickerVisit.current === visit) setError(requestErrorMessage(cause));
      } finally {
        confirming.current = false;
        selecting.current = false;
        if (live.current) setPending(false);
      }
    },
    [controller, load, t],
  );
  const busy = disabled || state.saving || pending || Boolean(oauth);
  const label =
    view?.model_name ||
    view?.model ||
    t("modelSelector.selectModel", "选择模型");
  const title = t("chat.modelSettings", "模型与思考设置");
  const hasThinkingOptions =
    view?.control.kind !== "unsupported" && view?.control.kind !== "unknown";
  const change = t("chat.chooseModel", "更换模型");
  const chooseButton = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement | null>(null);
  const anchor = useRef<HTMLSpanElement>(null);
  const overlay = useOverlayContainer();
  const [layout, setLayout] = useState({ sheet: false, height: 480 });
  useLayoutEffect(() => {
    const trigger = anchor.current;
    if (!open || !trigger) return;
    const controls = trigger.closest("[data-conversation-controls]");
    const measure = () => {
      const viewport = window.visualViewport;
      const windowRect = overlay?.getBoundingClientRect();
      const rect = trigger.getBoundingClientRect();
      const width = Math.min(
        viewport?.width ?? window.innerWidth,
        controls?.getBoundingClientRect().width || Infinity,
        windowRect?.width || Infinity,
      );
      const top = Math.max(viewport?.offsetTop ?? 0, windowRect?.top ?? 0);
      const available = rect.height ? rect.top - top - 16 : window.innerHeight;
      const height = Math.max(0, Math.floor(available));
      setLayout({
        sheet: width < 560 || height < 220,
        height: Math.min(height, 480),
      });
    };
    measure();
    window.addEventListener("resize", measure);
    window.visualViewport?.addEventListener("resize", measure);
    const observer = new ResizeObserver(measure);
    if (controls) observer.observe(controls);
    if (overlay) observer.observe(overlay);
    return () => {
      window.removeEventListener("resize", measure);
      window.visualViewport?.removeEventListener("resize", measure);
      observer.disconnect();
    };
  }, [open, overlay]);
  const bindPanel = useCallback((body: HTMLDivElement | null) => {
    panel.current = body;
    body?.focus({ preventScroll: true });
  }, []);
  useLayoutEffect(() => {
    const body = panel.current;
    if (
      !open ||
      !body ||
      busy ||
      state.loading ||
      body.ownerDocument.activeElement !== body
    )
      return;
    const target =
      error || state.error
        ? body.querySelector<HTMLElement>('[role="alert"] button:enabled')
        : chooseButton.current ??
          body.querySelector<HTMLElement>("input:enabled, button:enabled");
    target?.focus();
  }, [open, busy, state.loading, state.error, error]);
  const close = () => {
    setOpen(false);
    setChoosing(false);
    setError("");
    setOAuth(undefined);
  };
  const reload = async () => {
    if (!error) return controller.refresh();
    // Picker failures precede the write. Refresh its shared catalog only,
    // without replaying an authorization or a model selection.
    const visit = pickerVisit.current;
    if (!visit || busy || selecting.current) return;
    selecting.current = true;
    setPending(true);
    try {
      await load(true);
      if (pickerVisit.current === visit) setError("");
    } catch (cause) {
      if (pickerVisit.current === visit) setError(requestErrorMessage(cause));
    } finally {
      selecting.current = false;
      if (live.current) setPending(false);
    }
  };
  const detail =
    error ||
    (state.error instanceof InvalidModelSettings
      ? undefined
      : state.error
      ? requestErrorMessage(state.error)
      : undefined);
  const retry =
    error || state.error ? (
      <div role="alert" className={styles.error}>
        {detail || t("chat.modelUnconfirmed")}
        <Button
          size="small"
          autoInsertSpace={false}
          disabled={busy || state.loading}
          onClick={(event) => {
            if (event.currentTarget === document.activeElement)
              panel.current?.focus({ preventScroll: true });
            void reload();
          }}
        >
          {t("common.retry", "重试")}
        </Button>
      </div>
    ) : null;
  const toggle = () => {
    if (busy || !live.current) return;
    if (open) return close();
    setOpen(true);
    void controller.refresh();
  };
  const launcher = (
    <ConversationComposerControl
      target="model"
      bindLauncher={bindLauncher}
      label={label}
      disabled={busy}
      pending={state.saving || pending || Boolean(oauth)}
      onActivate={toggle}
    >
      <button
        type="button"
        disabled={busy}
        onClick={toggle}
        className={styles.launcher}
        data-composer-control="model"
        aria-label={label}
        aria-haspopup="dialog"
        aria-expanded={open}
        title={[title, label].filter(Boolean).join("\n")}
      >
        <Cpu size={16} aria-hidden="true" className={styles.modelIcon} />
        <span>{label}</span>
        <ChevronDown aria-hidden="true" size={14} />
      </button>
    </ConversationComposerControl>
  );
  const afterOpenChange = (visible: boolean) => {
    if (!visible && !open) restoreFocus();
  };
  const panelTitle =
    picker && view?.model ? (
      <div className={styles.title}>
        <Button
          type="text"
          aria-label={t("common.back")}
          icon={<ArrowLeft size={17} />}
          onClick={() => {
            setError("");
            setChoosing(false);
            requestAnimationFrame(() => chooseButton.current?.focus());
          }}
        />
        {change}
      </div>
    ) : (
      title
    );
  const body = (
    <div
      ref={bindPanel}
      tabIndex={-1}
      className={styles.body}
      onPasteCapture={(event) => event.stopPropagation()}
    >
      {retry}
      {state.loading && !view && (
        <span role="status">{t("common.loading", "加载中")}</span>
      )}
      {view && !picker && (
        <ThinkingControl
          control={view.control}
          value={view.value}
          effective={view.effective}
          disabled={busy || state.loading || Boolean(state.error)}
          onChange={(value) => {
            void controller.saveThinking(value);
          }}
          onChooseModel={() => setChoosing(true)}
          modelLabel={
            <bdi
              className={styles.currentModel}
              data-standalone={!hasThinkingOptions}
              title={label}
            >
              {label}
            </bdi>
          }
        />
      )}
      {picker ? (
        <div className={`${pickerStyles.pickerViewport} ${styles.picker}`}>
          <ModelSelector
            embedded
            providerCatalog={catalog}
            onPick={choose}
            selectedSlot={{
              provider_id: view?.provider_id ?? "",
              model: view?.model ?? "",
            }}
          />
        </div>
      ) : (
        view && (
          <div className={styles.actions}>
            <Button
              ref={chooseButton}
              disabled={busy}
              icon={<Repeat2 size={15} />}
              onClick={() => setChoosing(true)}
            >
              {change}
            </Button>
            {(view.model_source === "session" ||
              view.value.level !== "inherit") && (
              <Button
                type="text"
                disabled={busy || state.loading || Boolean(state.error)}
                icon={<RotateCcw size={15} />}
                onClick={() => void controller.reset()}
              >
                {t("chat.resetModel", "恢复默认模型与思考设置")}
              </Button>
            )}
          </div>
        )
      )}
    </div>
  );
  return (
    <>
      <Popover
        open={open && !layout.sheet}
        onOpenChange={(visible) => {
          // The confirmation portal is outside the desktop Popover.
          if (!visible && !layout.sheet && !confirming.current) close();
        }}
        afterOpenChange={afterOpenChange}
        trigger="click"
        placement="topRight"
        arrow={false}
        destroyOnHidden
        fresh
        getPopupContainer={overlay ? () => overlay : undefined}
        classNames={{ root: styles.popover }}
        content={
          layout.sheet ? null : (
            <section
              className={styles.panel}
              style={{ maxHeight: layout.height }}
              role="dialog"
              aria-label={title}
              onKeyDown={(event) => {
                if (event.key !== "Escape" || event.defaultPrevented) return;
                event.stopPropagation();
                close();
              }}
            >
              <header className={styles.panelHeader}>
                {panelTitle}
                <Button
                  type="text"
                  aria-label={t("common.close", "Close")}
                  icon={<X size={16} />}
                  onClick={close}
                />
              </header>
              {body}
            </section>
          )
        }
      >
        <span className={styles.anchor} ref={anchor} data-model-anchor>
          {launcher}
        </span>
      </Popover>
      {!open && retry && (
        <SettingsFeedback
          label={t("chat.modelUnconfirmed")}
          detail={detail}
          retryLabel={t("chat.reloadSettings")}
          disabled={busy || state.loading}
          onRetry={reload}
        />
      )}
      {layout.sheet && (
        <OsDrawer
          placement="bottom"
          open={open}
          title={panelTitle}
          height="min(540px, 85%)"
          destroyOnHidden
          onClose={close}
          afterOpenChange={afterOpenChange}
        >
          {body}
        </OsDrawer>
      )}
      {oauth && (
        <OAuthConfirmModal
          open
          providerId={oauth.providerId}
          providerName={oauth.providerName}
          onCancel={() => setOAuth(undefined)}
          onSuccess={() => {
            const selected = oauth;
            setOAuth(undefined);
            void choose(selected.providerId, selected.modelId, true);
          }}
        />
      )}
    </>
  );
}

export function ConversationModel({
  agentId,
  settingsId,
  chatId,
  ...props
}: Props) {
  const key = JSON.stringify([agentId, settingsId, chatId ?? null]);
  const [owner, setOwner] = useState<{ key: string; controller: Controller }>();
  useLayoutEffect(() => {
    const controller = createModelSettings({ agentId, settingsId, chatId });
    setOwner({ key, controller });
    void controller.refresh();
    return () => controller.dispose();
  }, [agentId, settingsId, chatId, key]);
  return owner?.key === key ? (
    <ModelControl key={key} {...props} controller={owner.controller} />
  ) : null;
}
