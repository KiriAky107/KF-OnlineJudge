from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from kf_oj.api.dependencies import contest_client_ip, current_principal, unsafe_principal
from kf_oj.api.submission_errors import admission_http_error
from kf_oj.contracts.self_tests import CreateSelfTest, SelfTestDetail
from kf_oj.infra.artifacts.store import ArtifactError
from kf_oj.modules.contests.public import ContestAccessDenied
from kf_oj.modules.identity.public import Principal
from kf_oj.modules.submissions.public import (
    AdmissionUnavailable,
    IdempotencyConflict,
    SubmissionBusy,
    SubmissionUnavailable,
)

router = APIRouter(prefix="/self-tests", tags=["self-tests"])


@router.post(
    "",
    status_code=201,
    responses={403: {"description": "Contest access denied (including contest_ip_not_allowed)"}},
    response_model=SelfTestDetail,
)
async def create(
    body: CreateSelfTest,
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise HTTPException(415, "JSON request required")
    service = getattr(request.app.state, "self_tests", None)
    if service is None:
        raise HTTPException(503, "no ready judge worker")
    try:
        result = await service.create(principal, body, client_ip=contest_client_ip(request))
    except ContestAccessDenied as error:
        raise HTTPException(403, str(error)) from None
    except IdempotencyConflict:
        raise HTTPException(409, "idempotency request conflict") from None
    except SubmissionBusy as error:
        raise HTTPException(429, str(error)) from None
    except AdmissionUnavailable as error:
        raise admission_http_error(error) from None
    except SubmissionUnavailable:
        raise HTTPException(404, "submission capability unavailable") from None
    except ArtifactError:
        raise HTTPException(503, "source storage unavailable") from None
    except ValueError:
        raise HTTPException(422, "submission outside admission policy") from None
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/{self_test_id}", response_model=SelfTestDetail)
async def detail(
    self_test_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
):
    service = getattr(request.app.state, "self_tests", None)
    if service is None:
        raise HTTPException(503, "self-test service unavailable")
    try:
        return await service.detail(principal, self_test_id)
    except SubmissionUnavailable:
        raise HTTPException(404, "self-test unavailable") from None
    except ValueError:
        raise HTTPException(503, "stored self-test result unavailable") from None
