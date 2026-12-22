# -*- coding: utf-8 -*-
"""One helper and independently approved windows for the current Chat turn."""

from dataclasses import dataclass, field

from .approval import approve_window
from .client import Client

WINDOW_ACTIONS = frozenset(
    {"list_apps", "list_windows", "launch", "attach", "switch", "detach"},
)


@dataclass
class Turn:
    client: Client = field(default_factory=Client)
    started: bool = False
    busy: bool = False
    active: str | None = None
    terminal: bool = False
    grants: dict[int, tuple[str, dict]] = field(default_factory=dict)

    async def windows(self, action: str, params: dict) -> dict:
        if not self.started:
            await self.client.start()
            self.started = True
        previous = self.active
        if action in ("launch", "attach"):
            result = await self.attach(**params)
        else:
            result = await self.client.request(action, **params)
        self.active = result.setdefault("active_target", self.active)
        if grant := result.get("detached"):
            self.forget(grant)
        if action == "switch" and result.get("error") in {
            "target_changed",
            "window_not_found",
        }:
            self.forget(params["target"])
        if previous != self.active and result.get("error") and previous:
            self.forget(previous)
        candidate = result.get("window")
        if candidate and self.active:
            self.grants[candidate["id"]] = self.active, candidate
        return result

    def forget(self, target: str) -> None:
        key = next(
            (
                key
                for key, (grant, _) in self.grants.items()
                if grant == target
            ),
            None,
        )
        if key is not None:
            del self.grants[key]

    async def attach(
        self,
        app: str,
        title: str | None = None,
        window: int | None = None,
        open: str | None = None,
    ) -> dict:
        if open:
            prepared = await self.client.request(
                "prepare_open",
                app=app,
                kind=open,
            )
            if prepared.get("error"):
                return prepared
            if "candidates" not in prepared:
                if not await approve_window(prepared) or self.client.closed:
                    return {"error": "window_access_denied"}
                prepared = await self.client.request("open_and_bind")
            if (
                prepared.get("error")
                or prepared.get("window")
                or not prepared.get("candidates")
            ):
                return prepared
            if len(prepared["candidates"]) != 1:
                return {**prepared, "error": "ambiguous_window"}

        resolved = await self.client.request("resolve", app=app, title=title)
        if resolved.get("error"):
            return resolved
        candidates = resolved["candidates"]
        matches = (
            candidates
            if window is None
            else [c for c in candidates if c["id"] == window]
        )
        if len(matches) != 1:
            return {
                "error": "ambiguous_window"
                if len(matches) > 1
                else "window_not_found",
                "candidates": candidates[:20],
            }
        candidate = matches[0]
        if current := self.grants.get(candidate["id"]):
            grant, approved = current
            if candidate.get("bundle") == approved.get("bundle"):
                outcome = await self.client.request("switch", target=grant)
                if outcome.get("error") not in {
                    "target_changed",
                    "window_not_found",
                }:
                    return outcome
                self.active = outcome.get("active_target", self.active)
            self.forget(grant)
        if not await approve_window(candidate) or self.client.closed:
            return {"error": "window_access_denied"}
        return await self.client.request("bind", window=candidate["id"])
