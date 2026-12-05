import asyncio
import json
import socket

import httpx
import pytest

from kf_oj.contracts.agent_settings import AgentSettings, BuiltinMcpPolicy, McpConnection
from kf_oj.contracts.learning_model import GuidedChatModelFacts, ModelHintUnavailable
from kf_oj.infra.mcp_probe import probe_mcp
from kf_oj.infra.responses_model import ResponsesLearningHint


def test_agent_mcp_blocks_disabled_tools_and_private_dns(monkeypatch):
    model_requests = []

    def upstream(request):
        assert request.url.host == "model.example"
        body = json.loads(request.content)
        model_requests.append(body)
        return httpx.Response(
            200,
            json={
                "object": "response",
                "status": "completed",
                "output": [
                    {
                        "type": "function_call",
                        "name": "recent_practice",
                        "call_id": "disabled-tool",
                        "arguments": "{}",
                    }
                ],
            },
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(upstream), **kwargs),
    )

    async def private_dns(host, port, **kwargs):
        assert host == "mcp.example"
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("10.0.0.20", port))]

    async def forbidden_read():
        pytest.fail("disabled MCP tool was called")

    async def public_read():
        return '{"statement":"public"}'

    async def no_preview(channel, text):
        pytest.fail("unexpected model output")

    async def no_continuation(resources):
        pytest.fail("disabled tool triggered a model continuation")

    model = ResponsesLearningHint(
        "https://model.example",
        "fixture",
        None,
        agent_settings=AgentSettings(
            builtin_tools={
                "problem_detail": BuiltinMcpPolicy(),
                "recent_practice": BuiltinMcpPolicy(enabled=False),
            }
        ),
    )

    async def exercise():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", private_dns)
        with pytest.raises(ModelHintUnavailable) as rejected:
            await model.chat_with_site_tools(
                GuidedChatModelFacts(question="最近练过哪些题？"),
                no_preview,
                {"problem_detail": public_read, "recent_practice": forbidden_read},
                no_continuation,
            )
        assert rejected.value.code == "model_invalid_response"
        assert [tool["name"] for tool in model_requests[0]["tools"]] == ["problem_detail"]

        probe = await probe_mcp(
            McpConnection(transport="streamable_http", endpoint="https://mcp.example/mcp"), None
        )
        assert probe.status == "blocked"
        assert probe.tools == []
        assert len(model_requests) == 1

    asyncio.run(exercise())
