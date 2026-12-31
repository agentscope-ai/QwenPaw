# -*- coding: utf-8 -*-
"""Tests for CLI --agent-id parameter support."""
import json
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock
import pytest
from click.testing import CliRunner

from qwenpaw.cli.channels_cmd import channels_group
from qwenpaw.cli.cron_cmd import cron_group
from qwenpaw.cli.daemon_cmd import daemon_group
from qwenpaw.cli.chats_cmd import chats_group
from qwenpaw.cli.skills_cmd import skills_group
from qwenpaw.config.config import AgentProfileConfig


@pytest.fixture
def temp_config_dir():
    """Create a temporary config directory."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_dir = Path(tmpdir)
        workspaces_dir = config_dir / "workspaces"
        workspaces_dir.mkdir()

        # Create default agent workspace
        default_ws = workspaces_dir / "default"
        default_ws.mkdir()

        # Create test agent workspace
        test_ws = workspaces_dir / "abc123"
        test_ws.mkdir()

        yield config_dir, default_ws, test_ws


def test_channels_list_default_agent(
    temp_config_dir,
):  # pylint: disable=W0621,W0613
    """Test qwenpaw channels list uses default agent by default."""
    _, default_ws, _ = temp_config_dir

    # Create agent config for default
    agent_config_path = default_ws / "agent.json"
    agent_config = AgentProfileConfig(
        id="default",
        name="Default Agent",
        workspace_dir=str(default_ws),
    )
    agent_config_path.write_text(
        json.dumps(agent_config.model_dump(exclude_none=True)),
        encoding="utf-8",
    )

    runner = CliRunner()

    with patch("qwenpaw.cli.channels_cmd.load_agent_config") as mock_load:
        mock_load.return_value = agent_config
        runner.invoke(channels_group, ["list"])

        # Should call with 'default' agent
        mock_load.assert_called_once_with("default")


def test_channels_list_custom_agent(
    temp_config_dir,
):  # pylint: disable=W0621,W0613
    """Test qwenpaw channels list with custom agent_id."""
    _, _, test_ws = temp_config_dir

    # Create agent config for test agent
    agent_config_path = test_ws / "agent.json"
    agent_config = AgentProfileConfig(
        id="abc123",
        name="Test Agent",
        workspace_dir=str(test_ws),
    )
    agent_config_path.write_text(
        json.dumps(agent_config.model_dump(exclude_none=True)),
        encoding="utf-8",
    )

    runner = CliRunner()

    with patch("qwenpaw.cli.channels_cmd.load_agent_config") as mock_load:
        mock_load.return_value = agent_config
        runner.invoke(
            channels_group,
            ["list", "--agent-id", "abc123"],
        )

        # Should call with custom agent
        mock_load.assert_called_once_with("abc123")


def test_cron_list_with_agent_id():
    """Test qwenpaw cron list with --agent-id."""
    runner = CliRunner()

    with patch("qwenpaw.cli.cron_cmd.client") as mock_client:
        mock_response = MagicMock()
        mock_response.json.return_value = {"jobs": []}
        mock_response.raise_for_status = MagicMock()
        mock_client.return_value.__enter__.return_value.get.return_value = (
            mock_response
        )

        runner.invoke(
            cron_group,
            ["list", "--agent-id", "test123"],
        )

        # Verify X-Agent-Id header was set
        call_args = (
            mock_client.return_value.__enter__.return_value.get.call_args
        )
        assert call_args is not None
        if call_args[1].get("headers"):
            assert call_args[1]["headers"]["X-Agent-Id"] == "test123"


def test_daemon_status_default_agent():
    """Test qwenpaw daemon status defaults to 'default' agent."""
    runner = CliRunner()

    with patch("qwenpaw.cli.daemon_cmd.run_daemon_status") as mock_status:
        with patch("qwenpaw.cli.daemon_cmd._get_agent_workspace") as mock_ws:
            mock_ws.return_value = "/tmp/default"
            mock_status.return_value = "Status: OK"

            runner.invoke(daemon_group, ["status"])

            # Should use default agent
            mock_ws.assert_called_once_with("default")


def test_daemon_status_custom_agent():
    """Test qwenpaw daemon status with custom agent."""
    runner = CliRunner()

    with patch("qwenpaw.cli.daemon_cmd.run_daemon_status") as mock_status:
        with patch("qwenpaw.cli.daemon_cmd._get_agent_workspace") as mock_ws:
            mock_ws.return_value = "/tmp/xyz789"
            mock_status.return_value = "Status: OK"

            runner.invoke(
                daemon_group,
                ["status", "--agent-id", "xyz789"],
            )

            # Should use custom agent
            mock_ws.assert_called_once_with("xyz789")


def test_skills_list_default_agent():
    """Test qwenpaw skills list defaults to 'default' agent."""
    runner = CliRunner()

    with patch(
        "qwenpaw.cli.skills_cmd._get_agent_workspace",
    ) as mock_ws:
        with patch("qwenpaw.cli.skills_cmd.SkillService") as mock_service:
            mock_ws.return_value = "/tmp/default"
            mock_service_instance = MagicMock()
            mock_service_instance.list_all_skills.return_value = []
            mock_service.return_value = mock_service_instance

            runner.invoke(skills_group, ["list"])

            # Should use default agent
            mock_ws.assert_called_once_with("default")


def test_skills_list_custom_agent():
    """Test qwenpaw skills list with custom agent."""
    runner = CliRunner()

    with patch(
        "qwenpaw.cli.skills_cmd._get_agent_workspace",
    ) as mock_ws:
        with patch("qwenpaw.cli.skills_cmd.SkillService") as mock_service:
            mock_ws.return_value = "/tmp/abc123"
            mock_service_instance = MagicMock()
            mock_service_instance.list_all_skills.return_value = []
            mock_service.return_value = mock_service_instance

            runner.invoke(
                skills_group,
                ["list", "--agent-id", "abc123"],
            )

            # Should use custom agent
            mock_ws.assert_called_once_with("abc123")


def test_chats_list_with_agent_id():
    """Test qwenpaw chats list with --agent-id."""
    runner = CliRunner()

    with patch("qwenpaw.cli.chats_cmd.client") as mock_client:
        mock_response = MagicMock()
        mock_response.json.return_value = []
        mock_response.raise_for_status = MagicMock()
        mock_client.return_value.__enter__.return_value.get.return_value = (
            mock_response
        )

        runner.invoke(
            chats_group,
            ["list", "--agent-id", "xyz789"],
        )

        # Verify X-Agent-Id header was set
        call_args = (
            mock_client.return_value.__enter__.return_value.get.call_args
        )
        assert call_args is not None
        if call_args[1].get("headers"):
            assert call_args[1]["headers"]["X-Agent-Id"] == "xyz789"


def test_chats_commands_forward_target_and_input_identity(monkeypatch):
    import httpx

    from qwenpaw.cli import chats_cmd

    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={"run_id": "r"})

    def connect(url):
        return httpx.Client(
            base_url=url,
            transport=httpx.MockTransport(respond),
        )

    monkeypatch.setattr(chats_cmd, "client", connect)
    runner = CliRunner()

    def invoke(*args):
        return runner.invoke(chats_group, [*args, "--agent-id", "agent"])

    assert invoke("status", "chat").exit_code == 0
    assert calls[-1].url.path == "/api/chats/chat/status"
    path = "/api/console/chat/chat/subscriptions"
    assert invoke("subscriptions", "chat").exit_code == 0
    assert calls[-1].url.path == path
    spec = {"source": "agent:analyst", "topic": "market.alert"}
    assert (
        invoke("subscriptions", "chat", "--add", json.dumps(spec)).exit_code
        == 0
    )
    assert calls[-1].method == "POST" and json.loads(calls[-1].content) == spec
    assert invoke("subscriptions", "chat", "--remove", "watch").exit_code == 0
    assert (
        calls[-1].method == "DELETE" and calls[-1].url.path == path + "/watch"
    )
    assert invoke("follow-up", "chat", "task-1").exit_code == 0
    assert calls[-1].url.path == "/api/console/chat/task/task-1/follow-up"
    assert dict(calls[-1].url.params) == {"chat_id": "chat", "enabled": "true"}
    for intent in ("inject", "steer", "interrupt", "follow_up", "auto"):
        target = intent in ("steer", "interrupt")
        options = ["--run-id", "r"] if target else []
        result = invoke(
            "send",
            "chat",
            "green",
            "--intent",
            intent,
            "--event-id",
            "build",
            *options,
        )
        assert result.exit_code == 0, result.output
        assert calls[-1].url.path == "/api/console/chat/input"
        assert json.loads(calls[-1].content) == {
            "chat_id": "chat",
            "intent": intent,
            "input_id": "build",
            "expected_run_id": "r" if target else None,
            "input": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "green"}],
                },
            ],
        }
    assert invoke("stop", "chat", "--run-id", "r").exit_code == 0
    assert calls[-1].url.path == "/api/console/chat/stop"
    assert dict(calls[-1].url.params) == {
        "chat_id": "chat",
        "expected_run_id": "r",
    }
    assert all(r.headers["X-Agent-Id"] == "agent" for r in calls)
    calls.clear()
    assert invoke("stop", "chat").exit_code == 2
    assert invoke("send", "chat", "green", "--intent", "steer").exit_code == 2
    assert not calls


def test_chats_update_uses_minimal_payload():
    """Chat rename should send only the intended patch fields."""
    runner = CliRunner()

    with patch("qwenpaw.cli.chats_cmd.client") as mock_client:
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {"id": "chat-1", "name": "Renamed"}
        mock_client.return_value.__enter__.return_value.put.return_value = (
            mock_response
        )

        runner.invoke(
            chats_group,
            ["update", "chat-1", "--name", "Renamed"],
        )

        call_args = (
            mock_client.return_value.__enter__.return_value.put.call_args
        )
        assert call_args is not None
        assert call_args.args[0] == "/chats/chat-1"
        assert call_args.kwargs["json"] == {
            "name": "Renamed",
        }


def test_chats_create_inline_payload_is_a_valid_chat_spec():
    """Inline creation must not send an empty id (ChatSpec rejects it)."""
    from qwenpaw.app.chats.models import ChatSpec

    runner = CliRunner()

    with patch("qwenpaw.cli.chats_cmd.client") as mock_client:
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {"id": "chat-1", "name": "Example"}
        mock_client.return_value.__enter__.return_value.post.return_value = (
            mock_response
        )

        result = runner.invoke(
            chats_group,
            [
                "create",
                "--session-id",
                "console:example",
                "--user-id",
                "default",
                "--name",
                "Example",
            ],
        )

        assert result.exit_code == 0, result.output
        call_args = (
            mock_client.return_value.__enter__.return_value.post.call_args
        )
        assert call_args is not None
        assert call_args.args[0] == "/chats"
        payload = call_args.kwargs["json"]
        assert "id" not in payload
        # The server validates the body as a ChatSpec before creating it.
        spec = ChatSpec.model_validate(payload)
        assert spec.name == "Example"
        assert spec.session_id == "console:example"
