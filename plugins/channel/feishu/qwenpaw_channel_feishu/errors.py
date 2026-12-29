# -*- coding: utf-8 -*-
"""SDK-free delivery failure shared by the Driver and messaging platform."""


class FeishuDeliveryError(RuntimeError):
    """Describe a determinate or uncertain platform delivery failure."""

    def __init__(
        self,
        reason_code: str,
        *,
        side_effect_possible: bool,
        retryable: bool = False,
    ) -> None:
        self.reason_code = reason_code
        self.side_effect_possible = side_effect_possible
        self.retryable = retryable
        super().__init__(reason_code)


class FeishuAuthError(RuntimeError):
    """Permanent Feishu credential rejection that should not be retried."""


def is_permanent_auth_error(exc: BaseException) -> bool:
    """Return True when Feishu explicitly rejected app credentials."""
    if isinstance(exc, FeishuAuthError):
        return True
    code = getattr(exc, f"code", None)
    if code in {10003, 10014, 99991661, 99991663, 99991664}:
        return True
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            f"invalid app_id",
            f"invalid app_secret",
            f"app_secret invalid",
            f"credentials were rejected",
        )
    )
