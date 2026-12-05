"""An MCP session confined to the resources authorized for one review."""

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import timedelta

from mcp import ClientSession, types
from mcp.server import Server
from mcp.shared.memory import create_connected_server_and_client_session
from pydantic import ValidationError

from kf_oj.contracts.agent_settings import BuiltinMcpPolicy
from kf_oj.contracts.learning_model import ReviewResourceName
from kf_oj.contracts.review_tools import ReviewResources, ReviewTool

_MAX_RESULT_BYTES = 16 * 1024
_DESCRIPTIONS: dict[ReviewResourceName, str] = {
    "problem": "Read the public statement for the exact problem version under review.",
    "evaluations": (
        "Read aggregate submission verdict counts and the selected evaluation's coarse category. "
        "The counts describe submissions, not test cases. A missing category is inconclusive."
    ),
    "code": "Read code-change and compiler evidence summaries for the selected submission.",
    "batch_diagnostics": (
        "Read the registered batch diagnostics available for this submission and the confirmed "
        "outcomes from this conversation. This tool never queues or executes anything."
    ),
    "recent_practice": (
        "Read the authenticated learner's authorized recent practice overview. Use only when "
        "the current question needs this evidence and allows its use."
    ),
    "latest_submissions": (
        "Read the authenticated learner's latest submissions and current results. When the "
        "problem version is omitted, use the current page's problem, or all problems if none."
    ),
    "submission_detail": (
        "Read one owned submission's source, current verdict, and compiler/runtime feedback. "
        "Use an exact submission ID from page_context or latest_submissions."
    ),
    "problem_detail": (
        "Read a public problem version's full statement, time, memory and I/O limits. "
        "Omit the ID to use the current page's problem."
    ),
    "problem_samples": (
        "Read only the published sample inputs and outputs. "
        "Omit the ID to use the current page's problem."
    ),
    "problem_note": (
        "Read the authenticated learner's personal note for a public problem version. "
        "Omit the ID to use the current page's problem."
    ),
    "training_progress": (
        "Read the learner's progress and remaining problems in an owned training plan. "
        "Omit the ID to use the current plan, or the learner's latest plan if none."
    ),
}


def _json(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def bounded_output(text: str, limit: int = _MAX_RESULT_BYTES) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    # Budget the escaped JSON itself, including UTF-8 and escaped control characters.
    lower, upper = 0, limit // 2
    while lower < upper:
        size = (lower + upper + 1) // 2
        preview = _json(
            {
                "truncated": True,
                "head": raw[:size].decode("utf-8", "ignore"),
                "tail": raw[-size:].decode("utf-8", "ignore"),
            }
        )
        if len(preview.encode("utf-8")) <= limit:
            lower = size
        else:
            upper = size - 1
    return _json(
        {
            "truncated": True,
            "head": raw[:lower].decode("utf-8", "ignore"),
            "tail": raw[len(raw) - lower :].decode("utf-8", "ignore"),
        }
    )


def _result(text: str, *, error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structuredContent=json.loads(text) if error else None,
        isError=error,
    )


def error_output(status: str) -> str:
    return _json({"status": status})


@asynccontextmanager
async def review_session(
    resources: ReviewResources,
    policies: Mapping[ReviewResourceName, BuiltinMcpPolicy] | None = None,
) -> AsyncIterator[ClientSession]:
    resources = {
        name: loader
        for name, loader in resources.items()
        if policies is None or policies[name].enabled
    }
    server = Server("kf-review-resources")
    tools = {
        name: types.Tool(
            name=name,
            description=_DESCRIPTIONS[name],
            inputSchema=(
                loader.arguments.model_json_schema()
                if isinstance(loader, ReviewTool)
                else {"type": "object", "properties": {}, "additionalProperties": False}
            ),
            annotations=types.ToolAnnotations(readOnlyHint=True),
        )
        for name, loader in resources.items()
    }

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return list(tools.values())

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict) -> types.CallToolResult:
        loader = resources.get(name)
        if loader is None:
            return _result(error_output("not_found"), error=True)
        try:
            if isinstance(loader, ReviewTool):
                parsed = loader.arguments.model_validate(arguments)
            elif arguments:
                return _result(error_output("invalid_arguments"), error=True)
        except ValidationError:
            return _result(error_output("invalid_arguments"), error=True)

        policy = policies[name] if policies is not None else BuiltinMcpPolicy()
        try:
            async with asyncio.timeout(policy.timeout_seconds):
                if isinstance(loader, ReviewTool):
                    value = await loader.load(parsed)
                    text = _json(value) if value else ""
                else:
                    text = await loader()
            if not text:
                return _result(error_output("empty"), error=True)
            return _result(bounded_output(text, policy.output_limit_kib * 1024))
        except TimeoutError:
            return _result(error_output("timeout"), error=True)
        except PermissionError:
            return _result(error_output("permission_denied"), error=True)
        except LookupError:
            return _result(error_output("not_found"), error=True)
        except Exception:
            return _result(error_output("unavailable"), error=True)

    async with create_connected_server_and_client_session(
        server,
        read_timeout_seconds=timedelta(
            seconds=1 + max((policies[name].timeout_seconds for name in resources), default=10)
            if policies is not None
            else 11
        ),
    ) as session:
        yield session
