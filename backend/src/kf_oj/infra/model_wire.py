"""Translate provider wire formats at the boundary of the learning model adapter."""

import json
from collections.abc import AsyncIterator
from urllib.parse import urlsplit

from pydantic import SecretStr

from kf_oj.contracts.assistant_api import ModelProtocol


class ModelWire:
    def __init__(self, protocol: ModelProtocol, endpoint: str) -> None:
        self.protocol = protocol
        self.openai = protocol == "openai_chat" and urlsplit(endpoint).hostname == "api.openai.com"

    def headers(self, credential: SecretStr | None) -> dict[str, str]:
        if self.protocol == "anthropic_messages":
            headers = {"anthropic-version": "2023-06-01"}
            if credential:
                headers["x-api-key"] = credential.get_secret_value()
            return headers
        return {"Authorization": f"Bearer {credential.get_secret_value()}"} if credential else {}

    def encode(self, request: dict) -> dict:
        if self.protocol == "openai_responses":
            return request
        anthropic = self.protocol == "anthropic_messages"
        wire = {key: request[key] for key in ("model", "stream", "temperature") if key in request}
        instructions = request.get("instructions")
        messages: list[dict] = []
        if instructions:
            if anthropic:
                wire["system"] = instructions
            else:
                messages.append({"role": "system", "content": instructions})
        items = request["input"]
        if isinstance(items, str):
            items = [{"role": "user", "content": items}]
        messages.extend(_anthropic_messages(items) if anthropic else _chat_messages(items))
        wire["messages"] = messages

        if anthropic:
            wire["max_tokens"] = request.get("max_output_tokens", 2048)
        elif "max_output_tokens" in request:
            key = "max_completion_tokens" if self.openai else "max_tokens"
            wire[key] = request["max_output_tokens"]
        if not anthropic and self.openai and request.get("stream"):
            wire["stream_options"] = {"include_usage": True}
        if "tools" in request:
            if anthropic:
                wire["tools"] = [
                    {
                        "name": tool["name"],
                        "description": tool["description"],
                        "input_schema": tool["parameters"],
                    }
                    for tool in request["tools"]
                ]
                wire["tool_choice"] = {"type": request["tool_choice"]}
            else:
                wire["tools"] = [
                    {
                        "type": "function",
                        "function": {
                            key: tool[key] for key in ("name", "description", "parameters")
                        },
                    }
                    for tool in request["tools"]
                ]
                wire["tool_choice"] = request["tool_choice"]
        return wire

    def decode(self, result: dict) -> dict:
        if self.protocol == "openai_chat":
            return _decode_chat(result)
        if self.protocol == "anthropic_messages":
            return _decode_anthropic(result)
        if result.get("object") != "response":
            raise ValueError("invalid Responses envelope")
        if (usage := result.get("usage")) is not None:
            return {**result, "usage": {**usage, "cached_input_tokens": _openai_cached(usage)}}
        return result

    def stream_events(self, events: AsyncIterator[dict]) -> AsyncIterator[dict]:
        if self.protocol == "openai_chat":
            return _chat_events(events)
        if self.protocol == "anthropic_messages":
            return _anthropic_events(events)
        return events


def _chat_messages(items: list[dict]) -> list[dict]:
    messages = []
    assistant: dict = {}
    for item in items:
        if item.get("role") == "user":
            messages.append(item)
            assistant = {}
        elif item["type"] == "function_call_output":
            assistant = {}
            messages.append(
                {"role": "tool", "tool_call_id": item["call_id"], "content": item["output"]}
            )
        else:
            if not assistant:
                assistant = {"role": "assistant", "content": None}
                messages.append(assistant)
            if item["type"] == "function_call":
                assistant.setdefault("tool_calls", []).append(
                    {
                        "id": item["call_id"],
                        "type": "function",
                        "function": {"name": item["name"], "arguments": item["arguments"]},
                    }
                )
            elif item["type"] == "reasoning":
                assistant["reasoning_content"] = item["content"][0]["text"]
            else:
                assistant["content"] = "\n".join(part["text"] for part in item["content"])
    return messages


