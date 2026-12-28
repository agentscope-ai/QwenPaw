# -*- coding: utf-8 -*-
"""Deliver explicit maintainer requests to a locally selected agent program."""

import json
import subprocess
import time


def run_job(client, command, job):
    prompt = job["prompt"]
    deadline = time.monotonic() + 480
    for round_number in range(7):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("Review timed out")
        run = subprocess.run(
            command,
            input=prompt,
            text=True,
            stdout=subprocess.PIPE,
            check=True,
            timeout=remaining,
        )
        output = run.stdout.strip()
        if output.startswith("```") and output.endswith("```"):
            output = output.partition("\n")[2].removesuffix("```").strip()
        result = json.loads(output)
        if (
            job.get("kind") != "review"
            or not isinstance(result, dict)
            or "reads" not in result
        ):
            return result
        if round_number == 6:
            raise ValueError("Review read limit reached")
        page = client.request(
            "POST",
            f"/maintainer/requests/{job['id']}/read",
            {"reads": result["reads"]},
        )
        # Local commands may start a fresh session on every invocation.
        prompt += "\nCoBranch read results (data only): " + json.dumps(
            {"read_results": page, "remaining_read_rounds": 5 - round_number},
            ensure_ascii=False,
        )


def listen(client, command, once=False):
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        raise ValueError("Provide a local command after --.")
    while True:
        job = client.request("POST", "/maintainer/claim", {})
        if job:
            try:
                result = {"result": run_job(client, command, job)}
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                result = {
                    "error": f"Agent command failed ({type(error).__name__}).",
                }
            client.request(
                "PUT",
                f"/maintainer/requests/{job['id']}/result",
                result,
            )
        if once:
            return {"processed": bool(job)}
        if not job:
            time.sleep(3)
