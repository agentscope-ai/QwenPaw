"""本人历史产物链接应绑定登记 ID，而非短期令牌或机器绝对目录。"""
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from qwenpaw.access.agent_repository import agent_database_id
from qwenpaw.schemas import AudioContent, DataContent, FileContent, Message, TextContent


def artifact(owner, conversation, agent="designer", **changes):
    return SimpleNamespace(
        id=changes.get("id", uuid4()), owner_user_id=owner,
        agent_id=agent_database_id(agent), conversation_id=conversation,
        relative_path=changes.get("relative_path", "artifacts/.registered/archive/防水简报.pdf"),
        original_name=changes.get("original_name", "防水简报.pdf"), status=changes.get("status", "active"),
        created_at=datetime.now(UTC),
    )


def test_registered_owner_history_links_survive_old_host_token_and_archive_paths(tmp_path):
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    record = artifact(owner, conversation)
    path = tmp_path / "user_workspaces" / str(owner) / "designer" / record.relative_path
    expected = f"/api/console/artifacts/{record.id}/download"
    old_url = f"https://old-host.invalid/api/console/artifacts/{record.id}/download?token=expired"
    output = [{"type": "data", "name": record.original_name, "source": {"type": "url", "url": path.as_uri()}}]
    messages = [Message(content=[
        FileContent(file_url=path.as_uri()), FileContent(file_url=old_url),
        TextContent(text=f"[下载简报]({old_url})"),
        DataContent(data={"output": output}),
    ])]
    normalize_owned_artifact_history(messages, [record], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert [item.file_url for item in messages[0].content[:2]] == [expected, expected]
    assert messages[0].content[0].filename == "防水简报.pdf"
    assert messages[0].content[2].text == f"[下载简报]({expected})"
    assert messages[0].content[3].data["output"][0]["source"]["url"] == expected
    assert output[0]["source"]["url"] == path.as_uri(), "不能改写原始消息事实"


@pytest.mark.parametrize("scope", ["other_user", "other_agent", "other_conversation", "deleted"])
def test_only_matching_live_artifact_metadata_can_rewrite_a_reference(tmp_path, scope):
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    record = artifact(uuid4() if scope == "other_user" else owner,
        uuid4() if scope == "other_conversation" else conversation,
        agent="other-agent" if scope == "other_agent" else "designer",
        status="deleted" if scope == "deleted" else "active")
    old_url = f"https://old-host.invalid/api/console/artifacts/{record.id}/download?token=expired"
    messages = [Message(content=[FileContent(file_url=old_url), AudioContent(data=old_url)])]
    normalize_owned_artifact_history(messages, [record], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].file_url == old_url
    assert messages[0].metadata["qwenpaw_file_reference_status"][0]["code"] == "artifact_reference_unavailable"


def test_same_filename_is_not_proof_of_a_registered_file(tmp_path):
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    record = artifact(owner, conversation)
    source = tmp_path / "unrelated" / record.original_name
    messages = [Message(content=[FileContent(file_url=source.as_uri())])]
    normalize_owned_artifact_history(messages, [record], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].file_url == source.as_uri()


def test_legacy_send_file_projection_keeps_data_block_name_and_stable_delivery_link(tmp_path):
    import json
    from agentscope.message import Msg
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history
    from qwenpaw.app.chats.utils import agentscope_msg_to_message

    identifier = uuid4()
    owner, conversation = uuid4(), uuid4()
    registered = artifact(owner, conversation, id=identifier)
    expected = f"/api/console/artifacts/{identifier}/download"
    message = Msg(name="assistant", role="assistant", content=[{
        "type": "tool_result", "id": "send-report", "name": "send_file_to_user",
        "output": [
            {"type": "data", "name": "防水简报.pdf", "source": {"type": "url", "url": "file:///old-machine/report.pdf", "media_type": "application/pdf"}},
            {"type": "text", "text": f"File sent successfully. Download link: {expected}\nUse this exact relative URL."},
        ],
    }])
    restored = Msg.model_validate_json(message.model_dump_json())
    messages = agentscope_msg_to_message([restored])
    normalize_owned_artifact_history(messages, [registered], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    blocks = json.loads(messages[0].content[0].data["output"])
    assert blocks[0]["source"]["url"] == expected
    assert blocks[0]["name"] == "防水简报.pdf"
    assert "qwenpaw_file_reference_status" not in (messages[0].metadata or {})


def test_registered_attachment_is_not_misdiagnosed_as_missing_artifact(tmp_path):
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history
    owner, conversation = uuid4(), uuid4()
    source = tmp_path / "original.pdf"
    messages = [Message(content=[FileContent(file_url=source.as_posix())])]
    normalize_owned_artifact_history(messages, [], owner_user_id=owner, agent_key="designer",
        conversation_id=conversation, working_dir=tmp_path,
        attachments=[SimpleNamespace(lifecycle="temporary", storage_key=str(source))])
    assert "qwenpaw_file_reference_status" not in (messages[0].metadata or {})


def test_migrated_registered_send_result_restores_exact_snapshot_and_filename(tmp_path):
    """9/17 旧发送结果没有登记 ID，迁移后仍应匹配完整快照路径。"""
    from copy import deepcopy
    import json
    from urllib.parse import quote
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    name = "2026-09-17_防水行业新闻简报.pdf"
    relative = "artifacts/.registered/22b7594a9437e688c1ce8f25/" + name
    registered = artifact(owner, conversation, relative_path=relative, original_name=name)
    other_version = artifact(owner, conversation,
        relative_path="artifacts/.registered/45b62de3c9c700aec09d8627/" + name,
        original_name=name)
    original_url = (f"file:///C:/ProgramData/QwenPaw/working/user_workspaces/{owner}/designer/"
                    + quote(relative, safe="/"))
    output = [
        {"type": "data", "source": {"type": "url", "url": original_url, "media_type": "application/pdf"}},
        {"type": "text", "text": "File sent successfully."},
    ]
    original_data = {"name": "send_file_to_user", "state": "success", "output": json.dumps(output)}
    untouched = deepcopy(original_data)
    messages = [Message(content=[DataContent(data=original_data)])]
    normalize_owned_artifact_history(messages, [other_version, registered], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    restored = json.loads(messages[0].content[0].data["output"])
    assert restored[0]["source"]["url"] == f"/api/console/artifacts/{registered.id}/download"
    assert restored[0]["name"] == name
    assert original_data == untouched
    assert output[0]["source"]["url"] == original_url
    assert "qwenpaw_file_reference_status" not in (messages[0].metadata or {})


@pytest.mark.parametrize("reference_kind", ["windows_uri", "windows_path", "windows_slashes", "posix_uri", "posix_path", "preview_windows", "preview_posix"])
@pytest.mark.parametrize("block_kind", ["file", "tool"])
def test_registered_history_rebinds_portable_absolute_references(tmp_path, reference_kind, block_kind):
    from urllib.parse import quote
    from qwenpaw.app.chats.artifact_history import has_artifact_history_references, normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    record = artifact(owner, conversation)
    suffix = f"user_workspaces/{owner}/designer/{record.relative_path}"
    raw = "C:/old-working/" + suffix if reference_kind.startswith("windows") or reference_kind == "preview_windows" else "/srv/old-working/" + suffix
    if reference_kind == "windows_uri":
        reference = "file:///" + quote(raw, safe="/:")
    elif reference_kind == "windows_path":
        reference = raw.replace("/", "\\")
    elif reference_kind == "posix_uri":
        reference = "file://localhost" + quote(raw, safe="/")
    elif reference_kind.startswith("preview_"):
        reference = "https://old-host.invalid/api/files/preview/" + quote(raw, safe="") + "?token=expired"
    else:
        reference = raw
    if block_kind == "file":
        part = FileContent(file_url=reference)
    else:
        part = DataContent(data={"name": "send_file_to_user", "output": [{
            "type": "data", "source": {"type": "url", "url": reference, "media_type": "application/pdf"},
        }, {"type": "text", "text": "File sent successfully."}]})
    messages = [Message(content=[part])]
    assert has_artifact_history_references(messages)
    normalize_owned_artifact_history(messages, [record], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    expected = f"/api/console/artifacts/{record.id}/download"
    if block_kind == "file":
        assert part.file_url == expected
        assert part.filename == record.original_name
    else:
        assert part.data["output"][0]["source"]["url"] == expected
        assert part.data["output"][0]["name"] == record.original_name
    assert "qwenpaw_file_reference_status" not in (messages[0].metadata or {})


@pytest.mark.parametrize("invalid", ["foreign_owner", "foreign_agent", "relative", "drive_relative", "parent_segment", "encoded_parent", "unc", "file_unc", "preview_unc", "duplicate_domain"])
def test_migrated_reference_cannot_forge_scope_or_normalize_unsafe_paths(tmp_path, invalid):
    from urllib.parse import quote
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    record = artifact(owner, conversation)
    suffix = f"user_workspaces/{owner}/designer/{record.relative_path}"
    reference = "/old-working/" + suffix
    if invalid == "foreign_owner":
        reference = reference.replace(str(owner), str(uuid4()))
    elif invalid == "foreign_agent":
        reference = reference.replace("/designer/", "/other-agent/")
    elif invalid == "relative":
        reference = suffix
    elif invalid == "drive_relative":
        reference = "C:" + suffix
    elif invalid == "parent_segment":
        reference = reference.replace("/.registered/archive/", "/.registered/archive/../archive/")
    elif invalid == "encoded_parent":
        reference = "file://" + quote(reference, safe="/").replace("/.registered/archive/", "/.registered/archive/%2e%2e/archive/")
    elif invalid == "unc":
        reference = "\\\\server\\share\\" + suffix.replace("/", "\\")
    elif invalid == "file_unc":
        reference = "file://server/share/" + quote(suffix, safe="/")
    elif invalid == "preview_unc":
        reference = "/api/files/preview/" + quote("\\\\server\\share\\" + suffix.replace("/", "\\"), safe="")
    elif invalid == "duplicate_domain":
        reference = "/old-working/user_workspaces/unrelated/" + suffix
    messages = [Message(content=[FileContent(file_url=reference)])]
    normalize_owned_artifact_history(messages, [record], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].file_url == reference
    assert messages[0].metadata["qwenpaw_file_reference_status"][0]["code"] == "artifact_reference_unavailable"


@pytest.mark.parametrize("scope", ["other_user", "other_agent", "other_conversation", "deleted"])
def test_migrated_path_still_requires_matching_live_registry_scope(tmp_path, scope):
    from urllib.parse import quote
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    record = artifact(uuid4() if scope == "other_user" else owner,
        uuid4() if scope == "other_conversation" else conversation,
        agent="other-agent" if scope == "other_agent" else "designer",
        status="deleted" if scope == "deleted" else "active")
    reference = f"file:///C:/old-working/user_workspaces/{owner}/designer/" + quote(record.relative_path, safe="/")
    messages = [Message(content=[FileContent(file_url=reference)])]
    normalize_owned_artifact_history(messages, [record], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].file_url == reference
    assert messages[0].metadata["qwenpaw_file_reference_status"][0]["code"] == "artifact_reference_unavailable"


def test_duplicate_registered_paths_are_reported_without_selecting_a_record(tmp_path):
    from urllib.parse import quote
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    first, second = artifact(owner, conversation), artifact(owner, conversation)
    reference = f"file:///C:/old-working/user_workspaces/{owner}/designer/" + quote(first.relative_path, safe="/")
    messages = [Message(content=[FileContent(file_url=reference)])]
    normalize_owned_artifact_history(messages, [first, second], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].file_url == reference
    assert messages[0].metadata["qwenpaw_file_reference_status"][0]["code"] == "artifact_reference_ambiguous"


def test_migrated_uri_decodes_literal_percent_filename_only_once(tmp_path):
    from urllib.parse import quote
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    name = "literal_%2F_%E9%98%B2.pdf"
    record = artifact(owner, conversation, original_name=name,
        relative_path="artifacts/.registered/archive/" + name)
    reference = f"file:///C:/old-working/user_workspaces/{owner}/designer/" + quote(record.relative_path, safe="/")
    messages = [Message(content=[FileContent(file_url=reference)])]
    normalize_owned_artifact_history(messages, [record], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].file_url == f"/api/console/artifacts/{record.id}/download"
    assert messages[0].content[0].filename == name


@pytest.mark.parametrize("reference", ["/api/attachments/upload-id/download", "/api/console/personal-library/documents/upload-id/download"])
@pytest.mark.parametrize("block_kind", ["file", "tool"])
def test_registered_api_upload_is_not_queried_or_reported_as_a_local_artifact(tmp_path, reference, block_kind):
    from qwenpaw.app.chats.artifact_history import has_artifact_history_references, normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    part = FileContent(file_url=reference) if block_kind == "file" else DataContent(data={"output": [
        {"type": "data", "source": {"type": "url", "url": reference}},
    ]})
    messages = [Message(content=[part])]
    assert not has_artifact_history_references(messages)
    normalize_owned_artifact_history(messages, [], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    if block_kind == "file":
        assert part.file_url == reference
    else:
        assert part.data["output"][0]["source"]["url"] == reference
        assert "artifact_reference_status" not in part.data
    assert "qwenpaw_file_reference_status" not in (messages[0].metadata or {})


@pytest.mark.parametrize("source_kind", ["stable", "migrated"])
def test_media_and_text_conflicting_versions_preserve_facts_and_report_ambiguity(tmp_path, source_kind):
    from copy import deepcopy
    from urllib.parse import quote
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    first = artifact(owner, conversation)
    second = artifact(owner, conversation, relative_path="artifacts/.registered/newer/防水简报.pdf")
    first_url = f"/api/console/artifacts/{first.id}/download"
    second_url = f"/api/console/artifacts/{second.id}/download"
    source_url = first_url if source_kind == "stable" else (
        f"file:///C:/old-working/user_workspaces/{owner}/designer/" + quote(first.relative_path, safe="/"))
    output = [{"type": "data", "source": {"type": "url", "url": source_url, "media_type": "application/pdf"}},
              {"type": "text", "text": f"File sent successfully. Download link: {second_url}"}]
    original = deepcopy(output)
    data = {"name": "send_file_to_user", "output": output}
    original_data = deepcopy(data)
    messages = [Message(content=[DataContent(data=data)])]
    normalize_owned_artifact_history(messages, [first, second], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].data["output"] == original
    assert output == original
    assert data == original_data
    assert messages[0].content[0].data["artifact_reference_status"] == "ambiguous"
    assert messages[0].metadata["qwenpaw_file_reference_status"][0]["code"] == "artifact_reference_ambiguous"


def test_multiple_valid_text_delivery_ids_are_reported_as_ambiguous(tmp_path):
    from copy import deepcopy
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    first, second = artifact(owner, conversation), artifact(owner, conversation)
    output = [{"type": "data", "source": {"type": "url", "url": "file:///old-machine/report.pdf"}},
        {"type": "text", "text": (f"/api/console/artifacts/{first.id}/download "
                                  f"/api/console/artifacts/{second.id}/download")}]
    original = deepcopy(output)
    messages = [Message(content=[DataContent(data={"name": "send_file_to_user", "output": output})])]
    normalize_owned_artifact_history(messages, [first, second], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].data["output"] == original
    assert messages[0].metadata["qwenpaw_file_reference_status"][0]["code"] == "artifact_reference_ambiguous"


@pytest.mark.parametrize("scope", ["missing", "deleted", "foreign_owner", "foreign_agent", "foreign_conversation"])
def test_explicit_media_id_outside_live_scope_cannot_be_replaced_by_text_id(tmp_path, scope):
    from copy import deepcopy
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    selected = artifact(uuid4() if scope == "foreign_owner" else owner,
        uuid4() if scope == "foreign_conversation" else conversation,
        agent="other-agent" if scope == "foreign_agent" else "designer",
        status="deleted" if scope == "deleted" else "active")
    other = artifact(owner, conversation, relative_path="artifacts/.registered/other/防水简报.pdf")
    output = [{"type": "data", "source": {"type": "url", "url": f"/api/console/artifacts/{selected.id}/download"}},
              {"type": "text", "text": f"Download link: /api/console/artifacts/{other.id}/download"}]
    original = deepcopy(output)
    messages = [Message(content=[DataContent(data={"output": output})])]
    normalize_owned_artifact_history(messages, [other] if scope == "missing" else [selected, other],
        owner_user_id=owner, agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].data["output"] == original
    assert messages[0].metadata["qwenpaw_file_reference_status"][0]["code"] == "artifact_reference_ambiguous"


@pytest.mark.parametrize("invalid", ["foreign_owner", "foreign_agent", "unknown_snapshot", "parent_segment", "unc", "relative"])
def test_text_id_does_not_mask_invalid_or_unregistered_managed_source(tmp_path, invalid):
    from urllib.parse import quote
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    record = artifact(owner, conversation)
    suffix = f"user_workspaces/{owner}/designer/{record.relative_path}"
    reference = "file:///old-working/" + quote(suffix, safe="/")
    if invalid == "foreign_owner":
        reference = reference.replace(str(owner), str(uuid4()))
    elif invalid == "foreign_agent":
        reference = reference.replace("/designer/", "/other-agent/")
    elif invalid == "unknown_snapshot":
        reference = reference.replace("/.registered/archive/", "/.registered/missing-version/")
    elif invalid == "parent_segment":
        reference = reference.replace("/.registered/archive/", "/.registered/archive/../archive/")
    elif invalid == "unc":
        reference = "file://server/share/" + quote(suffix, safe="/")
    elif invalid == "relative":
        reference = record.relative_path
    messages = [Message(content=[DataContent(data={"output": [
        {"type": "data", "source": {"type": "url", "url": reference}},
        {"type": "text", "text": f"Download link: /api/console/artifacts/{record.id}/download"},
    ]})])]
    normalize_owned_artifact_history(messages, [record], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].data["output"][0]["source"]["url"] == reference
    assert messages[0].content[0].data["artifact_reference_status"] == "unavailable"
    assert messages[0].metadata["qwenpaw_file_reference_status"][0]["code"] == "artifact_reference_unavailable"


def test_invalid_registry_relative_path_is_not_normalized_into_a_proof(tmp_path):
    from urllib.parse import quote
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    record = artifact(owner, conversation,
        relative_path="artifacts/.registered/other/../archive/防水简报.pdf")
    reference = (f"file:///C:/old-working/user_workspaces/{owner}/designer/"
                 + quote("artifacts/.registered/archive/防水简报.pdf", safe="/"))
    messages = [Message(content=[FileContent(file_url=reference)])]
    normalize_owned_artifact_history(messages, [record], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].file_url == reference
    assert messages[0].metadata["qwenpaw_file_reference_status"][0]["code"] == "artifact_reference_unavailable"


@pytest.mark.parametrize("status", ["ambiguous", "unavailable"])
def test_reference_marker_applies_only_to_its_projected_tool_output(tmp_path, status):
    from copy import deepcopy
    from urllib.parse import quote
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    first = artifact(owner, conversation)
    second = artifact(owner, conversation, relative_path="artifacts/.registered/newer/防水简报.pdf")
    first_url = f"/api/console/artifacts/{first.id}/download"
    second_url = f"/api/console/artifacts/{second.id}/download"
    legacy = f"file:///C:/old-working/user_workspaces/{owner}/designer/" + quote(first.relative_path, safe="/")
    original_data = [
        {"output": [{"type": "data", "source": {"type": "url", "url": legacy}},
                    {"type": "text", "text": "Download link: " + second_url}]},
        {"output": [{"type": "data", "source": {"type": "url", "url": first_url}}]},
    ]
    if status == "unavailable":
        original_data[0] = {"output": [{"type": "data", "source": {
            "type": "url", "url": f"/api/console/artifacts/{uuid4()}/download",
        }}]}
    original = deepcopy(original_data)
    messages = [Message(content=[DataContent(data=item) for item in original_data])]
    normalize_owned_artifact_history(messages, [first, second], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    projected = [part.data for part in messages[0].content]
    assert projected[0]["artifact_reference_status"] == status
    assert projected[0]["output"] == original[0]["output"]
    assert "artifact_reference_status" not in projected[1]
    assert projected[1]["output"][0]["source"]["url"] == first_url
    assert original_data == original


@pytest.mark.parametrize("deleted", [False, True])
def test_missing_or_deleted_delivery_id_has_an_unavailable_output_marker(tmp_path, deleted):
    from copy import deepcopy
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    record = artifact(owner, conversation, status="deleted" if deleted else "active")
    original_data = {"output": [
        {"type": "data", "source": {"type": "url", "url": f"/api/console/artifacts/{record.id}/download"}},
        {"type": "text", "text": f"Download link: /api/console/artifacts/{record.id}/download"},
    ]}
    original = deepcopy(original_data)
    messages = [Message(content=[DataContent(data=original_data)])]
    normalize_owned_artifact_history(messages, [record] if deleted else [], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].data["output"] == original["output"]
    assert messages[0].content[0].data["artifact_reference_status"] == "unavailable"
    assert original_data == original


def test_ambiguity_takes_priority_over_other_unavailable_output_references(tmp_path):
    from urllib.parse import quote
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    first, second = artifact(owner, conversation), artifact(owner, conversation)
    legacy = f"file:///C:/old-working/user_workspaces/{owner}/designer/" + quote(first.relative_path, safe="/")
    messages = [Message(content=[DataContent(data={"output": [
        {"type": "data", "source": {"type": "url", "url": f"/api/console/artifacts/{uuid4()}/download"}},
        {"type": "data", "source": {"type": "url", "url": legacy}},
    ]})])]
    normalize_owned_artifact_history(messages, [first, second], owner_user_id=owner,
        agent_key="designer", conversation_id=conversation, working_dir=tmp_path)
    assert messages[0].content[0].data["artifact_reference_status"] == "ambiguous"


def test_valid_uploaded_attachment_output_does_not_get_an_artifact_status(tmp_path):
    from copy import deepcopy
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history

    owner, conversation = uuid4(), uuid4()
    source = tmp_path / "media" / "上传附件.pdf"
    original_data = {"output": [{"type": "data", "source": {"type": "url", "url": source.as_uri()}}]}
    original = deepcopy(original_data)
    messages = [Message(content=[DataContent(data=original_data)])]
    normalize_owned_artifact_history(messages, [], owner_user_id=owner, agent_key="designer",
        conversation_id=conversation, working_dir=tmp_path,
        attachments=[SimpleNamespace(lifecycle="temporary", storage_key=str(source))])
    assert messages[0].content[0].data == original
    assert "artifact_reference_status" not in messages[0].content[0].data
    assert "qwenpaw_file_reference_status" not in (messages[0].metadata or {})


@pytest.mark.asyncio
@pytest.mark.parametrize("access_kind", ["owner", "readonly_owner", "viewer"])
async def test_history_endpoint_only_uses_current_conversation_owners_artifact_registry(monkeypatch, access_kind):
    from unittest.mock import AsyncMock
    from qwenpaw.app.chats import api
    from qwenpaw.app.chats.models import ChatSpec

    owner, conversation = uuid4(), uuid4()
    actor = uuid4() if access_kind == "viewer" else owner
    registered = artifact(owner, conversation)
    old_url = f"https://old-host.invalid/api/console/artifacts/{registered.id}/download?token=expired"
    messages = [Message(content=[FileContent(file_url=old_url), AudioContent(data=old_url)])]
    access = SimpleNamespace(conversation=SimpleNamespace(owner_user_id=owner),
        read_only=access_kind != "owner", access_role="viewer" if access_kind == "viewer" else "owner",
        shared_by_username=None)
    chat = ChatSpec(id=str(conversation), session_id=str(conversation), user_id=str(owner), channel="console", name="history")
    conversation_repo = SimpleNamespace(
        list_attachments=AsyncMock(return_value=[]),
        knowledge_dependencies_are_authorized=AsyncMock(return_value=True),
    )
    conversation_repo.with_user = lambda user_id: conversation_repo
    artifact_repo = SimpleNamespace(list_active=AsyncMock(return_value=[registered]))
    constructor = lambda **kwargs: artifact_repo
    monkeypatch.setattr(api, "is_multi_user_enabled", lambda: True)
    monkeypatch.setattr(api, "get_actor", lambda request: SimpleNamespace(user_id=actor))
    monkeypatch.setattr(api, "load_cutover_policy", lambda: SimpleNamespace(read_uses_postgres=lambda _: True))
    monkeypatch.setattr(api, "_require_readable_chat", AsyncMock(return_value=(chat, access)))
    monkeypatch.setattr(api, "_load_postgres_history_messages", AsyncMock(return_value=messages))
    monkeypatch.setattr("qwenpaw.identity.runtime.get_identity_schema", lambda: "test")
    monkeypatch.setattr("qwenpaw.artifacts.repository.PostgresArtifactRepository", constructor)
    result = await api.get_chat(str(conversation), SimpleNamespace(),
        mgr=SimpleNamespace(conversation_repository=conversation_repo), session=None,
        workspace=SimpleNamespace(agent_id="designer", task_tracker=SimpleNamespace(get_status=AsyncMock(return_value="idle"))),
        page_size=None, before_sequence=None)
    if access_kind == "viewer":
        artifact_repo.list_active.assert_not_awaited()
        conversation_repo.list_attachments.assert_not_awaited()
    else:
        artifact_repo.list_active.assert_awaited_once_with(owner_user_id=owner, agent_id=agent_database_id("designer"))
        assert result.messages[0].content[0].file_url == f"/api/console/artifacts/{registered.id}/download"
        assert result.messages[0].content[1].data == f"/api/console/artifacts/{registered.id}/download"


@pytest.mark.asyncio
async def test_artifact_registry_failure_keeps_the_owners_conversation_readable(monkeypatch):
    from unittest.mock import AsyncMock
    from qwenpaw.app.chats import api

    owner, conversation = uuid4(), uuid4()
    messages = [Message(content=[TextContent(text="原来的对话内容"), FileContent(file_url=f"/api/console/artifacts/{uuid4()}/download")])]
    repository = SimpleNamespace(list_active=AsyncMock(side_effect=RuntimeError("registry unavailable")))
    monkeypatch.setattr("qwenpaw.artifacts.repository.PostgresArtifactRepository", lambda **kwargs: repository)
    monkeypatch.setattr("qwenpaw.identity.runtime.get_identity_schema", lambda: "test")
    await api._protect_owned_history_artifact_urls(messages, user_id=owner, agent_key="designer", conversation_id=conversation)
    assert messages[0].content[0].text == "原来的对话内容"
    assert messages[0].metadata["qwenpaw_file_reference_status"][0]["code"] == "artifact_reference_lookup_unavailable"
