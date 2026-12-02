from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from kf_oj.api.dependencies import current_principal
from kf_oj.contracts.judge_status import JudgeStatus
from kf_oj.infra.coordinator import JudgeStatusUnavailable
from kf_oj.modules.identity.public import Principal

router = APIRouter(prefix="/admin", tags=["admin-judges"])


@router.get("/judge-status", response_model=JudgeStatus)
async def admin_judge_status(
    request: Request, principal: Annotated[Principal, Depends(current_principal)]
):
    if not principal.can_maintain_problems:
        raise HTTPException(403, "administrator required")
    coordinator = getattr(request.app.state, "coordinator", None)
    if coordinator is None:
        raise HTTPException(503, "judge_status_not_configured")
    try:
        return await coordinator.judge_status()
    except JudgeStatusUnavailable as exc:
        reason = str(exc)
        if reason == "judge_status_timeout":
            status = 504
        elif reason in {
            "judge_status_unreachable",
            "judge_status_busy",
            "judge_status_dependency_unavailable",
        }:
            status = 503
        else:
            status = 502
        raise HTTPException(status, reason) from None