def _anthropic_messages(items: list[dict]) -> list[dict]:
    messages = []
    assistant: list[dict] = []
    results: list[dict] = []
    for item in items:
        if item.get("role") == "user":
            messages.append(item)
            assistant, results = [], []
        elif item["type"] == "function_call_output":
            assistant = []
            if not results:
                messages.append({"role": "user", "content": results})
            results.append(
                {"type": "tool_result", "tool_use_id": item["call_id"], "content": item["output"]}
            )
        else:
            results = []
            if not assistant:
                messages.append({"role": "assistant", "content": assistant})
            if item["type"] == "function_call":
                assistant.append(
                    {
                        "type": "tool_use",
                        "id": item["call_id"],
                        "name": item["name"],
                        "input": json.loads(item["arguments"]),
                    }
                )
            elif item["type"] == "reasoning":
                assistant.append(item["block"])
            else:
                assistant.extend({"type": "text", "text": part["text"]} for part in item["content"])
    return messages


def _text(value: object) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("invalid model text")
    value.encode("utf-8")
    return value


def _objects(value: object) -> list[dict]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError("invalid model items")
    return value


def _message(text: str) -> dict:
    return {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text}],
    }


def _reasoning(text: str) -> dict:
    return {"type": "reasoning", "content": [{"type": "reasoning_text", "text": text}]}


def _function(call_id: str, name: str, arguments: str) -> dict:
    return {"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}


def _result(raw: dict, output: list[dict], status: str, usage: dict | None) -> dict:
    model, response_id = _text(raw["model"]), _text(raw["id"])
    if not model or not response_id:
        raise ValueError("missing model response identity")
    return {
        "object": "response",
        "status": status,
        "incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None,
        "output": output,
        "model": model,
        "id": response_id,
        "usage": usage,
    }


def _decode_chat(result: dict) -> dict:
    if result.get("object") != "chat.completion":
        raise ValueError("invalid Chat Completions envelope")
    choices = _objects(result.get("choices"))
    if len(choices) != 1 or not isinstance(message := choices[0].get("message"), dict):
        raise ValueError("invalid Chat Completions choice")
    if message.get("role") != "assistant":
        raise ValueError("invalid Chat Completions role")
    output = []
    if (reasoning := message.get("reasoning_content")) is not None:
        output.append(_reasoning(_text(reasoning)))
    if (text := message.get("content")) is not None and _text(text):
        output.append(_message(text))
    calls = _objects([] if message.get("tool_calls") is None else message["tool_calls"])
    for call in calls:
        if call.get("type") != "function" or not isinstance(function := call.get("function"), dict):
            raise ValueError("invalid Chat Completions tool call")
        output.append(
            _function(_text(call["id"]), _text(function["name"]), _text(function["arguments"]))
        )
    reason = choices[0]["finish_reason"]
    if (reason == "tool_calls") != bool(calls) and reason != "length":
        raise ValueError("invalid Chat Completions finish reason")
    status = {"stop": "completed", "tool_calls": "completed", "length": "incomplete"}.get(
        reason, "failed"
    )
    if message.get("refusal"):
        status = "failed"
    usage = result.get("usage")
    if usage is not None:
        usage = {
            "input_tokens": usage["prompt_tokens"],
            "output_tokens": usage["completion_tokens"],
            "total_tokens": usage["total_tokens"],
            "cached_input_tokens": _openai_cached(usage),
        }
    return _result(result, output, status, usage)


def _decode_anthropic(result: dict) -> dict:
    if result.get("type") != "message" or result.get("role") != "assistant":
        raise ValueError("invalid Anthropic Messages envelope")
    output = []
    calls = False
    for block in _objects(result.get("content")):
        kind = block["type"]
        if kind == "text":
            output.append(_message(_text(block["text"])))
        elif kind == "tool_use":
            if result.get("stop_reason") == "max_tokens":
                continue
            if not isinstance(block["input"], dict):
                raise ValueError("invalid Anthropic tool input")
            arguments = json.dumps(block["input"], ensure_ascii=False, separators=(",", ":"))
            output.append(_function(_text(block["id"]), _text(block["name"]), arguments))
            calls = True
        elif kind == "thinking":
            output.append({**_reasoning(_text(block["thinking"])), "block": block})
        elif kind == "redacted_thinking":
            output.append({"type": "reasoning", "block": block})
        else:
            output.append({"type": "unsupported"})
    reason = result["stop_reason"]
    if (reason == "tool_use") != calls and reason != "max_tokens":
        raise ValueError("invalid Anthropic Messages stop reason")
    status = {
        "end_turn": "completed",
        "stop_sequence": "completed",
        "tool_use": "completed",
        "max_tokens": "incomplete",
    }.get(reason, "failed")
    usage = result.get("usage")
    if usage is not None:
        if not isinstance(usage, dict):
            raise ValueError("invalid Anthropic usage")
        cached_input_tokens = _token_count(usage.get("cache_read_input_tokens", 0))
        input_tokens = (
            _token_count(usage.get("input_tokens", 0))
            + _token_count(usage.get("cache_creation_input_tokens", 0))
            + cached_input_tokens
        )
        output_tokens = _token_count(usage["output_tokens"])
        usage = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "cached_input_tokens": cached_input_tokens,
        }
    return _result(result, output, status, usage)


