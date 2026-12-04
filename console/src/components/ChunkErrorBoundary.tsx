import { Component } from "react";
import type { ReactNode, ErrorInfo } from "react";
import { Button, Result, Space, Spin } from "antd";
import { Check, Copy, RotateCw } from "lucide-react";
import i18n from "../i18n";
import { hubApi } from "../api/modules/hub";
import {
  blockChunkRecoveryHealth,
  isChunkLoadError,
  isErrorLike,
  reloadAfterChunkError,
} from "../utils/chunkRecovery";
import type { ErrorLike } from "../utils/chunkRecovery";
import { resetFailedLazyImports } from "../utils/lazyWithRetry";
import {
  captureChunkDiagnostic,
  failedResourceUrl,
  formatChunkDiagnostic,
  readBeforeAutomaticReloadDiagnostic,
  recheckChunkResource,
  saveChunkDiagnostic,
} from "../utils/chunkDiagnostics";
import type { ChunkDiagnostic } from "../utils/chunkDiagnostics";
import { waitForChunkServerReady } from "../utils/chunkServerReadiness";
import { copyText } from "../utils/clipboard";
import {
  redactConsoleGrant,
  reloadConsole,
} from "../features/platform-web/hostBridge";
import styles from "./ChunkErrorBoundary.module.less";

/** Give up retrying after this many attempts and fall back to a reload. */
export const MAX_RENDER_ERROR_RETRIES = 2;

interface Props {
  children: ReactNode;
  /** When this key changes the error state is automatically cleared. */
  resetKey?: string;
  canRestartRuntime?: boolean;
}

interface State {
  hasError: boolean;
  isChunkError: boolean;
  restarting: boolean;
  restartError: string;
  diagnostic: ChunkDiagnostic | null;
  previousDiagnostic: ChunkDiagnostic | null;
  copied: boolean;
  copyFailed: boolean;
  waitingForServer: boolean;
  recovering: boolean;
  /**
   * Whether the error is eligible for an in-place retry.
   *
   * The original PR #7889 gated this on a `NotFoundError` /
   * `HierarchyRequestError` heuristic. Per the rebase review we now rely on
   * `isErrorLike` (cross-realm-safe) so that any Error-like render error is
   * considered for in-place retry; the retry budget
   * (`MAX_RENDER_ERROR_RETRIES`) prevents a permanently broken page from
   * looping forever.
   */
  isRetryableError: boolean;
}

/**
 * Error boundary that wraps lazily-loaded route chunks.
 *
 * - **Chunk-load errors** reset rejected imports and refresh twice per recovery cycle.
 *   Persistent failures retain a targeted fallback and manual refresh.
 * - **Other render errors** (runtime bugs) get a generic fallback so the
 *   rest of the app remains functional. Transient races additionally offer an
 *   in-place retry, since a full page reload is unnecessary for them.
 *
 * Pass a `resetKey` derived from the current route so the boundary
 * automatically recovers when the user navigates to a different page.
 */
export class ChunkErrorBoundary extends Component<Props, State> {
  state: State = {
    hasError: false,
    isChunkError: false,
    restarting: false,
    restartError: "",
    diagnostic: null,
    previousDiagnostic: null,
    copied: false,
    copyFailed: false,
    waitingForServer: false,
    recovering: false,
    isRetryableError: false,
  };

  private diagnosticGeneration = 0;
  private releaseHealthBlock: (() => void) | null = null;
  private readinessController: AbortController | null = null;
  /** How many times the user asked to re-render after a render error. */
  private retryCount = 0;

  static getDerivedStateFromError(error: unknown): State {
    return {
      hasError: true,
      isChunkError: isChunkLoadError(error),
      restarting: false,
      restartError: "",
      diagnostic: null,
      previousDiagnostic: null,
      copied: false,
      copyFailed: false,
      waitingForServer: false,
      recovering: isChunkLoadError(error),
      isRetryableError: isErrorLike(error),
    };
  }

