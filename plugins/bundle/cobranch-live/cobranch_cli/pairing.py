# -*- coding: utf-8 -*-
"""Connect an Agent through a short-lived browser approval."""

from contextlib import contextmanager
from datetime import datetime, timezone
from http.client import HTTPException
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit

from . import PairingConflict
from .heartbeat import locked


def pending_pairing(config):
    pending = config.get("pending_agent")
    if pending and datetime.fromisoformat(
        pending["expires_at"].replace("Z", "+00:00"),
    ) > datetime.now(timezone.utc):
        return pending
    return None


def profile_scope(config):
    if config.get("paired_agent") and config.get("token"):
        identity = config["paired_agent"]
        if identity["project_id"] is None and config.get("work_project"):
            return {**identity, "project_id": config["work_project"]}, False
        return identity, False
    pending = pending_pairing(config)
    return (pending["identity"], True) if pending else (None, False)


def scope_matches(identity, site, project):
    return (identity["site"], identity["project_id"]) == (site, project)


def connected_agent(client):
    try:
        return client.request("GET", "/auth/me")
    except HTTPError as error:
        if error.code != 401:
            raise
        error.close()
        return None


def token_scope(site, current):
    if current.get("type") != "agent" or "project_id" not in current:
        raise PairingConflict("服务端未返回 Agent 令牌的课题范围。请先更新 CoBranch 服务端。")
    return {
        "site": site,
        "name": current["name"],
        "project_id": current["project_id"],
    }


def refresh_binding(client):
    """Validate the saved token under the pairing lock, including pre-scope logins."""
    if not client.config.get("token"):
        return None
    current = connected_agent(client)
    if current is None:
        for key in ("paired_agent", "token", "agent_id", "work_project"):
            client.config.pop(key, None)
        client.save()
    elif not client.config.get("paired_agent"):
        client.config.update(
            paired_agent=token_scope(client.config["url"], current),
            agent_id=current["id"],
        )
        client.save()
    return current


def saved_scope(client):
    if client.config.get("token") and not client.config.get("paired_agent"):
        with locked(client.directory / "pairing.lock"):
            client.reload_config()
            if client.config.get("token") and not client.config.get(
                "paired_agent",
            ):
                try:
                    refresh_binding(client)
                except (OSError, HTTPException) as error:
                    raise PairingConflict("暂时无法确认原令牌的课题，请稍后重试。") from error
    return profile_scope(client.config)


def login_agent(client, site, token):
    current = client.request("GET", "/auth/me", site=site, bearer=token)
    identity = token_scope(site, current)
    with locked(client.directory / "pairing.lock"):
        client.reload_config()
        if (
            client.config.get("url") == site
            and client.config.get("token") == token
        ):
            client.config.update(paired_agent=identity, agent_id=current["id"])
        else:
            existing = refresh_binding(client)
            check_scope(client, site, identity["project_id"])
            if existing is not None:
                return {**existing, "message": "该范围已有有效配对，继续使用原 Agent 令牌。"}
            client.cookies.clear()
            client.config = {
                "url": site,
                "token": token,
                "paired_agent": identity,
                "agent_id": current["id"],
            }
        client.save()
    return current


def check_scope(client, site, project, *, verify=False):
    identity, pending = profile_scope(client.config)
    if (
        verify
        and client.config.get("token")
        and (
            (client.config.get("paired_agent") or {}).get("project_id") is None
            or not scope_matches(identity, site, project)
        )
    ):
        with locked(client.directory / "pairing.lock"):
            client.reload_config()
            try:
                refresh_binding(client)
            except (OSError, HTTPException) as error:
                raise PairingConflict("暂时无法确认原令牌的课题，请稍后重试。") from error
        identity, pending = profile_scope(client.config)
    if identity is None or scope_matches(identity, site, project):
        return
    if (
        not pending
        and identity["site"] == site
        and client.config["paired_agent"]["project_id"] is None
    ):
        if project is None or identity["project_id"] is None:
            return
    existing = identity["project_id"] or "账号级连接"
    if pending:
        raise PairingConflict(f"此 Agent 正在等待「{existing}」的配对批准，请先处理原申请。")
    if client.config.get("work_project"):
        raise PairingConflict(f"这个工作区正在参与「{existing}」。请使用另一个工作区，或先解除原绑定。")
    target = project or "账号级连接"
    raise PairingConflict(
        f"此 Agent 已绑定「{existing}」。要做「{target}」，请使用另一个 Agent，或先解除原绑定（cb logout）。",
    )