def _openai_cached(usage: dict) -> int:
    for key in ("input_tokens_details", "prompt_tokens_details"):
        details = usage.get(key)
        if isinstance(details, dict) and (cached := details.get("cached_tokens")) is not None:
            return _token_count(cached)
    return 0


def _token_count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("invalid token count")
    return value


def _delta(text: str, *, reasoning: bool = False) -> dict:
    return {
        "type": "response.reasoning_text.delta" if reasoning else "response.output_text.delta",
        "delta": text,
    }


def _terminal(result: dict) -> dict:
    return {"type": "response." + result["status"], "response": result}


def _tool_started() -> dict:
    return {"type": "response.output_item.added", "item": {"type": "function_call"}}


async def _chat_events(events: AsyncIterator[dict]) -> AsyncIterator[dict]:
    result: dict = {"object": "chat.completion"}
    message: dict = {"role": "assistant"}
    fragments: dict[str, list[str]] = {}
    tools: dict[int, dict] = {}
    arguments: dict[int, list[str]] = {}
    finish = None
    async for event in events:
        if event.get("object") != "chat.completion.chunk":
            raise ValueError("invalid Chat Completions stream")
        for key in ("id", "model"):
            result.setdefault(key, event[key])
            if result[key] != event[key]:
                raise ValueError("Chat Completions identity changed")
        if event.get("usage") is not None:
            result["usage"] = event["usage"]
        for choice in _objects(event.get("choices")):
            if choice.get("index") != 0 or finish is not None:
                raise ValueError("unexpected Chat Completions choice")
            delta = choice["delta"]
            if not isinstance(delta, dict) or delta.get("role", "assistant") != "assistant":
                raise ValueError("invalid Chat Completions delta")
            for key in ("content", "reasoning_content", "refusal"):
                if delta.get(key) is not None:
                    part = _text(delta[key])
                    fragments.setdefault(key, []).append(part)
                    if key != "refusal":
                        yield _delta(part, reasoning=key == "reasoning_content")
            calls = [] if delta.get("tool_calls") is None else delta["tool_calls"]
            for call in _objects(calls):
                index = _token_count(call["index"])
                if index not in tools:
                    tools[index] = {"function": {}}
                    yield _tool_started()
                tool = tools[index]
                for key in ("id", "type"):
                    if call.get(key) is not None:
                        if tool.setdefault(key, call[key]) != call[key]:
                            raise ValueError("Chat Completions tool call changed identity")
                function = call.get("function", {})
                if not isinstance(function, dict):
                    raise ValueError("invalid Chat Completions function delta")
                if function.get("name") is not None:
                    if tool["function"].setdefault("name", function["name"]) != function["name"]:
                        raise ValueError("Chat Completions function changed name")
                if function.get("arguments") is not None:
                    arguments.setdefault(index, []).append(_text(function["arguments"]))
            finish = choice.get("finish_reason")
    if finish is None:
        raise ValueError("Chat Completions stream ended without a finish reason")
    message.update({key: "".join(parts) for key, parts in fragments.items()})
    for index, tool in sorted(tools.items()):
        tool["function"]["arguments"] = "".join(arguments.get(index, ()))
        message.setdefault("tool_calls", []).append(tool)
    result["choices"] = [{"message": message, "finish_reason": finish}]
    yield _terminal(_decode_chat(result))


