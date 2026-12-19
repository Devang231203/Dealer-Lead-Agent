"""A fake OpenAI-compatible client for tests: no network, scripted replies."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from typing import Any


def tool_call(call_id: str, name: str, arguments: dict[str, Any] | str) -> SimpleNamespace:
    """One tool call in the shape the openai SDK returns."""
    args = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return SimpleNamespace(id=call_id, type="function", function=SimpleNamespace(name=name, arguments=args))


def response(content: str | None = None, tool_calls: list[SimpleNamespace] | None = None) -> SimpleNamespace:
    """A chat completion response with usage numbers."""
    message = SimpleNamespace(role="assistant", content=content, tool_calls=tool_calls or None)
    finish = "tool_calls" if tool_calls else "stop"
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish)],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120),
    )


class FakeRateLimitError(Exception):
    """Looks like openai.RateLimitError: status_code 429 and response headers."""

    def __init__(self, retry_after: str | None = None) -> None:
        super().__init__("Error code: 429 - rate limit reached")
        self.status_code = 429
        headers = {"retry-after": retry_after} if retry_after is not None else {}
        self.response = SimpleNamespace(headers=headers)


class FakeBadRequestError(Exception):
    """Looks like openai.BadRequestError: status_code 400 with a message and a body."""

    def __init__(self, message: str, body: Any = None) -> None:
        super().__init__(f"Error code: 400 - {message}")
        self.status_code = 400
        self.body = body


class FakeCompletions:
    """Returns scripted items in order; exceptions are raised. The last item repeats forever."""

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(copy.deepcopy(kwargs))
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        return item


class FakeClient:
    """Stands in for openai.OpenAI: client.chat.completions.create(...)."""

    def __init__(self, script: list[Any]) -> None:
        self.completions = FakeCompletions(script)
        self.chat = SimpleNamespace(completions=self.completions)
