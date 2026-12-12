from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import AwareDatetime
from sqlalchemy.exc import DBAPIError

from kf_oj.api.admin_dependencies import administrator_reader, administrator_writer
from kf_oj.api.dependencies import contest_client_ip, current_principal, unsafe_principal
from kf_oj.api.submission_errors import admission_http_error
from kf_oj.contracts.judging import MAX_SOURCE_BYTES, Verdict
from kf_oj.contracts.judging_v2 import Language
from kf_oj.contracts.rejudge import (
    CreateRejudgeJob,
    RejudgeFilters,
    RejudgeJobPage,
    RejudgeJobView,
    RejudgePreview,
    SetSystemErrorRejudge,
    SystemErrorRejudgeSettings,
)
from kf_oj.contracts.submission_evidence import SubmissionSourceExcerpt
from kf_oj.contracts.submission_performance import SubmissionPerformance
from kf_oj.contracts.submissions import (
    CancellationAccepted,
    CreateSubmission,
    ProblemSubmissionStatus,
    QueueSubmissionRejudge,
    SubmissionActivity,
    SubmissionComparison,
    SubmissionCreated,
    SubmissionDetail,
    SubmissionEvaluationPage,
    SubmissionPage,
    SubmissionSource,
)
from kf_oj.infra.artifacts.store import ArtifactError
from kf_oj.modules.contests.public import ContestAccessDenied
from kf_oj.modules.identity.public import AdministrationDenied, Principal
from kf_oj.modules.submissions.public import (
    AdmissionUnavailable,
    CancelUnavailable,
    IdempotencyConflict,
    RejudgeConflict,
    SubmissionBusy,
    SubmissionUnavailable,
)

router = APIRouter(prefix="/submissions", tags=["submissions"])
admin_router = APIRouter(prefix="/admin/submissions", tags=["submission-maintenance"])


def rejudge_service(request):
    service = getattr(request.app.state, "rejudge", None)
    if service is None:
        raise HTTPException(503, "rejudge service unavailable")
    return service


async def rejudge_operation(awaitable):
    try:
        return await awaitable
    except AdministrationDenied:
        raise HTTPException(403, "administrator required") from None
    except RejudgeConflict as error:
        raise HTTPException(409, str(error)) from None
    except SubmissionBusy as error:
        raise HTTPException(429, str(error)) from None
    except AdmissionUnavailable as error:
        raise admission_http_error(error) from None
    except SubmissionUnavailable as error:
        raise HTTPException(404, str(error)) from None
    except (ArtifactError, DBAPIError):
        raise HTTPException(503, "rejudge service unavailable") from None
    except ValueError:
        raise HTTPException(422, "submission outside admission policy") from None


@admin_router.post("/rejudge-jobs/preview", response_model=RejudgePreview)
async def preview_rejudge(
    body: RejudgeFilters,
    request: Request,
    principal: Annotated[Principal, Depends(administrator_writer)],
):
    return await rejudge_operation(rejudge_service(request).preview(principal, body))


@admin_router.post("/rejudge-jobs", response_model=RejudgeJobView, status_code=202)
async def create_rejudge_job(
    body: CreateRejudgeJob,
    request: Request,
    principal: Annotated[Principal, Depends(administrator_writer)],
):
    return await rejudge_operation(rejudge_service(request).create(principal, body))


@admin_router.get("/rejudge-jobs", response_model=RejudgeJobPage)
async def list_rejudge_jobs(
    request: Request,
    principal: Annotated[Principal, Depends(administrator_reader)],
    before: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    return await rejudge_operation(rejudge_service(request).page(principal, before, limit))


@admin_router.get("/rejudge-jobs/{job_id}", response_model=RejudgeJobView)
async def rejudge_job(
    job_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(administrator_reader)],
):
    return await rejudge_operation(rejudge_service(request).detail(principal, job_id))


@admin_router.post("/rejudge-jobs/{job_id}/cancel", response_model=RejudgeJobView)
async def cancel_rejudge_job(
    job_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(administrator_writer)],
):
    return await rejudge_operation(rejudge_service(request).detail(principal, job_id, cancel=True))


@admin_router.get("/rejudge-settings", response_model=SystemErrorRejudgeSettings)
async def rejudge_settings(
    request: Request,
    principal: Annotated[Principal, Depends(administrator_reader)],
):
    return await rejudge_operation(rejudge_service(request).settings(principal))


@admin_router.put("/rejudge-settings", response_model=SystemErrorRejudgeSettings)
async def set_rejudge_settings(
    body: SetSystemErrorRejudge,
    request: Request,
    principal: Annotated[Principal, Depends(administrator_writer)],
):
    return await rejudge_operation(rejudge_service(request).settings(principal, body.enabled))


@admin_router.post("/{submission_id}/rejudge", status_code=202, response_model=SubmissionCreated)
async def rejudge(
    submission_id: UUID,
    body: QueueSubmissionRejudge,
    request: Request,
    principal: Annotated[Principal, Depends(administrator_writer)],
):
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise HTTPException(415, "JSON request required")
    return await rejudge_operation(rejudge_service(request).single(principal, submission_id, body))


