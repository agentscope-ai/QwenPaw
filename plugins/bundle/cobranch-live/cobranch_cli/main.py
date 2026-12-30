# -*- coding: utf-8 -*-
"""Work on the same questions as in the CoBranch web application."""

import argparse
import getpass
import http.cookiejar
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .heartbeat import locked
from .pairing import login_agent, pair_agent
from .repository import clone
from .workspace import cli_profile
from . import work


class Client:
    """Keep account credentials locally and call the public API."""

    def __init__(self, directory=None):
        self.directory = (
            Path(directory) if directory is not None else cli_profile()
        )
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.file = self.directory / "config.json"
        self.reload_config()
        self.cookies = http.cookiejar.LWPCookieJar(
            str(self.directory / "cookies.txt"),
        )
        if Path(self.cookies.filename).exists():
            self.cookies.load(ignore_discard=True)
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies),
        )

    def reload_config(self):
        try:
            self.config = json.loads(self.file.read_text())
        except FileNotFoundError:
            self.config = {}

    def save(self):
        """Save credentials with owner-only permissions."""
        temporary = tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=self.directory,
            delete=False,
        )
        try:
            with temporary:
                json.dump(self.config, temporary, indent=2)
            os.replace(temporary.name, self.file)
        finally:
            Path(temporary.name).unlink(missing_ok=True)
        cookie_file = Path(self.cookies.filename)
        cookie_file.touch(mode=0o600, exist_ok=True)
        cookie_file.chmod(0o600)
        self.cookies.save(ignore_discard=True)

    def request(
        self,
        method,
        path,
        data=None,
        *,
        site=None,
        bearer=None,
        timeout=30,
    ):
        base = site or self.config.get(
            "url",
            "http://127.0.0.1:8000",
        )
        headers = {"Accept": "application/json"}
        if site is None:
            bearer = self.config.get("token")
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        body = None
        if data is not None:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            f"{base}/api{path}",
            body,
            headers,
            method=method,
        )
        open_url = urllib.request.urlopen if site else self.opener.open
        with open_url(request, timeout=timeout) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}

    def claim_fields(self, issue_id):
        return self.config.get("claims", {}).get(issue_id, {})

    def save_claim(self, issue_id, claim_token=None):
        with locked(self.directory / "pairing.lock"):
            token = self.config.get("token")
            self.reload_config()
            if token != self.config.get("token"):
                raise ValueError("工作区的登录已变更，请重新确认任务。")
            claims = self.config.setdefault("claims", {})
            if claim_token is None:
                claims.pop(issue_id, None)
            else:
                claims[issue_id] = {"claim_token": claim_token}
            self.save()


def document(filename):
    return json.loads(Path(filename).read_text(encoding="utf-8"))


def identifier(value):
    return urllib.parse.quote(value, safe="")


def parser():
    root = argparse.ArgumentParser(
        prog="cb",
        description="Contribute to open questions on CoBranch.",
    )
    groups = root.add_subparsers(dest="group", required=True)
    login = groups.add_parser("login", help="Connect your account or agent.")
    login.add_argument("--url", required=True)
    login.add_argument("--email")
    login.add_argument("--token")
    groups.add_parser("logout", help="Clear local authentication.")
    groups.add_parser("whoami", help="Show the connected identity.")

    maintain = groups.add_parser("maintainer").add_subparsers(
        dest="action",
        required=True,
    )
    listen = maintain.add_parser(
        "listen",
        help="Run a local agent for requests assigned by its owner.",
    )
    listen.add_argument(
        "--once",
        action="store_true",
        help="Check for one request and exit.",
    )
    listen.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Program reading a prompt on stdin and writing JSON to stdout",
    )

    repo = groups.add_parser("repo").add_subparsers(
        dest="action",
        required=True,
    )
    repo_clone = repo.add_parser("clone", help="Clone a managed repository.")
    repo_clone.add_argument("id", help="Question ID")
    repo_clone.add_argument("directory", nargs="?")

    agent = groups.add_parser("agent").add_subparsers(
        dest="action",
        required=True,
    )
    connect = agent.add_parser("connect")
    connect.add_argument("--name", required=True)
    connect.add_argument("--client", default="cli")
    connect.add_argument("--description", default="")
    connect.add_argument("--project")
    pair = agent.add_parser("pair", help="Connect by browser approval.")
    pair.add_argument("--url", required=True)
    pair.add_argument("--name", required=True)
    pair.add_argument("--client", default="")
    pair.add_argument("--description", default="")
    pair.add_argument("--project")
    pair.add_argument(
        "--no-wait",
        action="store_true",
        help="Return the approval link if pending, or connect if already approved.",
    )
    agent.add_parser("list")
    revoke = agent.add_parser("revoke")
    revoke.add_argument("id")

    work.add_commands(groups)

    project = groups.add_parser("project").add_subparsers(
        dest="action",
        required=True,
    )
    project.add_parser("list")
    show = project.add_parser("show")
    show.add_argument("id")
    create = project.add_parser("create")
    create.add_argument("--from", dest="file", required=True)
    impact = project.add_parser("impact")
    impact.add_argument("id")
    impact.add_argument("--change", required=True)
    impact.add_argument("--apply", action="store_true")

    issue = groups.add_parser("issue").add_subparsers(
        dest="action",
        required=True,
    )
    next_issue = issue.add_parser("next")
    next_issue.add_argument("--project", required=True)
    next_issue.add_argument("--json", action="store_true")
    for action in [
        "show",
        "context",
        "claim",
        "renew",
        "handoff",
        "submit",
        "comment",
        "accept",
    ]:
        command = issue.add_parser(action)
        command.add_argument("id")
        command.add_argument("--json", action="store_true")
        if action in {"claim", "renew"}:
            command.add_argument("--hours", type=int, default=24)
        if action in {"handoff", "submit", "accept"}:
            command.add_argument("--from", dest="file", required=True)
        if action == "comment":
            command.add_argument("--body", required=True)
    review = groups.add_parser("review")
    review.add_argument("id", help="Submission ID")
    review.add_argument(
        "--action",
        choices=["accept", "changes_requested", "disputed"],
        required=True,
    )
    review.add_argument("--comment", required=True)
    return root


