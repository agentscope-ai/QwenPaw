# -*- coding: utf-8 -*-
# Pylint all-files aliases isolated plugin/local modules to third-party names.
# pylint: disable=no-name-in-module
"""QwenPaw-Data PawApp backend entry point."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import socket
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, Response

from qwenpaw.pawapp import DependencyHealth, DependencyProbe, PawApp

logger = logging.getLogger(__name__)

PLUGIN_DIR = Path(__file__).resolve().parent.parent
if __package__ and __package__.startswith("plugin_"):
    from .backend.config import (
        APP_DATA_DIR,
        CONFIG_JSON_PATH,
        DataAppConfig,
        context_service_env,
        load_config,
        on_before_start,
        prepare_runtime_files,
        save_config,
        seed_from_env,
    )
    from .backend.bridge import (
        BridgeSessionStore,
        EngineClient,
        make_bridge_middleware_factory,
    )
    from .backend.bridge.commands import (
        make_data_command,
        make_datasource_command,
    )
    from .backend.standalone import (
        console_scope,
        identity_namespace,
        dispatch_console_chat,
    )
    from .backend.service_compat import managed_service
    from .backend.model_settings import ModelSettings, ModelSettingsService
    from .backend.context_gateway import ContextGateway
    from .backend.engine_gateway import EngineGateway
    from .backend.runtime import (
        context_python,
        context_working_dir,
        provision_engine_mcp,
        runtime_packages_available,
        skill_layers,
        skills_root,
    )
else:
    if str(PLUGIN_DIR) not in sys.path:
        sys.path.insert(0, str(PLUGIN_DIR))
    from backend.config import (  # noqa: E402
        APP_DATA_DIR,
        CONFIG_JSON_PATH,
        DataAppConfig,
        context_service_env,
        load_config,
        on_before_start,
        prepare_runtime_files,
        save_config,
        seed_from_env,
    )
    from backend.bridge import (  # noqa: E402
        BridgeSessionStore,
        EngineClient,
        make_bridge_middleware_factory,
    )
    from backend.bridge.commands import (  # noqa: E402
        make_data_command,
        make_datasource_command,
    )
    from backend.standalone import (
        console_scope,
        identity_namespace,
        dispatch_console_chat,
    )
    from backend.service_compat import managed_service
    from backend.model_settings import ModelSettings, ModelSettingsService
    from backend.context_gateway import ContextGateway  # noqa: E402
    from backend.engine_gateway import EngineGateway  # noqa: E402
    from backend.runtime import (  # noqa: E402
        context_python,
        context_working_dir,
        provision_engine_mcp,
        runtime_packages_available,
        skill_layers,
        skills_root,
    )


app = PawApp("QwenPaw-Data", app_id="qwenpaw-data")
app.enable_standard_capabilities()
app.enable_dependency_agent_tools()
app.agent_profile(
    "qwenpaw-data",
    name="QwenPaw-Data",
    description="Graph-grounded data analysis with governed queries.",
    persona_dir=PLUGIN_DIR / "agents" / "qwenpaw-data",
    language="en",
    plan_enabled=True,
    pinned=True,
)

_context_token = secrets.token_urlsafe(32)

_active_restore_done = False

# Network configuration is an explicit grant to these two sidecars, not an
# SDK-wide default. App/model credentials come from saved settings instead.
_NETWORK_ENV = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
)


async def _on_before_start() -> None:
    """Wrap the config hook so per-service-start state gets reset.

    The context service keeps the active datasource in memory only, so the
    restore flag must be cleared before every (re)start to re-apply the
    persisted selection once the service is ready again. Host-model reuse
    is also refreshed here so switching the active model in QwenPaw and
    restarting this app is enough to follow the change.
    """
    global _active_restore_done
    _active_restore_done = False
    config = _sync_reuse_from_host(load_config())
    if config.llm.reuse_host or config.embedding.reuse_host:
        # Persist the refreshed snapshot so the Configure page and the
        # regenerated runtime files stay aligned with the host's model.
        save_config(config)
    await on_before_start()


# Engine and Context share the control plane, but retain separate service tokens.
ENGINE_HOME = APP_DATA_DIR / "engine"
_DATA_AUTH_HOME = APP_DATA_DIR / "data-auth"
_DATA_DB_URL = (
    f"sqlite+aiosqlite:///{(_DATA_AUTH_HOME / 'control_plane.db').as_posix()}"
)
_data_service_secret = secrets.token_urlsafe(48)
# Shared signing material lets Engine-issued short-lived workspace tokens work
# in Context. Only the server-side managed children receive it.
_data_auth_secret = secrets.token_urlsafe(48)
_identity_lock = asyncio.Lock()
_data_auth_client: httpx.AsyncClient | None = None


async def _workspace_access_token(identity: str | None) -> str:
    if _engine_service.is_external != _context_service.is_external:
        raise HTTPException(
            503,
            "Engine and Context must share an identity plane",
        )
    if _context_service.is_external:
        auth_url = os.getenv("QWENPAW_DATA_AUTH_URL", "").rstrip("/")
        secret = os.getenv("QWENPAW_DATA_SERVICE_SECRET", "")
        if not auth_url or not secret:
            raise HTTPException(
                503,
                "Configure the external Data Auth URL and service secret",
            )
    else:
        try:
            auth_url = _context_service.base_url
        except RuntimeError as exc:
            raise HTTPException(503, "Data Auth is not ready") from exc
        secret = _data_service_secret

    # Only server-side tools request the original local service identity.
    scope = (
        {"tenant_id": "pawapp", "user_id": identity, "workspace_id": identity}
        if identity is not None
        else {
            "tenant_id": "default",
            "user_id": "__default__",
            "workspace_id": "default",
        }
    )
    client = _data_auth_client
    if client is None:
        raise HTTPException(503, "Data Auth client is not ready")

    async def exchange():
        return await client.post(
            f"{auth_url}/api/auth/temporary-access",
            headers={"X-QwenPaw-Data-Service-Secret": secret},
            json=scope,
        )

    try:
        response = await exchange()
        if (
            response.status_code == 404
            and identity is not None
            and not _context_service.is_external
        ):
            await _provision_workspace(identity)
            response = await exchange()
    except httpx.RequestError as exc:
        raise HTTPException(
            503,
            "Data Auth service is unavailable",
        ) from exc
    if response.status_code in (401, 403, 404):
        raise HTTPException(403, "Data workspace access denied")
    if response.status_code != 200:
        raise HTTPException(503, "Data Auth could not issue a workspace token")
    token = response.json().get("access_token")
    if not isinstance(token, str) or not token:
        raise HTTPException(503, "Data Auth returned no workspace token")
    return token


async def _provision_workspace(identity: str) -> None:
    async with _identity_lock:
        config = load_config()
        graph_ready = bool(
            config.neo4j.uri.strip()
            and config.neo4j.user.strip()
            and config.neo4j.password
        )
        child_env_keys = {
            "path",
            "home",
            "userprofile",
            "systemroot",
            "windir",
            "comspec",
            "pathext",
            "temp",
            "tmp",
            "tmpdir",
            "ssl_cert_file",
            "ssl_cert_dir",
            "requests_ca_bundle",
            "curl_ca_bundle",
        }
        child_env = {
            key: value
            for key, value in os.environ.items()
            if key.casefold() in child_env_keys
        }
        process = await asyncio.create_subprocess_exec(
            str(context_python()),
            str(Path(__file__).with_name("delegated_identity.py")),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            env=child_env,
        )
        try:
            _, stderr = await asyncio.wait_for(
                process.communicate(
                    json.dumps(
                        {
                            "home": str(_DATA_AUTH_HOME),
                            "identity": identity,
                            "graph_ready": graph_ready,
                        },
                    ).encode(),
                ),
                timeout=30,
            )
        except BaseException as exc:
            if process.returncode is None:
                process.kill()
            await asyncio.shield(process.wait())
            if isinstance(exc, TimeoutError):
                raise HTTPException(
                    503,
                    "Data workspace identity initialization timed out",
                ) from exc
            raise
        if process.returncode:
            logger.error(
                "Data workspace identity initialization failed: %s",
                (stderr or b"").decode("utf-8", errors="replace")[-2000:],
            )
            raise HTTPException(403, "Data workspace identity is unavailable")


_context_service = managed_service(
    app,
    "context",
    command=(
        str(context_python()),
        "-m",
        "uvicorn",
        "--app-dir",
        str(Path(__file__).parent),
        "--factory",
        "managed_context:create_app",
        "--host",
        "{host}",
        "--port",
        "{port}",
    ),
    health_path="/api/health",
    cwd=context_working_dir(),
    # Configure owns model/Neo4j credentials. Only the extra runtime knobs
    # listed here may be inherited; Engine and Host credentials stay out.
    inherit_env=(
        *_NETWORK_ENV,
        "QWENPAW_DATA_HOME",
        "NEO4J_DATABASE_DEMO",
        "NEO4J_DATABASE_MCP",
        "DATASOURCES_CONFIG",
        "SEMANTIC_CONFIG_DB_PATH",
        "DOC_STORAGE_DIR",
        "DOC_MAX_SIZE",
        "QWENPAW_DATA_JOBS_DB",
        "EMBEDDING_JOBS_DIR",
        "LLM_HTTP_TIMEOUT",
        "KNOWLEDGE_INGEST_LLM_TIMEOUT",
        "EMBED_API_BATCH",
        "EMBED_API_CONCURRENCY",
        "EMBED_API_MAX_RETRIES",
        "EMBED_API_MAX_INPUT_CHARS",
    ),
    env={
        "QWENPAW_DATA_API_TOKEN": _context_token,
        "QWENPAW_DATA_HOME": str(ENGINE_HOME),
        "QWENPAW_DATA_AUTH_MODE": "multi-user",
        "QWENPAW_DATA_DB_URL": _DATA_DB_URL,
        "QWENPAW_DATA_SERVICE_SECRET": _data_service_secret,
        "QWENPAW_DATA_AUTH_SECRET": _data_auth_secret,
        "QWENPAW_DATA_CLIENT_API_TOKEN": _context_token,
    },
    env_factory=context_service_env,
    external_url_env="QWENPAW_DATA_CONTEXT_URL",
    mode_env="QWENPAW_DATA_CONTEXT_MODE",
    on_before_start=_on_before_start,
    startup_timeout=45,
    display_name="Context API",
    capabilities=("context-search", "semantic-grounding", "governed-query"),
    runtime_remediation=(
        "Install the runtime from PyPI (scripts/setup-pypi.sh) or from the "
        "QwenPaw-Data workspace (scripts/setup-dev.sh); alternatively set "
        "QWENPAW_DATA_CONTEXT_MODE=external with QWENPAW_DATA_CONTEXT_URL and "
        "QWENPAW_DATA_CONTEXT_TOKEN"
    ),
)
_gateway = ContextGateway(
    _context_service,
    _context_token,
    workspace_token=_workspace_access_token,
)

_engine_token = secrets.token_urlsafe(32)


def _engine_context_connection() -> tuple[str, str]:
    """Resolve Context connectivity after the earlier sidecar has started."""
    if _context_service.is_external:
        cm_url = os.getenv("QWENPAW_DATA_CONTEXT_URL", "").strip()
        cm_token = os.getenv("QWENPAW_DATA_CONTEXT_TOKEN", "").strip()
    else:
        try:
            cm_url = _context_service.base_url
        except RuntimeError:
            cm_url = ""
        cm_token = _context_token
    return cm_url, cm_token


async def _engine_before_start() -> None:
    """Prepare the Engine workspace without modifying the Host environment."""
    ENGINE_HOME.mkdir(parents=True, exist_ok=True)
    legacy_sessions = ENGINE_HOME / "host" / "host.db"
    if legacy_sessions.is_file():
        logger.warning(
            "Found a pre-2.0.0 QwenPaw-Data session store at %s. "
            "QwenPaw-Data 2.0.0 does not import this SQLite layout; preserve "
            "the complete old Data home and use the previous compatible "
            "runtime to access its sessions. See the app upgrade notes.",
            legacy_sessions,
        )
    cm_url, cm_token = _engine_context_connection()
    if cm_url:
        provision_engine_mcp(ENGINE_HOME, cm_url, cm_token)
    config = _sync_reuse_from_host(load_config())
    if config.llm.reuse_host or config.embedding.reuse_host:
        save_config(config)


def _engine_env() -> dict[str, str]:
    """Build a fresh Engine-only configuration after startup preparation."""
    environment: dict[str, str] = {}
    cm_url, cm_token = _engine_context_connection()
    if cm_url:
        environment["QWENPAW_DATA_CM_BASE_URL"] = cm_url
        environment["QWENPAW_DATA_CLIENT_API_TOKEN"] = cm_token
    auth_url = os.getenv("QWENPAW_DATA_AUTH_URL", "").strip()
    service_secret = os.getenv("QWENPAW_DATA_SERVICE_SECRET", "").strip()
    if auth_url:
        environment["QWENPAW_DATA_AUTH_URL"] = auth_url
    if service_secret:
        environment["QWENPAW_DATA_SERVICE_SECRET"] = service_secret
    config = load_config()
    if config.llm.model and config.llm.api_key:
        environment["QWENPAW_DATA_MODEL_PROVIDER"] = (
            config.llm.provider or "openai"
        )
        environment["QWENPAW_DATA_MODEL_NAME"] = config.llm.model
        environment["QWENPAW_DATA_MODEL_API_KEY"] = config.llm.api_key
        if config.llm.base_url:
            environment["QWENPAW_DATA_MODEL_BASE_URL"] = config.llm.base_url
    return environment


_engine_service = managed_service(
    app,
    "engine",
    command=(
        str(context_python()),
        "-m",
        "uvicorn",
        "--factory",
        "qwenpaw_data.host.core.api.app:create_app",
        "--host",
        "{host}",
        "--port",
        "{port}",
    ),
    health_path="/health",
    cwd=context_working_dir(),
    inherit_env=(
        *_NETWORK_ENV,
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_CONFIG",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH",
        "QWENPAW_DATA_WORKSPACE_BACKEND",
        "QWENPAW_DATA_STORE",
        "QWENPAW_DATA_FOLLOWUP_ENABLED",
        "QWENPAW_DATA_BIZ_TRACE_ENABLED",
        "QWENPAW_DATA_SPAWN_SUBAGENT_ENABLED",
        "QWENPAW_DATA_MCP_EXECUTION_TIMEOUT",
        "QWENPAW_DATA_MCP_DISCOVERY_TIMEOUT",
        "QWENPAW_DATA_CM_MCP_TIMEOUT",
    ),
    env={
        "QWENPAW_DATA_API_TOKEN": _engine_token,
        "QWENPAW_DATA_HOME": str(ENGINE_HOME),
        "QWENPAW_DATA_AUTH_MODE": "multi-user",
        "QWENPAW_DATA_DB_URL": _DATA_DB_URL,
        "QWENPAW_DATA_SERVICE_SECRET": _data_service_secret,
        "QWENPAW_DATA_AUTH_SECRET": _data_auth_secret,
    },
    env_factory=_engine_env,
    external_url_env="QWENPAW_DATA_ENGINE_URL",
    mode_env="QWENPAW_DATA_ENGINE_MODE",
    on_before_start=_engine_before_start,
    startup_timeout=45,
    display_name="Analysis Engine",
    required=False,
    capabilities=("agent-chat", "analysis-orchestration"),
    runtime_remediation=(
        "Install the runtime from PyPI (scripts/setup-pypi.sh) or from the "
        "QwenPaw-Data workspace (scripts/setup-dev.sh); alternatively set "
        "QWENPAW_DATA_ENGINE_MODE=external with QWENPAW_DATA_ENGINE_URL and "
        "QWENPAW_DATA_ENGINE_TOKEN"
    ),
)
_engine_gateway = EngineGateway(
    _engine_service,
    _engine_token,
    workspace_token=_workspace_access_token,
)


async def _engine_endpoint() -> tuple[str, str]:
    """Resolve the engine base URL + bearer token for server-side calls.

    Mirrors the gateway's managed/external token selection; ``base_url``
    raises RuntimeError while the sidecar is not ready, which the bridge
    client surfaces as an engine-unavailable turn.
    """
    token = (
        os.getenv("QWENPAW_DATA_ENGINE_TOKEN", "").strip()
        if _engine_service.is_external
        else await _workspace_access_token(None)
    )
    return _engine_service.base_url, token


_model_settings = ModelSettingsService(APP_DATA_DIR / "model-bindings")


async def _runtime_models(scope):
    models = await _model_settings.runtime(scope)
    if models.get("databridge") or "databridge" in models["inherit_analysis"]:
        raise HTTPException(
            409,
            "Set databridge.source to 'local' in PawApp model-settings and "
            "select the workspace provider in the Data Console.",
        )
    local_roles = [
        role
        for role in ("analysis", "lightweight")
        if models.get(role) is None
    ]
    if local_roles:
        effective = (await _describe_models(scope))["effective"]
        for role in local_roles:
            if not effective[role]["configured"]:
                raise HTTPException(409, f"{role}_model_missing")
    return models


_bridge_store = BridgeSessionStore(path=APP_DATA_DIR / "bridge_sessions.json")
_bridge_client = EngineClient(_engine_endpoint)
app.middleware(
    make_bridge_middleware_factory(
        client=_bridge_client,
        store=_bridge_store,
    ),
    priority=50,
)
app.command(
    "data",
    description="Toggle data-analysis mode (on/off/status)",
)(make_data_command(_bridge_store))
app.command(
    "datasource",
    description="List engine datasources and select one for analysis",
)(make_datasource_command(_bridge_store, _bridge_client))


def _context_runtime_issue() -> dict[str, str] | None:
    """Detect a context-service misconfiguration at plugin load time.

    The plugin runs in one of two supported modes. External mode (the
    production mode for clean installs) proxies an operator-provided
    Context service and needs a URL and token; managed mode spawns the
    bundled sidecar and needs a provisioned Python runtime. Resolving the
    problem here lets installation surface one actionable error instead
    of registering a service that is doomed to fail its first start.
    """
    mode = os.getenv("QWENPAW_DATA_CONTEXT_MODE", "").strip().lower()
    external_url = os.getenv("QWENPAW_DATA_CONTEXT_URL", "").strip()
    context_external = mode == "external" or bool(external_url)
    engine_mode = os.getenv("QWENPAW_DATA_ENGINE_MODE", "").strip().lower()
    engine_external = engine_mode == "external" or bool(
        os.getenv("QWENPAW_DATA_ENGINE_URL", "").strip()
    )
    if context_external != engine_external:
        return {
            "code": "IDENTITY_PLANE_MISMATCH",
            "message": (
                "Engine and Context must use the same external identity plane"
            ),
            "remediation": (
                "Set both QWENPAW_DATA_ENGINE_MODE and "
                "QWENPAW_DATA_CONTEXT_MODE to external and configure both "
                "service URLs, tokens, QWENPAW_DATA_AUTH_URL, and "
                "QWENPAW_DATA_SERVICE_SECRET; or unset external mode for both."
            ),
        }
    if context_external:
        missing = [
            name
            for name in (
                "QWENPAW_DATA_CONTEXT_URL",
                "QWENPAW_DATA_CONTEXT_TOKEN",
                "QWENPAW_DATA_ENGINE_URL",
                "QWENPAW_DATA_ENGINE_TOKEN",
                "QWENPAW_DATA_AUTH_URL",
                "QWENPAW_DATA_SERVICE_SECRET",
            )
            if not os.getenv(name, "").strip()
        ]
        if missing:
            return {
                "code": "EXTERNAL_MODE_INCOMPLETE",
                "message": (
                    "External context mode is selected but "
                    + " and ".join(missing)
                    + (" is" if len(missing) == 1 else " are")
                    + " not set"
                ),
                "remediation": (
                    "Set QWENPAW_DATA_CONTEXT_URL and "
                    "QWENPAW_DATA_CONTEXT_TOKEN, QWENPAW_DATA_ENGINE_URL, "
                    "QWENPAW_DATA_ENGINE_TOKEN, QWENPAW_DATA_AUTH_URL, and "
                    "QWENPAW_DATA_SERVICE_SECRET for one shared identity "
                    "plane, or unset both external modes to run managed services"
                ),
            }
        return None
    if not _context_service.runtime_available():
        if runtime_packages_available():
            remediation = (
                "The qwenpaw-data runtime packages are installed, but the "
                "chosen Python interpreter is not available. Set "
                "QWENPAW_DATA_CONTEXT_PYTHON to a valid interpreter, or set "
                "QWENPAW_DATA_CONTEXT_MODE=external with "
                "QWENPAW_DATA_CONTEXT_URL and QWENPAW_DATA_CONTEXT_TOKEN"
            )
        else:
            remediation = (
                "Install the runtime from PyPI: scripts/setup-pypi.sh; or "
                "from source: scripts/setup-dev.sh; or set "
                "QWENPAW_DATA_CONTEXT_MODE=external with "
                "QWENPAW_DATA_CONTEXT_URL and QWENPAW_DATA_CONTEXT_TOKEN"
            )
        return {
            "code": "RUNTIME_MISSING",
            "message": (
                "No managed context runtime is provisioned for this install"
            ),
            "remediation": remediation,
        }
    return None


_runtime_issue = _context_runtime_issue()
if _runtime_issue is not None:
    logger.error(
        "qwenpaw-data context service cannot launch: %s [%s]. %s",
        _runtime_issue["message"],
        _runtime_issue["code"],
        _runtime_issue["remediation"],
    )


async def _probe_graph() -> DependencyHealth:
    try:
        await _gateway.json("GET", "/api/v1/admin/explorer/schema")
    except HTTPException:
        return DependencyHealth(
            health="unavailable",
            lifecycle="unmanaged",
            error_code="GRAPH_UNAVAILABLE",
            message="Graph Store is not accepting application requests",
            remediation=(
                "Use qwenpaw-data-cli diagnostics or contact the configured "
                "Graph Store owner"
            ),
        )
    return DependencyHealth(
        health="healthy",
        lifecycle="unmanaged",
        message="Graph grounding is ready",
    )


app.dependency(
    "graph-store",
    display_name="Graph Store",
    ownership="external",
    capabilities=("context-graph", "context-search", "semantic-grounding"),
    required=False,
    probe=DependencyProbe(
        callback=_probe_graph,
        timeout_seconds=5,
        cache_seconds=8,
    ),
)


_skills = skills_root()
_skill_layers = skill_layers(_skills) if _skills is not None else []
_skill_count = sum(
    1
    for layer in _skill_layers
    for child in layer.iterdir()
    if child.is_dir() and (child / "SKILL.md").is_file()
)
# Engine workspaces load Data skills directly; they are not Host-global skills.


app.prompt_section(
    "qwenpaw-data-analysis",
    """