@router.post(
    "",
    status_code=201,
    responses={403: {"description": "Contest access denied (including contest_ip_not_allowed)"}},
    response_model=SubmissionCreated,
)
async def create(
    body: CreateSubmission,
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise HTTPException(415, "JSON request required")
    service = getattr(request.app.state, "submissions", None)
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


def queries(request: Request):
    service = getattr(request.app.state, "submission_queries", None)
    if service is None:
        raise HTTPException(503, "submission service unavailable")
    return service


@router.get("", response_model=SubmissionPage)
async def history(
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
    after: Annotated[str | None, Query(max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    problem_version_id: UUID | None = None,
    contest_key: Annotated[str | None, Query(max_length=80)] = None,
    problem_slug: Annotated[str | None, Query(max_length=64)] = None,
    language: Language | None = None,
    verdict: Verdict | None = None,
    submitted_from: AwareDatetime | None = None,
    submitted_before: AwareDatetime | None = None,
    upsolving: bool | None = None,
    include_problem_versions: bool = False,
    all_accounts: bool = False,
):
    try:
        if all_accounts and not principal.is_administrator:
            raise HTTPException(403, "administrator required")
        return await queries(request).page(
            principal,
            after,
            limit,
            problem_version_id,
            language,
            contest_key=contest_key,
            problem_slug=problem_slug.strip().lower() if problem_slug else None,
            verdict=verdict,
            submitted_from=submitted_from,
            submitted_before=submitted_before,
            upsolving=upsolving,
            include_problem_versions=include_problem_versions,
            all_accounts=all_accounts,
        )
    except ValueError:
        raise HTTPException(422, "invalid history request") from None


@router.get("/readiness")
async def readiness(request: Request) -> bool:
    return (
        getattr(request.app.state, "submissions", None) is not None
        and await request.app.state.judge_ready()
    )


@router.get("/activity", response_model=SubmissionActivity)
async def activity(
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
):
    return await queries(request).activity(principal)


@router.get("/problem-status/{problem_version_id}", response_model=ProblemSubmissionStatus)
async def problem_status(
    problem_version_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
    contest_key: Annotated[str | None, Query(max_length=80)] = None,
):
    return await queries(request).problem_status(
        principal, problem_version_id, contest_key=contest_key
    )


@router.get("/{submission_id}", response_model=SubmissionDetail)
async def detail(
    submission_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
    evaluation_id: UUID | None = None,
):
    try:
        return await queries(request).detail(principal, submission_id, evaluation_id)
    except SubmissionUnavailable:
        raise HTTPException(404, "submission unavailable") from None
    except ValueError:
        raise HTTPException(503, "stored result unavailable") from None


@router.get("/{submission_id}/evaluations", response_model=SubmissionEvaluationPage)
async def evaluation_history(
    submission_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
    after: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    try:
        return await queries(request).evaluation_history(principal, submission_id, after, limit)
    except SubmissionUnavailable:
        raise HTTPException(404, "submission unavailable") from None


@router.get("/{submission_id}/compare/{other_id}", response_model=SubmissionComparison)
async def compare(
    submission_id: UUID,
    other_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
):
    try:
        return await queries(request).compare(principal, submission_id, other_id)
    except SubmissionUnavailable:
        raise HTTPException(404, "submission comparison unavailable") from None
    except ValueError:
        raise HTTPException(503, "stored comparison unavailable") from None


@router.get("/{submission_id}/performance", response_model=SubmissionPerformance)
async def performance(
    submission_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
):
    service = getattr(request.app.state, "submission_performance", None)
    if service is None:
        raise HTTPException(503, "performance service unavailable")
    try:
        return await service.detail(principal, submission_id)
    except SubmissionUnavailable:
        raise HTTPException(404, "submission unavailable") from None
    except ValueError:
        raise HTTPException(503, "performance unavailable") from None


@router.get("/{submission_id}/source", response_model=SubmissionSource)
async def source(
    submission_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
):
    service = queries(request)
    try:
        return await service.visible_source(principal, submission_id)
    except SubmissionUnavailable:
        raise HTTPException(404, "submission unavailable") from None
    except ValueError:
        raise HTTPException(503, "stored source unavailable") from None


@router.get("/{submission_id}/source-excerpt", response_model=SubmissionSourceExcerpt)
async def excerpt(
    submission_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
    start_line: Annotated[int, Query(ge=1, le=MAX_SOURCE_BYTES + 1)],
    end_line: Annotated[int, Query(ge=1, le=MAX_SOURCE_BYTES + 1)],
):
    try:
        return await queries(request).owned_source_excerpt(
            principal, submission_id, start_line, end_line
        )
    except SubmissionUnavailable:
        raise HTTPException(404, "submission source unavailable") from None
    except UnicodeDecodeError:
        raise HTTPException(503, "stored source unavailable") from None
    except ValueError:
        raise HTTPException(422, "source excerpt outside selection limits") from None


@router.post("/{submission_id}/cancel", status_code=202, response_model=CancellationAccepted)
async def cancel(
    submission_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    try:
        return await queries(request).cancel(principal, submission_id)
    except SubmissionUnavailable:
        raise HTTPException(404, "submission unavailable") from None
    except CancelUnavailable:
        raise HTTPException(503, "cancellation service unavailable") from None
