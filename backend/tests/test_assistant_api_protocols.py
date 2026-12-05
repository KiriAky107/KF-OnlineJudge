import asyncio
import json

import httpx
from pydantic import SecretStr

from kf_oj.contracts.assistant_api import AssistantApiSettings
from kf_oj.infra.model_endpoint import model_endpoint
from kf_oj.infra.responses_model import probe_model


def test_assistant_probe_sends_and_parses_each_protocol(monkeypatch):
    base_url = "https://models.example.test/v1"
    model = "fixture-model"
    key = SecretStr("fixture-key")
    bearer = {"authorization": "Bearer fixture-key"}
    identity = {"id": "fixture-response", "model": model}
    user_message = {"role": "user", "content": "Reply OK."}
    cases = {
        "openai_chat": (
            "/chat/completions",
            bearer,
            {"messages": [user_message], "max_tokens": 16},
            {
                **identity,
                "object": "chat.completion",
                "choices": [
                    {"finish_reason": "stop", "message": {"role": "assistant", "content": "OK"}}
                ],
            },
        ),
        "openai_responses": (
            "/responses",
            bearer,
            {"input": "Reply OK.", "max_output_tokens": 16, "store": False},
            {**identity, "object": "response", "status": "completed", "output": []},
        ),
        "anthropic_messages": (
            "/messages",
            {"x-api-key": "fixture-key", "anthropic-version": "2023-06-01"},
            {"messages": [user_message], "max_tokens": 16},
            {
                **identity,
                "type": "message",
                "role": "assistant",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "OK"}],
            },
        ),
    }
    original_client = httpx.AsyncClient
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=reply)

    def local_client(**kwargs):
        return original_client(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", local_client)

    async def exercise():
        nonlocal reply
        for api_type, (path, headers, body, valid_reply) in cases.items():
            config = AssistantApiSettings(api_type=api_type, base_url=base_url + "/")
            endpoint = model_endpoint(config.base_url, config.protocol)
            expected_url = base_url + path
            reply = valid_reply
            probe = await probe_model(
                endpoint, model, key, 0.25, 5, expected_url, protocol=config.protocol
            )
            assert probe.status == "connected"

            request = requests.pop()
            assert request.method == "POST"
            assert str(request.url) == expected_url
            assert json.loads(request.content) == {**body, "model": model, "temperature": 0.25}
            assert {
                name: request.headers[name]
                for name in ("authorization", "x-api-key", "anthropic-version")
                if name in request.headers
            } == headers

            reply = {"id": "wrong-envelope", "output": [{"text": "OK"}]}
            probe = await probe_model(
                endpoint, model, key, None, 5, expected_url, protocol=config.protocol
            )
            assert probe.status == "invalid_response"
            requests.pop()

        assert AssistantApiSettings(api_type="openai_compatible").protocol == "openai_responses"
        assert AssistantApiSettings(api_type="custom").protocol == "openai_responses"

    reply: dict = {}
    asyncio.run(exercise())