You are operating inside the QwenPaw-Data application runtime. These
instructions and the qwenpaw_data_* tools are app-private; Main Chat must use
the public qwenpaw-data.analyze delegated action instead of invoking them.
Within the Data runtime, for questions that depend on organizational metrics,
datasets, dimensions, prior analysis, or graph context, call
qwenpaw_data_search_context before drawing conclusions. Use
qwenpaw_data_execute_sql only for read-only SQL and preserve the selected data
source. Clearly distinguish retrieved facts, computed results, and inference.
Keep progress narration brief. In the final response, answer the user's
question directly and include the computed rows as a compact table when the
result is small enough to read. Answer in the language of the user's
message, including generated table headers and run summaries; catalog
names such as metric or dataset identifiers stay as stored. State the
observed date coverage exactly; do not speculate about why dates are
absent unless retrieved evidence supports the explanation.
""".strip(),
    after="workspace",
    priority=80,
    agent_id="qwenpaw-data",
)


@app.hook("startup", priority=60)
async def _initialize_config() -> None:
    """Ensure config.json exists and runtime files are generated.

    This runs before managed services start (priority 70) so the context
    service's on_before_start hook can read a fully initialized config.json.
    """
    config = load_config()
    if not CONFIG_JSON_PATH.is_file():
        from qwenpaw.envs import load_envs

        # Model inheritance is resolved per task. Seed only explicitly supplied
        # app environment settings; never copy Host provider credentials here.
        seed_from_env(config, {**os.environ, **load_envs()})
        save_config(config)
    else:
        prepare_runtime_files(config)


@app.hook("startup", priority=90)
async def _start_gateway() -> None:
    global _data_auth_client
    _data_auth_client = httpx.AsyncClient(timeout=10, follow_redirects=False)
    await _gateway.start()
    await _engine_gateway.start()
    # Native chat can run without a Context-console poll. Both the sidecar
    # and gateway must be ready before restoring its persisted datasource.
    await _restore_active_datasource()


@app.hook("shutdown", priority=120)
async def _stop_gateway() -> None:
    global _data_auth_client
    try:
        await _gateway.stop()
    finally:
        try:
            await _engine_gateway.stop()
        finally:
            await _bridge_client.aclose()
            if _data_auth_client is not None:
                await _data_auth_client.aclose()
                _data_auth_client = None


_known_source_dependencies: dict[str, str] = {}
_source_reconcile_lock: asyncio.Lock = asyncio.Lock()
_source_reconciled_at = 0.0
_SOURCE_RECONCILE_MIN_INTERVAL = 10.0
_background_tasks: set[asyncio.Task] = set()


def _spawn_source_reconcile() -> None:
    """Run a throttled reconcile without dropping the task to the GC."""
    task = asyncio.create_task(_reconcile_source_dependencies())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def _spawn_active_restore() -> None:
    """Re-apply the persisted active datasource off the request path."""
    task = asyncio.create_task(_restore_active_datasource())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def _source_probe(source_id: str):
    """Build a governed-query health probe for one data source."""

    async def probe_source() -> DependencyHealth:
        try:
            await _gateway.json(
                "POST",
                "/api/v1/rdb/execute_sql",
                body={
                    "sql": "SELECT 1 AS qwenpaw_data_health_check",
                    "datasource_id": source_id,
                    "max_rows": 1,
                },
            )
        except HTTPException:
            return DependencyHealth(
                health="unavailable",
                lifecycle="unmanaged",
                error_code="DATASOURCE_UNAVAILABLE",
                message="Data source connection check failed",
                remediation=(
                    "Verify the source service, credentials, and "
                    "network access"
                ),
            )
        return DependencyHealth(
            health="healthy",
            lifecycle="unmanaged",
            message="Governed queries are ready",
        )

    return probe_source


async def _reconcile_source_dependencies(*, force: bool = False) -> None:
    """Align ``source:{id}`` dependencies with the live source catalog.

    Sources can be added, renamed, or deleted from the embedded management
    console at any time, so registration is a reentrant reconciliation
    instead of a startup-only, grow-only set.
    """
    global _source_reconciled_at
    async with _source_reconcile_lock:
        now = time.monotonic()
        if (
            not force
            and now - _source_reconciled_at < _SOURCE_RECONCILE_MIN_INTERVAL
        ):
            return
        try:
            response = await _gateway.json(
                "GET",
                "/api/v1/cm/datasources",
                params={"page": 1, "size": 500},
            )
        except HTTPException:
            # Catalog unavailable: keep current registrations instead of
            # mass-dropping dependencies while the service is down.
            return
        desired: dict[str, str] = {}
        for source in response.get("records", []):
            source_id = str(source.get("datasource_id") or "").strip()
            if not source_id:
                continue
            desired[f"source:{source_id}"] = str(
                source.get("datasource_name") or source_id,
            )

        for dependency_id in app.dependencies.ids(prefix="source:"):
            if dependency_id not in desired:
                app.remove_dependency(dependency_id)
                _known_source_dependencies.pop(dependency_id, None)

        for dependency_id, display_name in desired.items():
            if _known_source_dependencies.get(dependency_id) == display_name:
                continue
            app.dependency(
                dependency_id,
                display_name=display_name,
                ownership="external",
                capabilities=("governed-query",),
                required=False,
                probe=DependencyProbe(
                    callback=_source_probe(
                        dependency_id.removeprefix("source:"),
                    ),
                    timeout_seconds=8,
                    cache_seconds=15,
                ),
                replace=dependency_id in _known_source_dependencies,
            )
            _known_source_dependencies[dependency_id] = display_name
        _source_reconciled_at = time.monotonic()


@app.hook("startup", priority=100)
async def _register_data_source_dependencies() -> None:
    """Discover configured sources after the context service is ready."""
    await _reconcile_source_dependencies(force=True)


router = APIRouter()


async def _describe_models(scope):
    result = await _model_settings.describe(scope)
    roles = result["effective"]
    if not any(role["source"] == "app-local" for role in roles.values()):
        return result
    try:
        identity = identity_namespace(scope)
        active_response = await _engine_gateway.json(
            "GET",
            "/api/v1/preferences/active-models",
            user_id=identity,
        )
        provider_response = await _engine_gateway.json(
            "GET",
            "/api/v1/preferences/providers",
            user_id=identity,
        )
        active = active_response["active_models"]
        providers = provider_response["providers"]
        for role in ("analysis", "lightweight", "databridge"):
            if roles[role]["source"] != "app-local":
                continue
            choice = result["settings"][role]
            if role == "databridge" and choice["source"] == "local":
                config = (
                    await _gateway.json(
                        "GET",
                        "/api/system/model-config/",
                        user_id=identity,
                    )
                )["llm"]
                model = config.get("model")
                provider = None
                configured = all(
                    config.get(key) for key in ("model", "base_url", "api_key")
                )
            else:
                prefix = (
                    "light"
                    if role == "lightweight"
                    and choice["source"] == "local"
                    and active.get("light_model_id")
                    else "default"
                )
                model = active.get(f"{prefix}_model_id")
                provider = active.get(f"{prefix}_provider_id")
                configured = any(
                    p["id"] == provider
                    and p["configured"]
                    and any(m["id"] == model for m in p["models"])
                    for p in providers
                )
            roles[role].update(
                model_id=model,
                provider_id=provider,
                configured=bool(configured),
                error=(
                    None
                    if configured
                    else "Configure the app-specific model "
                    "in Advanced settings."
                ),
            )
    except HTTPException:
        for role in roles.values():
            if role["source"] == "app-local":
                role.update(
                    configured=False,
                    error=(
                        "App-specific settings are unavailable. "
                        "Check the Data service."
                    ),
                )
    return result


@router.get("/model-settings")
async def get_model_settings(request: Request):
    return await _describe_models(await console_scope(request))


@router.put("/model-settings")
async def put_model_settings(request: Request, settings: ModelSettings):
    scope = await console_scope(request)
    if settings.databridge.source != "local":
        raise HTTPException(
            422,
            "DataBridge requires databridge.source='local'. "
            "Choose the workspace's DataBridge model in the Data Console.",
        )
    # Validate explicit references without making provider calls.
    _, effective = _model_settings.resolve(scope, settings)
    for role, (_, error) in effective.items():
        if error and getattr(settings, role).source == "host":
            raise HTTPException(422, error)
    await _model_settings.save(scope, settings)
    return await _describe_models(scope)


@router.get("/status")
async def status() -> dict[str, Any]:
    health: dict[str, Any] | None = None
    if _context_service.is_ready:
        health = await _gateway.json("GET", "/api/health")
    return {
        "app": "qwenpaw-data",
        "service": _context_service.status(),
        "engine": _engine_service.status(),
        "runtime": {
            "ok": _runtime_issue is None,
            "issue": _runtime_issue,
        },
        "health": health,
        "skills_available": _skills is not None,
        "skills": {
            "available": _skills is not None,
            "count": _skill_count,
            "providers": len(_skill_layers),
        },
        "dependencies": await app.dependencies.snapshot(),
    }


@router.get("/identity/api/auth/status")
async def embedded_auth_status(request: Request) -> dict:
    await console_scope(request)
    return {"enabled": True, "sso_enabled": False, "sso_login_path": ""}


@router.get("/identity/api/auth/me")
async def embedded_auth_me(request: Request) -> dict:
    scope = await console_scope(request)
    result = await _engine_gateway.json(
        "GET",
        "/api/v1/console/identity",
        user_id=identity_namespace(scope),
    )
    result["display_name"] = scope.principal_id
    result["active_workspace_name"] = scope.workspace_id
    return result


@router.post("/identity/api/auth/refresh")
async def embedded_auth_refresh(request: Request) -> dict:
    # The outer host has already verified its current token. Confirm Data's
    # current membership too; never manufacture a browser Data credential.
    await embedded_auth_me(request)
    return {"ok": True}


@router.get("/context/api/auth/status")
async def context_auth_status() -> dict[str, Any]:
    """Report that the embedded console needs no client-side login.

    The gateway injects the Context service token server-side, so from the
    embedded UI's point of view authentication is never required. Serve both
    contract shapes: ``required`` (public Context AuthGate) and ``enabled``
    (internal Data-Cloud auth store).
    """
    return {"required": False, "enabled": False}


_DATASOURCE_ITEM_RE = re.compile(
    r"(?:^|/)semantic-config/datasource/[^/]+/?$",
)


async def _proxy_set_active_datasource(
    path: str,
    request: Request,
) -> Response:
    """Forward the selection; Data persists it by user and workspace."""
    return await _gateway.proxy(
        path,
        request,
        user_id=identity_namespace(await console_scope(request)),
    )


async def _proxy_delete_datasource(
    path: str,
    request: Request,
) -> Response:
    """Forward deletion; scoped active-selection cleanup belongs to Data."""
    return await _gateway.proxy(
        path,
        request,
        user_id=identity_namespace(await console_scope(request)),
    )


@router.api_route(
    "/context/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
)
async def context_proxy(path: str, request: Request) -> Any:
    # The shell polls the source list; piggyback the persisted-active
    # restore and a throttled reconcile so the selection survives
    # restarts and console-side changes converge onto the dependency
    # catalog without a dedicated timer.
    if request.method == "GET" and path.rstrip("/").endswith(
        "cm/datasources",
    ):
        _spawn_active_restore()
        _spawn_source_reconcile()
    # Datasource lifecycle flows through this proxy, so mirror the
    # context service's in-memory state into config.json here.
    if request.method == "PUT" and path.rstrip("/").endswith(
        "datasources/active",
    ):
        return await _proxy_set_active_datasource(path, request)
    if request.method == "DELETE" and _DATASOURCE_ITEM_RE.search(path):
        return await _proxy_delete_datasource(path, request)
    scope = await console_scope(request)
    return await _gateway.proxy(
        path,
        request,
        user_id=identity_namespace(scope),
    )


@router.api_route(
    "/engine/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
)
async def engine_proxy(path: str, request: Request) -> Any:
    """Forward session/chat traffic to the analysis engine sidecar."""
    # This bridge owns the gateway and shares its path normalization.
    # pylint: disable-next=protected-access
    normalized = _engine_gateway._upstream_path(path).rstrip("/")
    if request.method == "POST" and normalized == "/api/v1/console/chat":
        return await dispatch_console_chat(
            request,
            _engine_gateway,
            _runtime_models,
        )
    if request.method == "POST" and re.fullmatch(
        r"/api/v1/sessions/[^/]+/chats",
        normalized,
    ):
        raise HTTPException(409, "Use the Data console to start an analysis")
    scope = await console_scope(request)
    return await _engine_gateway.proxy(
        path,
        request,
        user_id=identity_namespace(scope),
    )


@router.get("/config")
async def get_config() -> dict[str, Any]:
    """Return the current unified plugin configuration."""
    return load_config().to_dict()


async def _restore_active_datasource() -> None:
    """Re-apply the persisted active datasource after a service (re)start.

    The context service keeps the active selection in memory only; without
    this restore every restart would silently fall back to "no datasource".
    The done flag latches only on success so a restore racing the service's
    startup window retries on the next poll instead of giving up for good.
    """
    global _active_restore_done
    if _active_restore_done or not _context_service.is_ready:
        return
    active_id = (load_config().datasources.active_id or "").strip()
    if not active_id:
        _active_restore_done = True
        return
    try:
        await _gateway.json(
            "PUT",
            "/api/datasources/active",
            body={"datasource_id": active_id},
        )
    except HTTPException:
        logger.warning(
            "Failed to restore active datasource %r "
            "(it may have been deleted)",
            active_id,
        )
        return
    _active_restore_done = True


@router.post("/config")
async def set_config(payload: dict[str, Any]) -> dict[str, Any]:
    """Persist configuration and regenerate runtime files."""
    config = DataAppConfig.from_dict(payload)
    # Saved payloads carry the reuse snapshot from page load; refresh it so
    # saving while reuse is enabled also follows host model switches.
    _sync_reuse_from_host(config)
    save_config(config)
    # These are managed process defaults. The released Console updates
    # workspace model selections through the scoped Data APIs.
    return config.to_dict()


def _resolve_host_active():
    """Return the host's active provider instance and model, if usable.

    The context service only speaks the OpenAI chat-completions protocol,
    so native Anthropic/Gemini protocol providers and providers without an
    explicit base_url cannot serve it. DashScope's compatible-mode endpoint
    stays usable even though the host wraps it with its own chat model
    implementation.
    """
    try:
        from qwenpaw.providers.provider_manager import ProviderManager

        manager = ProviderManager.get_instance()
        slot = manager.get_active_model()
        if slot is None:
            return None
        provider_id = (getattr(slot, "provider_id", "") or "").strip()
        model = (getattr(slot, "model", "") or "").strip()
        if not provider_id or not model:
            return None
        provider = manager.get_provider(provider_id)
        base_url = (getattr(provider, "base_url", "") or "").strip()
        chat_model = (getattr(provider, "chat_model", "") or "").strip()
    except Exception:  # pragma: no cover - host internals unavailable
        return None
    if not base_url or chat_model in {"AnthropicChatModel", "GeminiChatModel"}:
        return None
    return provider, model


def _sync_reuse_from_host(
    config: DataAppConfig,
    *,
    strict: bool = False,
) -> DataAppConfig:
    """Refresh reused model fields from the host's active model.

    Following the host when it switches models is the point of the reuse
    toggle, so every save/start refreshes the snapshot instead of keeping
    the credentials captured when the toggle was first checked. When the
    host has no usable active model the last snapshot is kept (non-strict
    callers) or rejected with an actionable error (the toggle endpoint).
    """
    if not (config.llm.reuse_host or config.embedding.reuse_host):
        return config
    resolved = _resolve_host_active()
    if resolved is None:
        if strict:
            raise HTTPException(
                status_code=400,
                detail=(
                    "No usable active model in the QwenPaw host. Configure "
                    "an OpenAI-compatible model in QwenPaw settings first."
                ),
            )
        logger.warning(
            "Host model reuse is enabled but the QwenPaw host exposes no "
            "usable active model; keeping the stored snapshot",
        )
        return config
    provider, model = resolved
    base_url = (getattr(provider, "base_url", "") or "").strip()
    api_key = (getattr(provider, "api_key", "") or "").strip()
    provider_name = (getattr(provider, "name", "") or "").strip() or (
        getattr(provider, "id", "") or ""
    )
    if config.llm.reuse_host:
        config.llm.provider = "openai"
        config.llm.base_url = base_url
        config.llm.model = model
        config.llm.api_key = api_key
        config.llm.host_provider_name = provider_name
    if config.embedding.reuse_host:
        # The host has no "active embedding model" concept; reuse shares
        # the active provider's endpoint and key while the model stays
        # locally configured.
        config.embedding.base_url = base_url
        config.embedding.api_key = api_key
        config.embedding.host_provider_name = provider_name
    return config


@router.post("/config/reuse-host-model")
async def reuse_host_model(payload: dict[str, Any]) -> dict[str, Any]:
    """Toggle reusing the model configured in the QwenPaw host.

    Enabling copies the host's active model credentials into the plugin
    configuration; the Configure page collapses the manual fields while
    the toggle stays checked. Disabling keeps the last values so switching
    back to manual entry does not lose them.
    """
    target = (payload.get("target") or "").strip()
    reuse = bool(payload.get("reuse"))
    if target not in {"llm", "embedding"}:
        raise HTTPException(
            status_code=400,
            detail="target must be llm or embedding",
        )
    config = load_config()
    section = config.llm if target == "llm" else config.embedding
    section.reuse_host = reuse
    if reuse:
        _sync_reuse_from_host(config, strict=True)
    save_config(config)
    return config.to_dict()


@router.post("/config/restart-context")
async def restart_context_service() -> dict[str, Any]:
    """Restart the managed Context service so saved settings take effect.

    External-mode deployments own the service lifecycle; restarting is a
    no-op that still reports success so the console flow stays uniform.
    """
    if not _context_service.is_external:
        await _context_service.restart()
    return {"ok": True, "external": _context_service.is_external}


@router.post("/config/test/{target}")
async def test_config_target(
    target: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Test connectivity for one configured subsystem.

    Context probes saved provider selections. The host probes explicit draft
    credentials from the legacy operator form before they are saved.
    """
    if target not in {"llm", "embedding", "neo4j"}:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported test target: {target}",
        )

    def _test_neo4j(cfg: dict[str, Any]) -> dict[str, Any]:
        uri = cfg.get("uri", "")
        if not uri:
            return {"ok": False, "error": "Neo4j URI is required"}
        parsed = urlsplit(uri)
        host = parsed.hostname
        port = parsed.port or 7687
        if not host:
            return {"ok": False, "error": "Could not parse Neo4j host"}
        try:
            with socket.create_connection((host, port), timeout=5.0):
                return {"ok": True}
        except OSError as exc:
            # Exception strings can embed resolved addresses; the error
            # class is enough to tell refused connections from timeouts.
            return {
                "ok": False,
                "error": f"Connection failed: {exc.__class__.__name__}",
            }

    if target == "neo4j":
        return await asyncio.to_thread(
            _test_neo4j,
            payload.get("neo4j", {}),
        )

    draft = payload.get(target, {})
    if draft.get("api_key"):
        from openai import AsyncOpenAI, OpenAIError

        if not draft.get("base_url") or not draft.get("model"):
            return {
                "ok": False,
                "error": "Enter the provider URL and model to test this key.",
            }
        try:
            async with AsyncOpenAI(
                api_key=draft["api_key"],
                base_url=draft["base_url"],
                http_client=httpx.AsyncClient(follow_redirects=False),
                timeout=15,
                max_retries=0,
            ) as client:
                if target == "embedding":
                    result = await client.embeddings.create(
                        model=draft["model"],
                        input=["test"],
                    )
                    return {
                        "ok": True,
                        "error": None,
                        "detected_dim": len(result.data[0].embedding),
                    }
                await client.chat.completions.create(
                    model=draft["model"],
                    messages=[{"role": "user", "content": "Reply OK."}],
                    max_tokens=8,
                )
                return {"ok": True, "error": None, "detected_dim": None}
        except (OpenAIError, ValueError, IndexError, httpx.HTTPError) as exc:
            return {
                "ok": False,
                "error": f"Provider test failed ({type(exc).__name__})",
            }

    try:
        result = await _gateway.json(
            "POST",
            f"/api/system/model-config/{target}/test",
            body={
                key: draft[key]
                for key in ("provider_id", "model", "dim", "base_url")
                if key in draft
            },
        )
    except HTTPException as exc:
        # Covers the sidecar startup window and transport failures; the
        # gateway's detail is already a clean user-facing string.
        return {"ok": False, "error": str(exc.detail)}
    return {
        "ok": bool(result.get("success")),
        "error": (
            None
            if result.get("success")
            else str(result.get("message") or "Test failed")
        ),
        "detected_dim": result.get("detected_dim"),
    }


