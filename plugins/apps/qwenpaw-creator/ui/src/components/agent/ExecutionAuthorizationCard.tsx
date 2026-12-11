import { useEffect, useState } from "react";
import { message } from "antd";
import {
  ClipboardCheck,
  Eye,
  ListChecks,
  Pencil,
  PlayCircle,
  X,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import type {
  ExecutionAuthorizationApproval,
  ExecutionAuthorizationView,
  ProjectDocument,
} from "@/contracts/creator";
import { useExecutionAuthorizationStore } from "@/store/executionAuthorizationStore";
import {
  creatorReferenceLabel,
  creatorToolLabel,
} from "@/lib/creatorPresentation";
import OnboardingHint from "@/components/onboarding/OnboardingHint";
import { navigateToLocator } from "@/routing/locators";
import { resolveCreatorLocator } from "@/routing/locatorTargets";
import {
  projectJsonPointer,
  readProjectPointer,
  type ProjectPointerRead,
} from "@/lib/projectJsonPointer";
import { useProjectSnapshotStore } from "@/store/projectSnapshotStore";
import { useFileProjectReviewStore } from "@/store/fileProjectReviewStore";
import { useDecisionFocusStore } from "@/store/decisionFocusStore";
import { CreatorHttpError } from "@/api/creator/client";
import i18n from "@/i18n";

const BUTTON_BASE =
  "rounded-md px-2 py-1 text-[11px] font-medium transition-colors disabled:opacity-50";
const BUTTON_PRIMARY = `${BUTTON_BASE} bg-[var(--color-text-primary)] text-[var(--color-bg-primary)] hover:opacity-90`;
const BUTTON_GHOST = `${BUTTON_BASE} border border-[var(--color-border)] bg-[var(--color-bg-primary)] text-[var(--color-text-secondary)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)]`;

/** Structured 409 feedback rendered inline instead of a truncated toast. */
interface ExecutionInlineError {
  message: string;
  blocker: string;
  reviewIds: string[];
  reviewBlocked: boolean;
  promptSyncRequired: boolean;
  targetRef: string;
}

export function authorizationApprovalPayload(
  authorization: ExecutionAuthorizationView,
): ExecutionAuthorizationApproval {
  return {
    authorizationToken: authorization.authorizationToken,
    provider: authorization.provider,
    model: authorization.model,
    // Local price estimation was removed (stale price tables mislead);
    // the backend treats 0 as "no client-side cost bound".
    maxCost: 0,
    maxCandidates: authorization.maxCandidates,
  };
}

/**
 * Prompt fields the backend re-reads when an approval carries a project ETag
 * (`saved_authorization_prompt`). Operations outside this map have no stored
 * prompt to bind, so their approvals stay on the legacy transport.
 */
const SAVED_PROMPT_FIELDS: Record<
  string,
  "storyboard_prompt" | "video_prompt"
> = {
  image_generation: "storyboard_prompt",
  r2v_generation: "video_prompt",
};

/**
 * The stored prompt pointer the backend will resolve for this approval.
 * `undefined` means the operation is not prompt-bound; `null` means it is
 * prompt-bound but the card cannot name the exact field (must fail closed).
 */
export function authorizationSavedPromptPointer(
  authorization: ExecutionAuthorizationView,
  project: ProjectDocument | null | undefined,
): string | null | undefined {
  if (authorizationCheckpointPhase(authorization)) return undefined;
  const operation =
    typeof authorization.scope.operation === "string"
      ? authorization.scope.operation.toLowerCase()
      : "";
  const field = SAVED_PROMPT_FIELDS[operation];
  if (!field) return undefined;
  const targetRef = authorization.targetRef ?? "";
  if (targetRef.startsWith("element:")) {
    const elementId = targetRef.slice("element:".length);
    // Mirror the backend: the first timeline owning the element wins. A
    // snapshot-only owner has no prompt the card could display.
    const owner = Object.entries(project?.timelines?.items ?? {}).find(
      ([, timeline]) => timeline?.elements_by_id?.[elementId] !== undefined,
    )?.[0];
    return owner && !owner.startsWith("snapshot:")
      ? projectJsonPointer(
          "timelines",
          "items",
          owner,
          "elements_by_id",
          elementId,
          "creation",
          field,
        )
      : null;
  }
  if (targetRef.startsWith("asset:") && operation === "image_generation") {
    const entityId = targetRef.slice("asset:".length);
    const entity = project?.visual?.entities?.items?.[entityId];
    if (!entity) return null;
    if (entity.variants.order.length === 0) {
      // No persisted variants is a supported target, not a stale one: the
      // backend _variant_for() returns None before reading any selector and
      // generates from the request's explicit prompt, so the approval stays
      // token-bound instead of failing closed.
      return undefined;
    }
    const parameters = authorization.scope.parameters;
    const requested =
      parameters && typeof parameters === "object" && !Array.isArray(parameters)
        ? (parameters as Record<string, unknown>)
        : null;
    const requestedVariant = requested?.variantId ?? null;
    const requestedIndex = requested?.promptIndex ?? null;
    // Mirror the backend _variant_for(): variantId and promptIndex are
    // mutually exclusive, a valid index selects order[index] (ints and
    // digit strings only; bools are rejected), and a single stored variant
    // is picked only when the request names none. An explicit variantId
    // wins even when stale. Ambiguous or unparseable selectors fail closed.
    const parsedIndex =
      typeof requestedIndex === "number" && Number.isFinite(requestedIndex)
        ? Math.trunc(requestedIndex)
        : typeof requestedIndex === "string" &&
          /^[+-]?\d+$/.test(requestedIndex.trim())
        ? Number(requestedIndex.trim())
        : null;
    let variantId: string | null = null;
    if (typeof requestedVariant === "string" && requestedVariant) {
      variantId = requestedIndex === null ? requestedVariant : null;
    } else if (requestedIndex !== null) {
      variantId =
        parsedIndex !== null &&
        parsedIndex >= 0 &&
        parsedIndex < entity.variants.order.length
          ? entity.variants.order[parsedIndex]
          : null;
    } else if (entity.variants.order.length === 1) {
      variantId = entity.variants.order[0];
    }
    if (!variantId) return null;
    if (!entity.variants.items[variantId]) return null;
    return projectJsonPointer(
      "visual",
      "entities",
      "items",
      entityId,
      "variants",
      "items",
      variantId,
      "prompt",
    );
  }
  return undefined;
}

/**
 * Bind an approval to the snapshot the card is currently showing. Prompt-bound
 * and WorkGraph approvals must fail closed when that snapshot moved (or when a
 * prompt-bound target has no resolvable pointer); callers surface the warning
 * instead of approving stale generation input.
 */
export function authorizationApprovalForSnapshot(
  authorization: ExecutionAuthorizationView,
  project: ProjectDocument | null | undefined,
  projectId: string | null,
  snapshot: {
    projectId: string | null;
    project: ProjectDocument | null;
    etag: string | null;
  },
): ExecutionAuthorizationApproval | null {
  const payload = authorizationApprovalPayload(authorization);
  const promptPointer = authorizationSavedPromptPointer(authorization, project);
  if (promptPointer === null) return null;
  const workGraph = authorization.scope.workGraph;
  const graphBound =
    Boolean(workGraph) &&
    typeof workGraph === "object" &&
    !Array.isArray(workGraph);
  if (promptPointer !== undefined || graphBound) {
    if (
      !projectId ||
      snapshot.projectId !== projectId ||
      snapshot.project !== project ||
      !snapshot.etag
    ) {
      return null;
    }
    payload.projectEtag = snapshot.etag;
    // A WorkGraph approval rebinds the graph instead of the saved prompt; the
    // backend ignores promptPointer on that branch.
    if (promptPointer && !graphBound) payload.promptPointer = promptPointer;
  }
  return payload;
}

const AUTHORIZATION_OPERATIONS = new Set([
  "image_generation",
  "r2v_generation",
  "s2v_generation",
  "tts_generation",
  "create_character_voice",
]);

const CHECKPOINT_LABELS = {
  plan: "executionAuth.checkpointPlan",
  design: "executionAuth.checkpointDesign",
  structure: "executionAuth.checkpointStructure",
  script: "executionAuth.checkpointScript",
  direction: "executionAuth.checkpointDirection",
} as const;

/** Checkpoints share the approval transport, but do not consent to a model call. */
export function authorizationCheckpointPhase(
  authorization: ExecutionAuthorizationView,
): keyof typeof CHECKPOINT_LABELS | "unknown" | null {
  const operation = authorization.scope.operation;
  if (
    typeof operation !== "string" ||
    (operation !== "creation_checkpoint" &&
      !operation.startsWith("creation_checkpoint_"))
  )
    return null;
  const phase =
    operation === "creation_checkpoint"
      ? authorization.scope.checkpointPhase
      : operation.slice("creation_checkpoint_".length);
  return typeof phase === "string" &&
    Object.prototype.hasOwnProperty.call(CHECKPOINT_LABELS, phase)
    ? (phase as keyof typeof CHECKPOINT_LABELS)
    : "unknown";
}

export function authorizationOperation(
  authorization: ExecutionAuthorizationView,
): string {
  const checkpoint = authorizationCheckpointPhase(authorization);
  if (checkpoint)
    return i18n.t(
      checkpoint === "unknown"
        ? "executionAuth.checkpointConfirm"
        : CHECKPOINT_LABELS[checkpoint],
    );
  const operation = authorization.scope.operation;
  return typeof operation === "string" &&
    AUTHORIZATION_OPERATIONS.has(operation)
    ? creatorToolLabel(operation)
    : i18n.t("executionAuth.title");
}

function authorizationTarget(
  authorization: ExecutionAuthorizationView,
  project?: ProjectDocument | null,
): string {
  return creatorReferenceLabel(
    { ref: authorization.targetRef, name: "" },
    project,
  );
}

/** Model identity is meaningful for consent; free-form provider errors are not. */
export function authorizationModelLabel(
  authorization: ExecutionAuthorizationView,
): string {
  if (authorizationCheckpointPhase(authorization)) return "";
  const identifier =
    /^[A-Za-z0-9][A-Za-z0-9._-]*(?:\/[A-Za-z0-9][A-Za-z0-9._-]*){0,2}$/u;
  const identity = (value: unknown): string | null =>
    typeof value === "string" && identifier.test(value) && value.length <= 120
      ? value
      : null;
  return (
    [identity(authorization.provider), identity(authorization.model)]
      .filter(Boolean)
      .join(" / ") || i18n.t("presentation.dash")
  );
}

export function authorizationParameterSummary(
  authorization: ExecutionAuthorizationView,
): string {
  if (authorizationCheckpointPhase(authorization)) return "";
  const raw = authorization.scope.parameters;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return "";
  const parameters = raw as Record<string, unknown>;
  const parts: string[] = [];
  const duration = parameters.durationSeconds;
  const timelineDuration = parameters.timelineDurationSeconds;
  const positiveDuration = (value: unknown): value is number =>
    typeof value === "number" && Number.isFinite(value) && value > 0;
  const extending = parameters.mode === "video_extend";
  if (
    extending &&
    positiveDuration(duration) &&
    positiveDuration(timelineDuration)
  ) {
    parts.push(
      i18n.t("executionAuth.extensionDuration", {
        duration,
        timelineDuration,
      }),
    );
  } else if (positiveDuration(duration)) {
    parts.push(i18n.t("executionAuth.duration", { duration }));
  }
  if (
    typeof parameters.resolution === "string" &&
    /^(?:[1-9]\d{2,3}p|[1-9]k)$/iu.test(parameters.resolution)
  ) {
    parts.push(
      i18n.t("executionAuth.resolutionLabel", {
        resolution: parameters.resolution.toUpperCase(),
      }),
    );
  }
  const validRatio = (value: unknown): value is string =>
    typeof value === "string" && /^[1-9]\d{0,3}:[1-9]\d{0,3}$/u.test(value);
  if (extending && parameters.ratio === "adaptive") {
    parts.push(i18n.t("executionAuth.extensionAspectRatio"));
  } else {
    if (validRatio(parameters.ratio)) {
      parts.push(i18n.t("executionAuth.ratio", { ratio: parameters.ratio }));
    }
    if (validRatio(parameters.aspectRatio)) {
      parts.push(
        i18n.t("executionAuth.frameSize", { size: parameters.aspectRatio }),
      );
    }
  }
  if (typeof parameters.generateAudio === "boolean") {
    parts.push(
      parameters.generateAudio
        ? i18n.t("executionAuth.withAudio")
        : i18n.t("executionAuth.withoutAudio"),
    );
  }
  return parts.join(" · ");
}

export function authorizationDetail(
  authorization: ExecutionAuthorizationView,
  project?: ProjectDocument | null,
): string {
  // scope.message and summary can contain prompts, internal references and
  // provider diagnostics. Only compose copy from the supported public fields.
  return [
    authorizationOperation(authorization),
    authorizationTarget(authorization, project),
    authorizationModelLabel(authorization),
    authorizationParameterSummary(authorization),
  ]
    .filter(Boolean)
    .join(" · ");
}

/**
 * Jump target for a production confirmation's "查看" (view) button: locate the
 * prompt-editing spot that is about to feed generation, so users can actually
 * inspect the generation input before confirming the spend.
 */
export function authorizationJumpTarget(
  authorization: ExecutionAuthorizationView,
  project?: ProjectDocument | null,
): { locator: Record<string, string>; field?: string } | null {
  const checkpoint = authorizationCheckpointPhase(authorization);
  if (checkpoint) {
    if (checkpoint === "unknown" || checkpoint === "plan") return null;
    return {
      locator: {
        page: checkpoint === "design" ? "assets" : "blueprint",
      },
    };
  }
  const targetRef = authorization.targetRef ?? "";
  if (targetRef.startsWith("element:")) {
    const elementId = targetRef.slice("element:".length);
    const locator = resolveCreatorLocator(
      { page: "element", elementId },
      project,
    );
    const operation =
      typeof authorization.scope.operation === "string"
        ? authorization.scope.operation.toLowerCase()
        : "";
    const promptField = ["r2v_generation", "s2v_generation"].includes(operation)
      ? "video_prompt"
      : "storyboard_prompt";
    const field = locator.timelineId
      ? projectJsonPointer(
          "timelines",
          "items",
          locator.timelineId,
          "elements_by_id",
          elementId,
          "creation",
          promptField,
        )
      : undefined;
    return {
      locator: {
        ...locator,
        ...(field ? { field } : {}),
      },
      field,
    };
  }
  if (/^(?:asset|visual-entity|visual-variant):/u.test(targetRef)) {
    const locator = resolveCreatorLocator(
      { page: "assets", assetId: targetRef.slice(targetRef.indexOf(":") + 1) },
      project,
    );
    const parameters = authorization.scope.parameters;
    const variantId =
      parameters && typeof parameters === "object" && !Array.isArray(parameters)
        ? (parameters as Record<string, unknown>).variantId
        : null;
    // image_generation uses asset:<entity> plus parameters.variantId. Only
    // accept a real variant on that entity; an explicit target ref wins.
    if (!locator.variantId && typeof variantId === "string") {
      // A missing/stale target cannot safely fall back to a different active
      // variant. The next project snapshot can make this View available.
      if (
        !project?.visual.entities.items[locator.assetId]?.variants.items[
          variantId
        ]
      )
        return null;
      locator.variantId = variantId;
    }
    const field = locator.variantId
      ? projectJsonPointer(
          "visual",
          "entities",
          "items",
          locator.assetId,
          "variants",
          "items",
          locator.variantId,
          "prompt",
        )
      : undefined;
    return { locator: { ...locator, ...(field ? { field } : {}) }, field };
  }
  if (targetRef.startsWith("timeline:")) {
    return {
      locator: {
        page: "plan",
        timelineId: targetRef.slice("timeline:".length),
      },
    };
  }
  return null;
}

export default function ExecutionAuthorizationCard({
  authorization,
  project,
  locked = false,
}: {
  authorization: ExecutionAuthorizationView;
  project?: ProjectDocument | null;
  /** A batch owns this card's decisions; edit/approve/cancel are disabled. */
  locked?: boolean;
}) {
  const { t } = useTranslation();
  const approve = useExecutionAuthorizationStore((state) => state.approve);
  const decline = useExecutionAuthorizationStore((state) => state.decline);
  const projectId = useExecutionAuthorizationStore((state) => state.projectId);
  const patchProject = useProjectSnapshotStore((state) => state.patch);
  const patching = useProjectSnapshotStore((state) => state.patching);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [editBaseline, setEditBaseline] = useState<ProjectPointerRead | null>(
    null,
  );
  const [saving, setSaving] = useState(false);
  const snapshotEtag = useProjectSnapshotStore((state) => state.etag);
  const [inlineError, setInlineError] = useState<ExecutionInlineError | null>(
    null,
  );
  // The 409 handler itself refreshes the snapshot, so a bare etag change does
  // not prove the blocker is gone. A review block only drops after the review
  // poll watched every blocking review leave the pending list (keeping them is
  // what unblocks Continue). Prompt-sync gates and snapshot conflicts stay
  // visible until the user dismisses them or an approval succeeds, so the
  // guidance cannot flash away right after the failed click that raised it.
  const reviewSyncLoaded = useFileProjectReviewStore(
    (state) => state.projectId === projectId && state.lastGoodAt !== null,
  );
  const pendingReviewKey = useFileProjectReviewStore((state) =>
    state.projectId === projectId
      ? state.reviews.map((review) => review.review_id).join("|")
      : "",
  );
  useEffect(() => {
    setInlineError((current) => {
      if (!current) return current;
      if (current.promptSyncRequired) return current;
      if (!current.reviewBlocked || current.reviewIds.length === 0) {
        // Non-blocking feedback (e.g. a snapshot CAS conflict) is resolved by
        // the refreshed snapshot itself.
        return reviewSyncLoaded ? null : current;
      }
      const pending = new Set(pendingReviewKey.split("|").filter(Boolean));
      return reviewSyncLoaded &&
        !current.reviewIds.some((reviewId) => pending.has(reviewId))
        ? null
        : current;
    });
  }, [pendingReviewKey, reviewSyncLoaded, snapshotEtag]);
  if (authorization.status !== "PENDING") return null;

  const parameterSummary = authorizationParameterSummary(authorization);
  const checkpoint = authorizationCheckpointPhase(authorization);
  const jumpTarget = authorizationJumpTarget(authorization, project);

  // Edit exactly the field the approval binds: the backend re-reads the saved
  // prompt, so editing any other field would be silently dropped. Checkpoints
  // have no prompt field and keep their own upstream editing surfaces (e.g.
  // the blueprint script panel).
  const savedPromptPointer = checkpoint
    ? undefined
    : authorizationSavedPromptPointer(authorization, project);
  const promptField =
    typeof savedPromptPointer === "string" ? savedPromptPointer : undefined;
  const promptEditable = Boolean(promptField && project);
  const promptRead =
    promptField && project ? readProjectPointer(project, promptField) : null;
  const promptText =
    promptRead && typeof promptRead.value === "string" ? promptRead.value : "";
  const baselineText =
    typeof editBaseline?.value === "string" ? editBaseline.value : "";
  const promptDirty = editing && draft !== baselineText;
  const promptChanged =
    editing &&
    (editBaseline?.present !== promptRead?.present ||
      editBaseline?.value !== promptRead?.value);

  const startEditPrompt = () => {
    if (locked) return;
    setDraft(promptText);
    setEditBaseline(promptRead);
    setEditing(true);
  };
  const cancelEditPrompt = () => {
    setEditing(false);
    setEditBaseline(null);
    setDraft("");
  };
  const savePrompt = async () => {
    if (locked || !projectId || !promptField || !editBaseline) return;
    setSaving(true);
    try {
      await patchProject(projectId, [
        {
          op: editBaseline.present ? "replace" : "add",
          path: promptField,
          before: editBaseline.value,
          missingBefore: !editBaseline.present,
          value: draft,
        },
      ]);
      message.success(t("executionAuth.promptSaved"));
      cancelEditPrompt();
    } catch {
      message.error(t("executionAuth.promptSaveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const openTarget = () => {
    if (!jumpTarget || !projectId) return;
    navigateToLocator(projectId, jumpTarget.locator, {
      review: true,
      field: jumpTarget.field,
      description: checkpoint
        ? authorizationOperation(authorization)
        : t("executionAuth.productionConfirm"),
    });
  };

  const blockedByReview = Boolean(inlineError?.reviewBlocked);
  const viewBlockingReviews = () => {
    useDecisionFocusStore.getState().focusReviews(inlineError?.reviewIds ?? []);
  };
  const openPromptSyncGap = () => {
    if (!projectId) return;
    const elementId =
      inlineError?.targetRef?.startsWith("element:") === true
        ? inlineError.targetRef.slice("element:".length)
        : "";
    navigateToLocator(
      projectId,
      resolveCreatorLocator(
        elementId ? { page: "element", elementId } : { page: "plan" },
        project,
      ),
      { description: t("executionAuth.promptSyncRequired"), review: true },
    );
  };

  const continueRun = async () => {
    if (locked || promptDirty || promptChanged || saving || patching || busy)
      return;
    setBusy(true);
    try {
      const payload = authorizationApprovalForSnapshot(
        authorization,
        project,
        projectId,
        useProjectSnapshotStore.getState(),
      );
      if (!payload) {
        message.warning(t("executionAuth.approvalTargetChanged"));
        return;
      }
      await approve(authorization.id, payload);
      message.success(
        t(
          checkpoint
            ? "executionAuth.checkpointConfirmed"
            : "executionAuth.confirmed",
        ),
      );
    } catch (error) {
      if (error instanceof CreatorHttpError && error.status === 409) {
        const details = error.details ?? {};
        const blocker =
          typeof details.blocker === "string" ? details.blocker : "";
        const reviewIds = Array.isArray(details.blockingReviewIds)
          ? details.blockingReviewIds.filter(
              (value): value is string => typeof value === "string",
            )
          : [];
        // The toast truncated this text; keep the full actionable guidance
        // inside the card, and surface structured blockers as actions.
        setInlineError({
          message: error.userMessage,
          blocker,
          reviewIds,
          reviewBlocked: blocker === "WAITING_REVIEW",
          promptSyncRequired: details.promptSyncRequired === true,
          targetRef:
            typeof details.targetRef === "string" ? details.targetRef : "",
        });
        // Let the tray hoist the reviews that block this authorization above
        // it without stealing focus yet (that waits for the user's click).
        useDecisionFocusStore
          .getState()
          .noteBlockingReviews(blocker === "WAITING_REVIEW" ? reviewIds : []);
        if (projectId) {
          void useProjectSnapshotStore.getState().pollOnce(projectId);
        }
      } else {
        message.error(t("agent.executionFailed"));
      }
    } finally {
      setBusy(false);
    }
  };
  const cancelRun = async () => {
    if (locked) return;
    setBusy(true);
    try {
      await decline(authorization.id, authorization.authorizationToken);
      message.success(
        t(
          checkpoint
            ? "executionAuth.checkpointCancelled"
            : "executionAuth.cancelled",
        ),
      );
    } catch {
      message.error(t("agent.executionFailed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <article
      data-execution-authorization-card={authorization.id}
      data-execution-authorization-ready={
        locked ||
        busy ||
        saving ||
        patching ||
        promptDirty ||
        promptChanged ||
        blockedByReview
          ? "false"
          : "true"
      }
      className="rounded-xl border border-[var(--color-warning)]/50 bg-[var(--color-warning-soft)]/40 p-2.5"
    >
      {!checkpoint && (
        <OnboardingHint hintKey="executionAuthorization" className="mb-2">
          {t("executionAuth.firstTimeDesc")}
        </OnboardingHint>
      )}
      <div className="flex items-start gap-2.5">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <span className="inline-flex items-center gap-1 rounded bg-[var(--color-warning-soft)] px-1.5 py-0.5 text-[9px] font-bold text-[var(--color-warning)]">
              {checkpoint ? (
                <ClipboardCheck className="h-3 w-3" />
              ) : (
                <PlayCircle className="h-3 w-3" />
              )}
              {t(
                checkpoint
                  ? "executionAuth.checkpointConfirm"
                  : "executionAuth.productionConfirm",
              )}
            </span>
            <span className="min-w-0 flex-1 truncate text-xs font-semibold text-[var(--color-text-primary)]">
              {authorizationOperation(authorization)}
              {t("executionAuth.waitingConfirm")}
            </span>
            {jumpTarget && projectId && (
              <button
                type="button"
                onClick={openTarget}
                aria-label={t("executionAuth.view")}
                title={
                  checkpoint
                    ? authorizationOperation(authorization)
                    : t("executionAuth.jumpToPrompt")
                }
                className="flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-[var(--color-text-secondary)] hover:bg-[var(--color-accent-soft)] hover:text-[var(--color-accent)]"
              >
                <Eye className="h-3 w-3" />
                {t("executionAuth.view")}
              </button>
            )}
            {promptEditable && !editing && (
              <button
                type="button"
                disabled={locked || busy || saving || patching}
                onClick={startEditPrompt}
                aria-label={t("executionAuth.editPrompt")}
                title={t("executionAuth.editPrompt")}
                className="flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-[var(--color-text-secondary)] hover:bg-[var(--color-accent-soft)] hover:text-[var(--color-accent)]"
              >
                <Pencil className="h-3 w-3" />
                {t("executionAuth.editPrompt")}
              </button>
            )}
          </div>
          <dl className="mt-1.5 space-y-0.5 text-[11px] leading-4">
            <div className="flex gap-1">
              <dt className="shrink-0 text-[var(--color-text-tertiary)]">
                {t("executionAuth.object")}
              </dt>
              <dd className="min-w-0 truncate text-[var(--color-text-secondary)]">
                {authorizationTarget(authorization, project)}
              </dd>
            </div>
            {!checkpoint && (
              <div className="flex gap-1">
                <dt className="shrink-0 text-[var(--color-text-tertiary)]">
                  {t("executionAuth.model")}
                </dt>
                <dd className="min-w-0 truncate text-[var(--color-text-secondary)]">
                  {authorizationModelLabel(authorization)}
                </dd>
              </div>
            )}
            {parameterSummary && (
              <div className="flex gap-1">
                <dt className="shrink-0 text-[var(--color-text-tertiary)]">
                  {t("executionAuth.parameter")}
                </dt>
                <dd className="min-w-0 text-[var(--color-text-secondary)]">
                  {parameterSummary}
                </dd>
              </div>
            )}
          </dl>
        </div>
      </div>
      {editing && promptEditable && (
        <div
          className="mt-2 space-y-1.5"
          data-execution-auth-prompt-editor={authorization.id}
        >
          <label className="block text-[10px] font-medium text-[var(--color-text-tertiary)]">
            {t("executionAuth.promptLabel")}
          </label>
          <textarea
            value={draft}
            rows={4}
            disabled={locked || busy || saving || patching}
            onChange={(event) => setDraft(event.target.value)}
            className="w-full resize-y rounded-md border border-[var(--color-border)] bg-[var(--color-bg-primary)] p-1.5 text-[11px] leading-4 text-[var(--color-text-primary)] focus:border-[var(--color-accent)] focus:outline-none"
          />
          <p className="text-[10px] leading-3 text-[var(--color-text-tertiary)]">
            {t(
              promptChanged
                ? "executionAuth.promptChanged"
                : "executionAuth.promptEditHint",
            )}
          </p>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={locked || !promptDirty || busy || saving || patching}
              onClick={() => void savePrompt()}
              className={BUTTON_PRIMARY}
            >
              {t("executionAuth.savePrompt")}
            </button>
            <button
              type="button"
              disabled={locked || busy || saving || patching}
              onClick={cancelEditPrompt}
              className={BUTTON_GHOST}
            >
              {t("executionAuth.discardEdit")}
            </button>
          </div>
        </div>
      )}
      {inlineError && (
        <div
          role="alert"
          data-execution-auth-error={authorization.id}
          data-execution-auth-blocker={inlineError.blocker || undefined}
          className="mt-2 rounded-md border border-[var(--color-warning)]/50 bg-[var(--color-warning-soft)]/70 p-2"
        >
          <div className="flex items-start gap-1.5">
            <p className="min-w-0 flex-1 whitespace-pre-wrap break-words text-[11px] leading-4 text-[var(--color-text-primary)]">
              {inlineError.message}
            </p>
            <button
              type="button"
              aria-label={t("executionAuth.dismissError")}
              title={t("executionAuth.dismissError")}
              onClick={() => setInlineError(null)}
              className="shrink-0 rounded p-0.5 text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)]"
            >
              <X className="h-3 w-3" />
            </button>
          </div>
          <div className="mt-1.5 flex flex-wrap items-center gap-2">
            {inlineError.reviewBlocked && (
              <button
                type="button"
                data-execution-auth-view-reviews=""
                onClick={viewBlockingReviews}
                className="flex items-center gap-1 text-[11px] font-medium text-[var(--color-accent)] hover:underline"
              >
                <ListChecks className="h-3 w-3" />
                {t("executionAuth.viewPendingReviews")}
              </button>
            )}
            {inlineError.promptSyncRequired && (
              <button
                type="button"
                data-execution-auth-prompt-sync=""
                onClick={openPromptSyncGap}
                className="flex items-center gap-1 text-[11px] font-medium text-[var(--color-accent)] hover:underline"
              >
                <PlayCircle className="h-3 w-3" />
                {t("executionAuth.openWorkbench")}
              </button>
            )}
          </div>
        </div>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          disabled={
            locked ||
            busy ||
            saving ||
            patching ||
            promptDirty ||
            promptChanged ||
            blockedByReview
          }
          title={
            blockedByReview ? t("executionAuth.needReviewFirstHint") : undefined
          }
          data-execution-auth-continue=""
          onClick={() => void continueRun()}
          className="btn-decision flex-1"
        >
          {blockedByReview
            ? t("executionAuth.needReviewFirst")
            : t("executionAuth.continue")}
        </button>
        <button
          type="button"
          disabled={locked || busy || saving || patching}
          onClick={() => void cancelRun()}
          className={`flex-1 ${BUTTON_GHOST}`}
        >
          {t("executionAuth.cancel")}
        </button>
      </div>
    </article>
  );
}
