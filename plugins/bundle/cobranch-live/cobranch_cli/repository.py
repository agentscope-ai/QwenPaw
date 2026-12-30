# -*- coding: utf-8 -*-
"""Clone managed repositories with a dedicated SSH identity."""

import hashlib
from pathlib import Path
import shlex
import subprocess
import urllib.parse


def clone(client, project_id, directory):
    """Register a local public key and persist native Git SSH access."""
    identity = client.request("GET", "/auth/me")
    namespace = "\0".join(
        [
            client.config["url"],
            identity["id"],
            project_id,
        ],
    )
    key_id = hashlib.sha256(namespace.encode()).hexdigest()[:24]
    credentials = client.directory.resolve() / "git" / key_id
    credentials.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_key = credentials / "id_ed25519"
    public_key = private_key.with_suffix(".pub")
    known_hosts = credentials / "known_hosts"
    if not private_key.exists():
        subprocess.run(
            [
                "ssh-keygen",
                "-q",
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                "CoBranch",
                "-f",
                str(private_key),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        private_key.chmod(0o600)

    project = urllib.parse.quote(project_id, safe="")
    access = client.request(
        "PUT",
        f"/projects/{project}/git-key",
        {
            "public_key": public_key.read_text(encoding="utf-8").strip(),
        },
    )
    known_hosts.write_text(access["known_host"] + "\n", encoding="utf-8")
    host_file = known_hosts.as_posix().replace('"', '\\"')
    ssh_command = shlex.join(
        [
            "ssh",
            "-i",
            private_key.as_posix(),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            'UserKnownHostsFile="' + host_file + '"',
            "-o",
            "StrictHostKeyChecking=yes",
        ],
    )
    destination = Path(directory or project_id).resolve()
    subprocess.run(
        [
            "git",
            "clone",
            "--config",
            "core.sshCommand=" + ssh_command,
            "--",
            access["git_ssh_url"],
            str(destination),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return {
        "directory": str(destination),
        "git_ssh_url": access["git_ssh_url"],
    }