app.include_router(router)


async def qwenpaw_data_search_context(
    query: str,
    datasource_id: str = "",
    domain: str = "",
) -> Any:
    """Find metadata evidence; this does not perform graph/entity research."""
    # 0.4 exposes metadata retrieval separately from research/graph exploration.
    # Keep datasource/domain filters explicit; do not replace them with a prompt.
    params = {"query": query, "datasource_id": datasource_id, "domain": domain}
    metrics = await _gateway.json(
        "GET",
        "/api/v1/cm/search-metrics",
        params=params,
    )
    dimensions = await _gateway.json(
        "GET",
        "/api/v1/cm/dimensions",
        params={
            "name": query,
            "datasource_id": datasource_id,
            "domain": domain,
        },
    )
    return {
        "kind": "metadata_context",
        "metrics": metrics,
        "dimensions": dimensions,
        "scope": {"datasource_id": datasource_id, "domain": domain},
    }


async def qwenpaw_data_list_domains(datasource_id: str = "") -> Any:
    params = {"datasource_id": datasource_id} if datasource_id else None
    return await _gateway.json("GET", "/api/v1/cm/domains", params=params)


async def qwenpaw_data_explore_entity(
    entity_name: str,
    datasource_id: str = "",
    domain: str = "",
) -> Any:
    result = await qwenpaw_data_search_context(
        entity_name,
        datasource_id,
        domain,
    )
    return {
        **result,
        "entity_name": entity_name,
        "limitation": (
            "Metadata lookup only; relationship traversal and deep entity "
            "research are not provided by this compatibility tool."
        ),
    }


async def qwenpaw_data_execute_sql(
    sql: str,
    datasource_id: str = "",
    max_rows: int = 1000,
) -> Any:
    if not 1 <= max_rows <= 1000:
        raise HTTPException(422, "max_rows must be between 1 and 1000")
    datasource_id = (
        datasource_id.strip() or load_config().datasources.active_id
    )
    if not datasource_id:
        raise HTTPException(422, "Select a datasource before executing SQL")
    body: dict[str, Any] = {"sql": sql, "max_rows": max_rows}
    if datasource_id:
        body["datasource_id"] = datasource_id
    return await _gateway.json("POST", "/api/v1/rdb/execute_sql", body=body)


plugin = app
