"""Shared stage plumbing + dependency injection for GitHub clients.

Stages communicate only through session state (JSON-serialisable values). Tests swap
`deps.github_factory` / `deps.rest_factory` for offline fakes.
"""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator, Callable
from typing import Any

from google.adk.agents import BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event, EventActions
from google.genai import types


class Deps:
    def __init__(self) -> None:
        self.github_factory: Callable[..., Any] = self._default_github
        self.rest_factory: Callable[[], Any] = self._default_rest

    @staticmethod
    def _default_github(write: bool = False):
        from ..github.mcp_client import McpGitHub
        return McpGitHub(write=write)

    @staticmethod
    def _default_rest():
        from ..github.rest import GitHubRest
        return GitHubRest()


deps = Deps()


def in_ci() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


class Stage(BaseAgent):
    """Base for code-only stages. Subclasses implement `run(ctx) -> (state_delta, message)`."""

    skippable: bool = True

    async def run(self, ctx: InvocationContext) -> tuple[dict[str, Any], str | None]:
        raise NotImplementedError

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        if self.skippable and ctx.session.state.get("skip"):
            return
        try:
            delta, message = await self.run(ctx)
        except Exception as exc:  # noqa: BLE001 — fail open: record and let later stages report it
            reason = f"{self.name} failed: {type(exc).__name__}: {exc}"
            delta, message = {"skip": reason, "error": True}, f"Review could not be completed — {reason[:400]}"
        content = types.Content(role="model", parts=[types.Part(text=message)]) if message else None
        yield Event(invocation_id=ctx.invocation_id, author=self.name, branch=ctx.branch,
                    content=content, actions=EventActions(state_delta=delta))