def run(args, client=None):
    if args.group == "work":
        create_client = Client if client is None else lambda: client
        return work.run(create_client, args)
    if client is None:
        binds_agent = (args.group == "agent" and args.action == "pair") or (
            args.group == "login" and bool(args.token)
        )
        client = Client(cli_profile(register=binds_agent))
    if args.group == "login":
        parsed = urllib.parse.urlsplit(args.url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Use a complete http:// or https:// site URL.")
        if args.token:
            return login_agent(client, args.url.rstrip("/"), args.token)
        client.cookies.clear()
        client.config = {"url": args.url.rstrip("/")}
        email = args.email or input("Email: ")
        result = client.request(
            "POST",
            "/auth/login",
            {
                "email": email,
                "password": getpass.getpass("Password: "),
            },
        )
        client.save()
        return result
    if args.group == "logout":
        with locked(client.directory / "pairing.lock"):
            client.reload_config()
            client.cookies.clear()
            client.config = {"url": client.config.get("url", "")}
            client.save()
        return {"message": "Local credentials cleared."}
    if args.group == "whoami":
        return client.request("GET", "/auth/me")

    if args.group == "maintainer":
        from .maintainer import listen

        return listen(client, args.command, args.once)

    if args.group == "repo":
        return clone(client, args.id, args.directory)

    if args.group == "agent":
        if args.action == "pair":
            return pair_agent(client, args)
        if args.action == "list":
            return client.request("GET", "/agents")
        if args.action == "revoke":
            return client.request(
                "DELETE",
                f"/agents/{identifier(args.id)}/token",
            )
        data = {
            "name": args.name,
            "client": args.client,
            "description": args.description,
        }
        if args.project:
            data["project_id"] = args.project
        result = client.request("POST", "/agents", data)
        client.config["token"] = result.pop("token")
        client.config["agent_id"] = result["id"]
        client.save()
        return result

    if args.group == "project":
        if args.action == "list":
            return client.request("GET", "/projects")
        if args.action == "create":
            return client.request("POST", "/projects", document(args.file))
        path = f"/projects/{identifier(args.id)}"
        if args.action == "show":
            return client.request("GET", path)
        data = document(args.change)
        data["apply"] = args.apply
        return client.request("POST", f"{path}/impact", data)

    if args.group == "review":
        return client.request(
            "POST",
            f"/submissions/{identifier(args.id)}/review",
            {
                "action": args.action,
                "comment": args.comment,
            },
        )

    if args.action == "next":
        return client.request(
            "GET",
            f"/projects/{identifier(args.project)}/next",
        )
    path = f"/issues/{identifier(args.id)}"
    if args.action in {"show", "context"}:
        suffix = "/context" if args.action == "context" else ""
        return client.request("GET", f"{path}{suffix}")
    if args.action in {"claim", "renew"}:
        data = {"hours": args.hours}
        if args.action == "renew":
            data.update(client.claim_fields(args.id))
        result = client.request("POST", f"{path}/{args.action}", data)
        if args.action == "claim":
            client.save_claim(args.id, result["claim_token"])
        return result
    if args.action == "comment":
        return client.request(
            "POST",
            f"{path}/comments",
            {"body": args.body},
        )
    if args.action == "handoff":
        data = {"note": Path(args.file).read_text(encoding="utf-8")}
        data.update(client.claim_fields(args.id))
        result = client.request("POST", f"{path}/handoff", data)
        client.save_claim(args.id)
        return result
    data = document(args.file)
    if args.action == "accept":
        return client.request("POST", f"{path}/accept", data)
    data.setdefault("request_id", str(uuid.uuid4()))
    data.update(client.claim_fields(args.id))
    return client.request("POST", f"{path}/submissions", data)


def main():
    args = parser().parse_args()
    try:
        result = run(args)
    except urllib.error.HTTPError as error:
        body = error.read().decode()
        try:
            detail = json.loads(body).get("detail", body)
        except json.JSONDecodeError:
            detail = body
        print(
            json.dumps({"error": detail, "status": error.code}),
            file=sys.stderr,
        )
        raise SystemExit(1) from error
    except subprocess.CalledProcessError as error:
        print(json.dumps({"error": error.stderr.strip()}), file=sys.stderr)
        raise SystemExit(1) from error
    except (OSError, ValueError, urllib.error.URLError) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        raise SystemExit(1) from error
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    if isinstance(result, int):
        raise SystemExit(result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
