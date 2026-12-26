# -*- coding: utf-8 -*-
"""Tests for ``security.governance.disabled_builtin_rules`` (#8955)."""

from __future__ import annotations

import json

import pytest

from qwenpaw.config.config import Config
from qwenpaw.config.utils import load_config
from qwenpaw.governance.policy import (
    GovernanceAction,
    GovernanceRule,
    ToolCallSpec,
    load_governance_policy,
)

SUDO_RULE = "Bash(sudo *)"
SUDO_DETECTION_RULE = "TOOL_CMD_PRIVILEGE_ESCALATION"


@pytest.fixture
def policy(tmp_path):
    """The policy a fresh workspace loads."""
    loaded = load_governance_policy(str(tmp_path / "gov"), str(tmp_path))
    loaded.execution_level = "smart"
    return loaded


@pytest.fixture
def configure(tmp_path, monkeypatch):
    """Write config.json and make the policy read it with the real loader."""
    path = tmp_path / "config.json"

    def write(disabled=(), detection=(SUDO_DETECTION_RULE,)):
        security = {
            "tool_guard": {"disabled_rules": list(detection)},
            "governance": {"disabled_builtin_rules": list(disabled)},
        }
        path.write_text(json.dumps({"security": security}), encoding="utf-8")

    write()
    monkeypatch.setattr(
        "qwenpaw.config.load_config",
        lambda: load_config(path),
    )
    return write


def _call(tool: str, target: str) -> ToolCallSpec:
    return ToolCallSpec(tool, target, "agent", "session")


def test_no_rule_is_disabled_by_default():
    assert not Config().security.governance.disabled_builtin_rules


def test_disabled_sudo_rule_no_longer_asks(policy, configure):
    call = _call("Bash", "sudo whoami")
    before = policy.evaluate(call)
    assert (before.action, before.source) == (
        GovernanceAction.ASK,
        "builtin_rules",
    )

    # Same policy object: the change must not need a reload.
    configure([SUDO_RULE])

    assert policy.evaluate(call).action == GovernanceAction.SANDBOX_FALLBACK
    assert policy.evaluate_source(call) != "builtin_rules"


def test_user_allow_rule_applies_once_builtin_is_disabled(policy, configure):
    policy.add_rule(
        GovernanceRule(match=SUDO_RULE, action=GovernanceAction.ALLOW),
    )
    call = _call("Bash", "sudo whoami")
    assert policy.evaluate(call).action == GovernanceAction.ASK

    configure([SUDO_RULE])

    decision = policy.evaluate(call)
    assert decision.action == GovernanceAction.ALLOW
    assert decision.source == "user_rules"


def test_user_allow_rule_covers_disabled_subcommand(policy, configure):
    policy.add_rule(
        GovernanceRule(match=SUDO_RULE, action=GovernanceAction.ALLOW),
    )
    policy.add_rule(
        GovernanceRule(match="Bash(echo *)", action=GovernanceAction.ALLOW),
    )
    call = _call("Bash", "echo hi && sudo whoami")
    assert policy.evaluate(call).action != GovernanceAction.ALLOW

    configure([SUDO_RULE])

    assert policy.evaluate(call).action == GovernanceAction.ALLOW


def test_detection_rule_still_asks_when_only_builtin_is_disabled(
    policy,
    configure,
):
    configure([SUDO_RULE], detection=())

    decision = policy.evaluate(_call("Bash", "sudo whoami"))

    assert decision.action == GovernanceAction.ASK
    assert decision.source != "builtin_rules"


@pytest.mark.parametrize("entry", ["*", "Bash(*)", "Bash(sudo", "sudo"])
def test_entries_are_literal_not_globs(policy, configure, entry):
    configure([entry])

    decision = policy.evaluate(_call("Bash", "sudo whoami"))

    assert decision.source == "builtin_rules"


def test_other_builtin_rules_stay_active(policy, configure):
    configure([SUDO_RULE])

    decision = policy.evaluate(_call("Read", "/home/me/.ssh/id_rsa"))

    assert decision.action == GovernanceAction.ASK


def test_deny_rules_and_danger_checks_cannot_be_disabled(policy, configure):
    deny = GovernanceRule(match="Bash(evil *)", action=GovernanceAction.DENY)
    policy.builtin_rules.append(deny)
    configure([SUDO_RULE, deny.match])

    for command in ("evil now", "sudo rm -rf /"):
        decision = policy.evaluate(_call("Bash", command))
        assert decision.action == GovernanceAction.DENY, command


def test_unreadable_config_keeps_every_rule_active(policy, monkeypatch):
    def fail():
        raise OSError("unreadable")

    monkeypatch.setattr("qwenpaw.config.load_config", fail)

    decision = policy.evaluate(_call("Bash", "sudo whoami"))

    assert decision.source == "builtin_rules"