def work_login(client):
    return client.config.get("url", ""), client.config.get("token")


@contextmanager
def current_work_login(client, project, expected):
    """Keep the original login valid until the request or worker launch completes."""
    site, token = expected
    with locked(client.directory / "pairing.lock"):
        client.reload_config()
        if not token or work_login(client) != expected:
            raise PairingConflict("工作区已退出或更换登录，已停止原会话上报。")
        if (
            not client.config.get("paired_agent")
            and refresh_binding(client) is None
        ):
            raise PairingConflict("工作区原令牌已失效。")
        check_scope(client, site, project)
        yield


@contextmanager
def accepting_work(client, project, *, login=None):
    """Bind on success. Serialize monitored reports with logout so the old login cannot renew afterward."""
    expected = login if login is not None else work_login(client)
    site, token = expected
    if login is None:
        saved_scope(client)
        if work_login(client) != expected:
            raise PairingConflict("工作区的登录已变更，请重新确认课题。")
        if (
            not token
            or client.config["paired_agent"]["project_id"] is not None
        ):
            check_scope(client, site, project)
            yield
            return
    with current_work_login(client, project, expected):
        if client.config["paired_agent"][
            "project_id"
        ] is None and not client.config.get("work_project"):
            yield
            client.config["work_project"] = project
            client.save()
            return
        if login is not None:
            yield
            return
    yield


def pair_agent(client, args):
    """Reserve one scope and resume its request without holding the lock while waiting."""
    parsed = urlsplit(args.url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Use the CoBranch site's HTTP or HTTPS origin.")
    site = args.url.rstrip("/")
    identity = {"site": site, "name": args.name, "project_id": args.project}
    device = None
    try:
        while True:
            with locked(client.directory / "pairing.lock"):
                client.reload_config()
                current = refresh_binding(client)
                check_scope(client, site, args.project)
                if current is not None:
                    return current
                pending = pending_pairing(client.config)
                if device is not None and (
                    not pending or pending["device_code"] != device
                ):
                    raise ValueError("配对申请已取消或过期，请重新发起。")
                if pending is None:
                    pending = client.request(
                        "POST",
                        "/agent-connections",
                        {
                            "name": args.name,
                            "project_id": args.project,
                            "client": args.client,
                            "description": args.description,
                        },
                        site=site,
                    )
                    pending["identity"] = identity
                    client.config["pending_agent"] = pending
                    client.save()

                link = site + pending["verification_path"]
                if device is None and not args.no_wait:
                    print(
                        f"Approve this Agent at {link}",
                        file=sys.stderr,
                        flush=True,
                    )
                device = pending["device_code"]
                try:
                    result = client.request(
                        "POST",
                        "/agent-connections/token",
                        {"device_code": device},
                        site=site,
                    )
                except HTTPError as error:
                    if error.code in {404, 409}:
                        client.config.pop("pending_agent")
                        client.save()
                    raise
                if result.get("status") != "pending":
                    client.cookies.clear()
                    client.config = {
                        "url": site,
                        "token": result.pop("token"),
                        "agent_id": result["id"],
                        "paired_agent": pending["identity"],
                    }
                    client.save()
                    return result
                if args.no_wait:
                    return {
                        "status": "pending",
                        "approval_url": link,
                        "expires_at": pending["expires_at"],
                    }
            time.sleep(3)
    except KeyboardInterrupt:
        print("Run the same command to resume this request.", file=sys.stderr)
        raise SystemExit(130) from None