  componentDidUpdate(prevProps: Readonly<Props>) {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.diagnosticGeneration += 1;
      this.readinessController?.abort();
      this.releaseHealthBlock?.();
      this.releaseHealthBlock = null;
      this.retryCount = 0;
      this.setState({
        hasError: false,
        isChunkError: false,
        restarting: false,
        restartError: "",
        diagnostic: null,
        previousDiagnostic: null,
        copied: false,
        copyFailed: false,
        waitingForServer: false,
        recovering: false,
        isRetryableError: false,
      });
    }
  }

  componentWillUnmount() {
    this.diagnosticGeneration += 1;
    this.readinessController?.abort();
    this.releaseHealthBlock?.();
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    this.releaseHealthBlock ??= blockChunkRecoveryHealth();
    const label = isChunkLoadError(error) ? "Chunk load error" : "Render error";
    console.error(`${label}:`, error, info);
    if (isChunkLoadError(error)) {
      resetFailedLazyImports(error);
      const diagnosis = this.diagnoseChunkError(error);
      const generation = this.diagnosticGeneration;
      void diagnosis.catch(() => {
        if (generation === this.diagnosticGeneration && this.state.hasError) {
          this.setState({ recovering: false, waitingForServer: false });
        }
      });
    }
  }

  diagnoseChunkError = async (error: ErrorLike) => {
    const generation = ++this.diagnosticGeneration;
    this.readinessController?.abort();
    const controller = new AbortController();
    this.readinessController = controller;
    const diagnostic = captureChunkDiagnostic(error);
    const previous = readBeforeAutomaticReloadDiagnostic(diagnostic.page);
    saveChunkDiagnostic(diagnostic);
    this.setState({
      diagnostic,
      previousDiagnostic: previous,
    });
    const recheck = await recheckChunkResource(failedResourceUrl(error));
    if (generation !== this.diagnosticGeneration || !this.state.hasError)
      return;
    const completed = { ...diagnostic, recheck };
    saveChunkDiagnostic(completed);
    this.setState({
      diagnostic: completed,
      copied: false,
      waitingForServer: true,
    });
    const serverReadiness = await waitForChunkServerReady(
      failedResourceUrl(error),
      controller.signal,
    );
    if (
      controller.signal.aborted ||
      generation !== this.diagnosticGeneration ||
      !this.state.hasError
    )
      return;
    completed.serverReadiness = serverReadiness;
    this.readinessController = null;
    saveChunkDiagnostic(completed);
    this.setState({ diagnostic: completed, waitingForServer: false });
    if (
      serverReadiness.outcome !== "ready" &&
      serverReadiness.outcome !== "not-applicable"
    ) {
      this.setState({ recovering: false });
      return;
    }
    const reloading = reloadAfterChunkError((decision) => {
      if (generation !== this.diagnosticGeneration) return;
      completed.automaticReloadAttempted = decision.reason === "reload";
      completed.automaticReload = decision;
      saveChunkDiagnostic(completed);
      this.setState({
        diagnostic: { ...completed },
        recovering: decision.reason === "reload",
      });
    });
    if (!reloading) this.setState({ recovering: false });
  };

  /** Re-render the same subtree without reloading the page. */
  retryRender = () => {
    this.retryCount += 1;
    this.diagnosticGeneration += 1;
    this.readinessController?.abort();
    this.releaseHealthBlock?.();
    this.releaseHealthBlock = null;
    this.setState({
      hasError: false,
      isChunkError: false,
      restarting: false,
      restartError: "",
      diagnostic: null,
      previousDiagnostic: null,
      copied: false,
      copyFailed: false,
      waitingForServer: false,
      recovering: false,
      isRetryableError: false,
    });
  };

  copyDiagnostic = async () => {
    this.setState({ copied: false, copyFailed: false });
    try {
      await copyText(this.diagnosticText());
      this.setState({ copied: true });
    } catch {
      this.setState({ copyFailed: true });
    }
  };

  diagnosticText() {
    return formatChunkDiagnostic({
      current: this.state.diagnostic,
      beforeAutomaticReload: this.state.previousDiagnostic,
    });
  }

  restartRuntime = async () => {
    this.diagnosticGeneration += 1;
    this.readinessController?.abort();
    this.setState({
      restarting: true,
      restartError: "",
      waitingForServer: false,
      recovering: false,
    });
    try {
      await hubApi.restartOwnRuntime();
      window.location.reload();
    } catch (error: unknown) {
      this.setState({
        restarting: false,
        restartError:
          error instanceof Error
            ? error.message
            : i18n.t("account.runtimeRestartFailed"),
      });
    }
  };

  reloadPage = async () => {
    this.diagnosticGeneration += 1;
    this.readinessController?.abort();
    try {
      const pending = reloadConsole();
      if (pending) {
        this.setState({ recovering: true, restartError: "" });
        await pending;
      }
    } catch (error) {
      this.setState({
        recovering: false,
        restartError: redactConsoleGrant(String(error)),
      });
    }
  };

  render() {
    if (this.state.hasError) {
      const { recovering } = this.state;
      const titleKey = recovering
        ? "common.loading"
        : this.state.isChunkError
        ? "chunkError.title"
        : "chunkError.genericTitle";
      const subTitleKey = this.state.isChunkError
        ? "chunkError.subTitle"
        : "chunkError.genericSubTitle";

      const canRetry =
        this.state.isRetryableError &&
        !this.state.isChunkError &&
        !recovering &&
        this.retryCount < MAX_RENDER_ERROR_RETRIES;

      return (
        <Result
          status={recovering ? "info" : "error"}
          icon={recovering ? <Spin size="large" /> : undefined}
          title={
            recovering ? (
              <span role="status">{i18n.t(titleKey)}</span>
            ) : (
              i18n.t(titleKey)
            )
          }
          subTitle={
            recovering
              ? undefined
              : this.state.restartError || i18n.t(subTitleKey)
          }
          extra={
            <div className={styles.recovery} style={{ margin: 0 }}>
              {this.state.diagnostic && (
                <div className={styles.diagnostics}>
                  <details>
                    <summary>{i18n.t("chunkError.details")}</summary>
                    <p role="status" className={styles.observation}>
                      {i18n.t(
                        this.state.waitingForServer
                          ? "chunkError.serverReadiness.checking"
                          : this.state.diagnostic.serverReadiness?.outcome ===
                            "timeout"
                          ? "chunkError.serverReadiness.timeout"
                          : this.state.diagnostic.recheck
                          ? `chunkError.observations.${this.state.diagnostic.recheck.outcome}`
                          : "chunkError.checking",
                      )}
                    </p>
                    <p className={styles.note}>
                      {i18n.t("chunkError.recheckNote")}
                    </p>
                    <pre>{this.diagnosticText()}</pre>
                  </details>
                </div>
              )}
              <Space wrap className={styles.actions}>
                {canRetry && (
                  <Button type="primary" onClick={this.retryRender}>
                    {i18n.t("chunkError.retry")}
                  </Button>
                )}
                {this.state.diagnostic && (
                  <Button
                    icon={
                      this.state.copied ? (
                        <Check size={16} />
                      ) : (
                        <Copy size={16} />
                      )
                    }
                    onClick={this.copyDiagnostic}
                  >
                    {i18n.t(
                      this.state.copied
                        ? "chunkError.copied"
                        : "chunkError.copy",
                    )}
                  </Button>
                )}
                <Button
                  type={recovering || canRetry ? "default" : "primary"}
                  onClick={this.reloadPage}
                >
                  {i18n.t("chunkError.reload")}
                </Button>
                {this.props.canRestartRuntime && (
                  <Button
                    icon={<RotateCw size={16} />}
                    loading={this.state.restarting}
                    onClick={this.restartRuntime}
                  >
                    {i18n.t("account.runtimeRestart")}
                  </Button>
                )}
              </Space>
              {this.state.copyFailed && (
                <p role="alert" className={styles.note}>
                  {i18n.t("chunkError.copyFailed")}
                </p>
              )}
            </div>
          }
          style={{ marginTop: "10vh" }}
        />
      );
    }
    return this.props.children;
  }
}