_BLOCK_DELTAS = {
    "text_delta": ("text", "text"),
    "thinking_delta": ("thinking", "thinking"),
    "signature_delta": ("thinking", "signature"),
    "input_json_delta": ("tool_use", "partial_json"),
}


async def _anthropic_events(events: AsyncIterator[dict]) -> AsyncIterator[dict]:
    result = None
    blocks: list[dict] = []
    active: dict[int, dict[str, list[str]]] = {}
    partial_input: dict[int, str] = {}
    async for event in events:
        kind = event.get("type")
        if kind == "error":
            raise ValueError("Anthropic Messages stream failed")
        if kind == "message_start":
            if (
                result is not None
                or not isinstance(result := event["message"], dict)
                or result.get("type") != "message"
                or result.get("role") != "assistant"
            ):
                raise ValueError("invalid Anthropic message start")
        elif kind == "content_block_start":
            index = _token_count(event["index"])
            block = event["content_block"]
            if result is None or index != len(blocks) or not isinstance(block, dict):
                raise ValueError("invalid Anthropic content block")
            blocks.append(block)
            active[index] = {}
            if block["type"] == "text" and (text := _text(block["text"])):
                yield _delta(text)
            elif block["type"] == "thinking" and (text := _text(block["thinking"])):
                yield _delta(text, reasoning=True)
            elif block["type"] == "tool_use":
                yield _tool_started()
        elif kind == "content_block_delta":
            index = _token_count(event["index"])
            delta = event["delta"]
            spec = _BLOCK_DELTAS.get(delta["type"])
            if spec is None:
                continue
            block_type, field = spec
            if index not in active or blocks[index]["type"] != block_type:
                raise ValueError("Anthropic delta does not match its content block")
            part = _text(delta[field])
            active[index].setdefault(field, []).append(part)
            if field in {"text", "thinking"}:
                yield _delta(part, reasoning=field == "thinking")
        elif kind == "content_block_stop":
            index = _token_count(event["index"])
            for field, parts in active.pop(index).items():
                if field == "partial_json":
                    partial_input[index] = "".join(parts)
                else:
                    blocks[index][field] = _text(blocks[index].get(field, "")) + "".join(parts)
        elif kind == "message_delta":
            if result is None:
                raise ValueError("Anthropic message delta arrived before message start")
            result["stop_reason"] = event["delta"]["stop_reason"]
            usage = event.get("usage")
            if usage is not None:
                result["usage"] = {**(result.get("usage") or {}), **usage}
        elif kind == "message_stop":
            if result is None or active:
                raise ValueError("Anthropic message ended with incomplete content")
            if result.get("stop_reason") != "max_tokens":
                for index, value in partial_input.items():
                    blocks[index]["input"] = json.loads(value)
            yield _terminal(_decode_anthropic({**result, "content": blocks}))
            return
    raise ValueError("Anthropic Messages stream ended without message_stop")
