# -*- coding: utf-8 -*-
import logging
import os
import time

# Acquire environment custody before compatibility shims or third-party imports.
# The lazy plugins package and this module are stdlib-only and PYZ compatible.
from .plugins import dependency_maintenance as _environment_custody

from .plugins.dependency_recovery import (
    recover_additions as _recover_additions,
)

_environment_custody.state_root()
_recover_additions(_environment_custody.host_sites())
_environment_custody.lease_environment(_environment_custody.host_sites())

# These imports must follow environment custody acquisition.
from . import _compat as _compat_bootstrap  # noqa: E402
from .utils.logging import setup_logger  # noqa: E402

# Fallback before we can safely read canonical constant definitions.
LOG_LEVEL_ENV = "QWENPAW_LOG_LEVEL"

_bootstrap_err: Exception | None = None
try:
    # Load persisted env vars before importing modules that read env-backed
    # constants at import time (e.g., WORKING_DIR).
    from .envs import load_envs_into_environ

    load_envs_into_environ()
except Exception as exc:
    # Best effort: package import should not fail if env bootstrap fails.
    _bootstrap_err = exc


def _sanitize_no_proxy() -> None:
    """Normalize bracketed IPv6 entries like ``[::1]`` to ``::1`` in NO_PROXY.

    httpx (and urllib3-style parsers) raise ``InvalidURL: Invalid port ':1]'``
    when NO_PROXY contains ``[::1]``. Stripping only the brackets keeps the
    user's bypass intent (loopback still direct) while making the value
    parseable; legitimate entries are left untouched.
    """
    for key in ("NO_PROXY", "no_proxy"):
        value = os.environ.get(key)
        if not value:
            continue
        parts = [part.strip() for part in value.split(",") if part.strip()]
        cleaned = [
            part[1:-1] if part.startswith("[") and part.endswith("]") else part
            for part in parts
        ]
        if cleaned != parts:
            os.environ[key] = ",".join(cleaned)


_sanitize_no_proxy()

_t0 = time.perf_counter()
setup_logger(os.environ.get(LOG_LEVEL_ENV, "info"))

if _bootstrap_err is not None:
    logging.getLogger(__name__).warning(
        "qwenpaw: failed to load persisted envs on init: %s",
        _bootstrap_err,
    )
logging.getLogger(__name__).debug(
    "%.3fs package init",
    time.perf_counter() - _t0,
)
