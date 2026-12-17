"""Bounded loopback control adapter; never owns evaluation database writes."""

from asyncio import timeout
from uuid import UUID

import httpx

from kf_oj.contracts.judge_control import NodeCommand
from kf_oj.contracts.judge_status import JudgeStatus
from kf_oj.contracts.judging import decode_wire


class JudgeStatusUnavailable(Exception):
    """A bounded failure reason; never carry coordinator response text."""


_STATUS_ERRORS = {
    401: "judge_status_access_rejected",
    403: "judge_status_access_rejected",
    409: "judge_status_access_rejected",
    404: "judge_status_unsupported",
    405: "judge_status_unsupported",
    408: "judge_status_timeout",
    504: "judge_status_timeout",
    429: "judge_status_busy",
    503: "judge_status_dependency_unavailable",
}


class CoordinatorControl:
    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip("/"), token

    async def cancel(self, evaluation_id: UUID) -> bool:
        try:
            async with httpx.AsyncClient(
                timeout=3, trust_env=False, follow_redirects=False
            ) as client:
                # Response has no business payload. Do not buffer or log arbitrary remote bodies.
                async with client.stream(
                    "POST",
                    self.url + "/internal/cancel",
                    headers={"Authorization": "Bearer " + self.token},
                    json={
                        "schema_version": 1,
                        "kind": "judge.evaluation",
                        "evaluation_id": str(evaluation_id),
                    },
                ) as response:
                    return response.status_code == 204
        except httpx.HTTPError:
            return False

    async def reset_circuit(self, command: NodeCommand) -> bool:
        try:
            async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
                async with client.stream(
                    "POST",
                    f"{self.url}/internal/operations/router/nodes/{command.node_id}/commands",
                    headers={"Authorization": "Bearer " + self.token},
                    json=command.model_dump(mode="json"),
                ) as response:
                    if response.status_code == 409:
                        return False
                    if response.status_code == 204:
                        return True
        except httpx.HTTPError:
            pass
        raise JudgeStatusUnavailable("judge_status_unreachable")

    async def consumer_ready(self) -> bool:
        # Only the explicit readiness HEAD returns 204. An older GET-only
        # coordinator can return 200 to HEAD without observing a consumer.
        try:
            async with timeout(2), httpx.AsyncClient(trust_env=False) as client:
                response = await client.head(
                    self.url + "/internal/operations/judges",
                    headers={"Authorization": "Bearer " + self.token},
                )
                return response.status_code == 204
        except (TimeoutError, httpx.HTTPError):
            return False

    async def judge_status(self) -> JudgeStatus:
        headers = {"Authorization": "Bearer " + self.token, "Accept-Encoding": "identity"}
        try:
            async with (
                timeout(6),
                httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False) as client,
                client.stream(
                    "GET", self.url + "/internal/operations/judges", headers=headers
                ) as response,
            ):
                if response.status_code != 200:
                    raise JudgeStatusUnavailable(
                        _STATUS_ERRORS.get(response.status_code, "judge_status_upstream_error")
                    )
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise JudgeStatusUnavailable("judge_status_invalid_response")
                payload = bytearray()
                async for chunk in response.aiter_raw():
                    if len(payload) + len(chunk) > 64 * 1024:
                        raise JudgeStatusUnavailable("judge_status_invalid_response")
                    payload.extend(chunk)
                return decode_wire(JudgeStatus, bytes(payload))
        except (TimeoutError, httpx.TimeoutException):
            raise JudgeStatusUnavailable("judge_status_timeout") from None
        except httpx.NetworkError:
            raise JudgeStatusUnavailable("judge_status_unreachable") from None
        except (httpx.HTTPError, ValueError, RecursionError):
            raise JudgeStatusUnavailable("judge_status_invalid_response") from None
