"""SDK PawApp routes for authenticated recording and reviewed Skill creation."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError
from qwenpaw.plugins.apps import PawApp, HttpResponse

from .errors import (
    RecordingConsentError,
    RecordingDraftError,
    RecordingLearnError,
    RecordingProtocolError,
    RecordingStateError,
    RecordingStoreError,
)


class RequestError(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


class FeatureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class PrepareLearnRequest(BaseModel):
    """User intent and optional event selection for local evidence preview."""

    model_config = ConfigDict(extra="forbid")

    recording_id: UUID
    goal: str = Field(min_length=1, max_length=500)
    confirmed_context: str = Field(default="", max_length=2000)
    selected_sequences: list[int] | None = Field(default=None, max_length=2000)


class ReviewRecordingRequest(BaseModel):
    """Select one completed recording for local timeline review."""

    model_config = ConfigDict(extra="forbid")

    recording_id: UUID


class GenerateLearnRequest(BaseModel):
    """One-time consent challenge accepted by the user."""

    model_config = ConfigDict(extra="forbid")

    consent_token: UUID
    consent: Literal[True]


class ApproveSkillRequest(BaseModel):
    """Reviewed Skill content explicitly approved for workspace creation."""

    model_config = ConfigDict(extra="forbid")

    draft_id: UUID
    name: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)
    content: str = Field(min_length=1, max_length=100_000)
    approved: Literal[True]


def build_app(runtime):
    app = PawApp("Record & Replay", app_id="record-and-replay")

    def route(path, *, method="POST", body=None, feature=False):
        def register(operation):
            @app.route(path, methods=(method,))
            async def handler(ctx, request):
                try:

                    async def invoke(root):
                        data = None
                        if body is not None:
                            try:
                                data = body.model_validate_json(request.body)
                            except ValidationError as exc:
                                raise RequestError(
                                    422, "invalid_request"
                                ) from exc
                        return await operation(
                            ctx, root, data, request.path_params
                        )

                    if feature:
                        result = await invoke(None)
                    else:
                        async with runtime.request(ctx) as root:
                            result = await invoke(root)
                    if isinstance(result, BaseModel):
                        result = result.model_dump(mode="json")
                    return HttpResponse(result)
                except RequestError as exc:
                    return HttpResponse(
                        {"detail": exc.detail}, status=exc.status_code
                    )
                except RecordingStoreError:
                    if path.startswith("/learn/"):
                        return HttpResponse(
                            {"detail": "recording_not_found"}, status=404
                        )
                    return HttpResponse(
                        {"detail": "recording_store_failed"}, status=500
                    )
                except (
                    RecordingStateError,
                    RecordingProtocolError,
                    RecordingLearnError,
                ) as exc:
                    return HttpResponse(
                        {"detail": str(exc)}, status=_error_status(exc)
                    )

            return handler

        return register

    @route("/feature", method="GET", feature=True)
    async def feature(ctx, root, data, params):
        return runtime.feature_status()

    @route("/feature", method="PUT", body=FeatureRequest, feature=True)
    async def set_feature(ctx, root, data, params):
        return await runtime.set_enabled(data.enabled)

    @route("/status", method="GET")
    async def status(ctx, root, data, params):
        return await runtime.recording.status()

    @route("/start")
    async def start(ctx, root, data, params):
        return await runtime.recording.start(
            workspace_dir=root,
            agent_id=ctx.workspace_id,
            user_id=ctx.user_id,
        )

    def control(path, method):
        @route(path)
        async def run(ctx, root, data, params):
            return await getattr(runtime.recording, method)()

    control("/pause", "pause")
    control("/resume", "resume")
    control("/stop", "stop")
    control("/permission/request", "request_permissions")

    @route("/learn/review", body=ReviewRecordingRequest)
    async def review(ctx, root, data, params):
        return await runtime.learning.review(
            workspace_dir=root,
            agent_id=ctx.workspace_id,
            recording_id=data.recording_id,
        )

    @route("/learn/prepare", body=PrepareLearnRequest)
    async def prepare(ctx, root, data, params):
        return await runtime.learning.prepare(
            workspace_dir=root,
            agent_id=ctx.workspace_id,
            models=ctx.models,
            **data.model_dump(),
        )

    @route("/learn/generate", body=GenerateLearnRequest)
    async def generate(ctx, root, data, params):
        return await runtime.learning.generate(
            workspace_dir=root,
            agent_id=ctx.workspace_id,
            models=ctx.models,
            consent_token=data.consent_token,
        )

    @route("/learn/draft/{recording_id}", method="GET")
    async def draft(ctx, root, data, params):
        try:
            recording_id = UUID(params["recording_id"])
        except ValueError as exc:
            raise RequestError(422, "invalid_recording_id") from exc
        return await runtime.learning.recover_draft(
            workspace_dir=root,
            agent_id=ctx.workspace_id,
            recording_id=recording_id,
        )

    @route("/learn/approve", body=ApproveSkillRequest)
    async def approve(ctx, root, data, params):
        return await runtime.learning.approve_skill(
            workspace_dir=root,
            agent_id=ctx.workspace_id,
            draft_id=data.draft_id,
            name=data.name,
            content=data.content,
        )

    @route("/learn/draft/{draft_id}", method="DELETE")
    async def forget(ctx, root, data, params):
        try:
            draft_id = UUID(params["draft_id"])
        except ValueError as exc:
            raise RequestError(422, "invalid_draft_id") from exc
        await runtime.learning.forget_draft(
            workspace_dir=root,
            agent_id=ctx.workspace_id,
            draft_id=draft_id,
        )
        return {"ok": True}

    return app


def _error_status(exc):
    code = str(exc).split(":", 1)[0]
    if isinstance(exc, RecordingConsentError):
        return 403
    if isinstance(exc, RecordingStateError):
        return 409
    if isinstance(exc, RecordingProtocolError):
        if code in {
            "input_monitoring_denied",
            "input_monitoring_permission_required",
            "accessibility_permission_required",
            "screen_recording_permission_required",
            "recording_permission_revoked",
        }:
            return 403
        if code in {
            "recording_screen_locked",
            "recording_secure_input",
            "recording_session_inactive",
            "recording_environment_changed",
        }:
            return 409
        return 503
    if isinstance(exc, RecordingDraftError):
        if code in {
            "skill_name_conflict",
            "skill_draft_has_unresolved_ambiguities",
        }:
            return 409
        return 422
    if code in {
        "learn_model_unavailable",
        "learn_provider_unavailable",
        "learn_model_timeout",
        "learn_model_failed",
    }:
        return 503
    return 400
