"""Live administrator projections and actor-bound immutable mutations."""

import asyncio
import os
from functools import partial
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy.exc import DBAPIError
from starlette.background import BackgroundTask
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse

from kf_oj.api.admin_dependencies import (
    administrator_writer,
    maintenance_reader,
    maintenance_writer,
)
from kf_oj.api.v1.problems import IMAGE_RESPONSE, ImageDigest, image_response
from kf_oj.contracts.difficulty import DifficultyKey, DifficultyLevel, DifficultySettings
from kf_oj.contracts.problem_exchange import (
    MAX_EXCHANGE_BYTES,
    ExchangeImportReceipt,
    ExchangePreview,
    ExportProblems,
    ImportVisibility,
)
from kf_oj.contracts.problem_learning import LearningMetadataUpdate, LearningMetadataView
from kf_oj.contracts.problem_maintenance import (
    AuditAction,
    ChangeProblemAvailability,
    CheckerPolicy,
    CreateProblem,
    MaintainedProblem,
    MaintainedProblemPage,
    MaintainedVersionPage,
    MaintenanceAuditPage,
    MaintenanceReceipt,
    PreparedTestCases,
    ProblemEditor,
    PublishCandidate,
    ReviseProblem,
    SetProblemVisibility,
    TestCasePreview,
    TestFileUpload,
    Visibility,
)
from kf_oj.infra.artifacts.store import ArtifactError
from kf_oj.infra.raster import ANIMATED_MEDIA_TYPES
from kf_oj.modules.identity.public import AdministrationDenied, MaintenanceDenied, Principal
from kf_oj.modules.problems.exchange_format import ExchangeError
from kf_oj.modules.problems.imports import ImportConflict, ImportMissing, ImportUnavailable
from kf_oj.modules.problems.public import ProblemUnavailable
from kf_oj.modules.problems.test_files import TestDataError

router = APIRouter(prefix="/admin", tags=["problem-maintenance"])


def service(request, name="problem_maintenance"):
    result = getattr(request.app.state, name, None)
    if result is None:
        raise HTTPException(503, "problem maintenance unavailable")
    return result


async def operation(awaitable):
    try:
        return await awaitable
    except (MaintenanceDenied, AdministrationDenied):
        raise HTTPException(403, "problem maintenance required") from None
    except ImportConflict:
        raise HTTPException(409, "maintenance precondition conflict") from None
    except ImportMissing:
        raise HTTPException(404, "maintenance object unavailable") from None
    except (ImportUnavailable, ArtifactError, ProblemUnavailable, OSError, DBAPIError):
        raise HTTPException(503, "problem maintenance unavailable") from None
    except (TestDataError, ExchangeError) as error:
        raise HTTPException(422, str(error)) from None
    except ValueError:
        raise HTTPException(422, "invalid maintenance request") from None


@router.post(
    "/statement-images",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                media: {"schema": {"type": "string", "format": "binary"}}
                for media in ANIMATED_MEDIA_TYPES
            },
        }
    },
)
async def upload_statement_image(
    request: Request, principal: Annotated[Principal, Depends(maintenance_writer)]
) -> str:
    media_type = request.headers.get("content-type", "").partition(";")[0]
    if media_type not in ANIMATED_MEDIA_TYPES:
        raise HTTPException(415, "invalid statement image type")
    await request.app.state.redis.require_budget(
        "statement-image", str(principal.account_id), limit=5, seconds=60
    )
    digest = await operation(
        service(request).upload_statement_image(principal, await request.body(), media_type)
    )
    return f"/api/v1/admin/statement-images/{digest}"


@router.get("/statement-images/{digest}", response_class=Response, responses=IMAGE_RESPONSE)
async def preview_statement_image(
    request: Request,
    digest: ImageDigest,
    principal: Annotated[Principal, Depends(maintenance_reader)],
):
    return image_response(
        await operation(service(request).preview_statement_image(principal, digest))
    )


@router.put("/problem-difficulty-levels/{key}", response_model=DifficultyLevel)
async def update_difficulty_level(
    key: DifficultyKey,
    body: DifficultySettings,
    request: Request,
    principal: Annotated[Principal, Depends(administrator_writer)],
):
    return await operation(service(request).put_difficulty_level(principal, key, body))


@router.get("/problem-checker-policy", response_model=CheckerPolicy | None)
async def spj_policy(
    request: Request, principal: Annotated[Principal, Depends(maintenance_reader)]
):
    return service(request).spj_policy()


@router.get("/problems", response_model=MaintainedProblemPage)
async def page(
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_reader)],
    after: Annotated[str | None, Query(pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    enabled: bool | None = None,
    visibility: Visibility | None = None,
    difficulty: DifficultyKey | None = None,
    judge_mode: Literal["standard", "spj", "interactive"] | None = None,
    search: Annotated[str | None, Query(max_length=80)] = None,
):
    return await operation(
        service(request).page(
            principal,
            after=after,
            limit=limit,
            enabled=enabled,
            visibility=visibility,
            difficulty=difficulty,
            judge_mode=judge_mode,
            search=search,
        )
    )


@router.post("/problems", response_model=MaintenanceReceipt, status_code=201)
async def create_problem(
    body: CreateProblem,
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_writer)],
):
    return await operation(service(request).create(principal, body))


@router.post("/problem-test-files/prepare", response_model=PreparedTestCases)
async def prepare_test_cases(
    body: TestFileUpload,
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_writer)],
):
    return await operation(service(request).prepare_test_cases(principal, body))


@router.get(
    "/problem-versions/{version_id}/test-cases/{case_id}/preview",
    response_model=TestCasePreview,
)
async def test_case_preview(
    version_id: UUID,
    case_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_reader)],
):
    return await operation(service(request).test_case_preview(principal, version_id, case_id))


@router.put("/problems/{problem_id}/visibility", response_model=MaintainedProblem)
async def set_visibility(
    problem_id: UUID,
    body: SetProblemVisibility,
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_writer)],
):
    return await operation(service(request).set_visibility(principal, problem_id, body.visibility))


@router.get("/problem-slugs/{slug}", response_model=MaintainedProblem)
async def by_slug(
    slug: str, request: Request, principal: Annotated[Principal, Depends(maintenance_reader)]
):
    from pydantic import TypeAdapter

    from kf_oj.contracts.judging import Label

    try:
        TypeAdapter(Label).validate_python(slug)
    except ValueError:
        raise HTTPException(422, "invalid problem slug") from None
    return await operation(service(request).by_slug(principal, slug))


@router.get("/problems/{problem_id}", response_model=MaintainedProblem)
async def detail(
    problem_id: UUID, request: Request, principal: Annotated[Principal, Depends(maintenance_reader)]
):
    return await operation(service(request).detail(principal, problem_id))


@router.get("/problems/{problem_id}/versions", response_model=MaintainedVersionPage)
async def versions(
    problem_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_reader)],
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    return await operation(
        service(request).versions(principal, problem_id, before=before, limit=limit)
    )


@router.get("/problems/{problem_id}/editor", response_model=ProblemEditor)
async def editor(
    problem_id: UUID, request: Request, principal: Annotated[Principal, Depends(maintenance_reader)]
):
    return await operation(service(request).editor(principal, problem_id))


@router.post("/problems/{problem_id}/revisions", response_model=MaintenanceReceipt, status_code=201)
async def revise(
    problem_id: UUID,
    body: ReviseProblem,
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_writer)],
):
    return await operation(service(request).revise(principal, problem_id, body))


@router.get("/problem-maintenance/{operation_id}", response_model=MaintenanceReceipt)
async def receipt(
    operation_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_reader)],
):
    return await operation(service(request).receipt(principal, operation_id))


@router.post("/problem-publications", response_model=MaintenanceReceipt, status_code=201)
async def publish(
    body: PublishCandidate,
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_writer)],
):
    return await operation(service(request).publish(principal, body))


@router.post("/problems/{problem_id}/disable", response_model=MaintenanceReceipt)
async def disable(
    problem_id: UUID,
    body: ChangeProblemAvailability,
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_writer)],
):
    return await operation(
        service(request).availability(principal, problem_id, body, enabled=False)
    )


@router.post("/problems/{problem_id}/restore", response_model=MaintenanceReceipt)
async def restore(
    problem_id: UUID,
    body: ChangeProblemAvailability,
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_writer)],
):
    return await operation(service(request).availability(principal, problem_id, body, enabled=True))


@router.get("/maintenance-audit", response_model=MaintenanceAuditPage)
async def audit(
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_reader)],
    before: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    action: AuditAction | None = None,
):
    if not principal.is_administrator:
        raise HTTPException(403, "administrator required")
    return await operation(
        service(request, "maintenance_audit").page(
            principal, before=before, limit=limit, action=action
        )
    )


@router.get("/problem-versions/{version_id}/learning-metadata", response_model=LearningMetadataView)
async def learning_metadata(
    version_id: UUID, request: Request, principal: Annotated[Principal, Depends(maintenance_reader)]
):
    return await operation(service(request).learning_metadata(principal, version_id))


@router.put("/problem-versions/{version_id}/learning-metadata", response_model=LearningMetadataView)
async def update_learning_metadata(
    version_id: UUID,
    body: LearningMetadataUpdate,
    request: Request,
    principal: Annotated[Principal, Depends(maintenance_writer)],
):
    return await operation(service(request).learning_metadata(principal, version_id, body))


EXCHANGE_UPLOAD = {
    "requestBody": {
        "required": True,
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
    }
}


async def exchange_upload(request: Request) -> bytes:
    if request.headers.get("content-type") != "application/octet-stream":
        raise HTTPException(415, "problem exchange media type invalid")
    declared = request.headers.get("content-length")
    if declared is not None and (
        not declared.isascii()
        or not declared.isdecimal()
        or len(declared) > 9
        or not 1 <= int(declared) <= MAX_EXCHANGE_BYTES
    ):
        raise HTTPException(413, "problem exchange size limit")

    buffer = bytearray()
    chunks = 0
    try:
        async with asyncio.timeout(30):
            async for chunk in request.stream():
                chunks += 1
                if len(buffer) + len(chunk) > MAX_EXCHANGE_BYTES or chunks > 4096:
                    raise HTTPException(413, "problem exchange size limit")
                buffer.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "problem exchange upload timed out") from None
    except ClientDisconnect:
        raise HTTPException(400, "problem exchange upload interrupted") from None
    return bytes(buffer)


@router.post(
    "/problem-exchange/preview", response_model=ExchangePreview, openapi_extra=EXCHANGE_UPLOAD
)
async def preview_exchange(
    request: Request, principal: Annotated[Principal, Depends(administrator_writer)]
):
    return await operation(
        service(request, "problem_exchange").preview(principal, partial(exchange_upload, request))
    )


@router.post(
    "/problem-exchange/confirm",
    status_code=201,
    response_model=ExchangeImportReceipt,
    openapi_extra=EXCHANGE_UPLOAD,
)
async def confirm_exchange(
    request: Request,
    principal: Annotated[Principal, Depends(administrator_writer)],
    visibility: ImportVisibility,
    x_preview_token: Annotated[str, Header(max_length=91)],
):
    return await operation(
        service(request, "problem_exchange").confirm(
            principal, partial(exchange_upload, request), x_preview_token, visibility
        )
    )


@router.post(
    "/problem-exchange/export",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {
                "application/zip": {"schema": {"type": "string", "format": "binary"}},
                "application/xml": {"schema": {"type": "string", "format": "binary"}},
            }
        }
    },
)
async def export_exchange(
    body: ExportProblems,
    request: Request,
    principal: Annotated[Principal, Depends(administrator_writer)],
):
    file = await operation(service(request, "problem_exchange").export(principal, body))
    extension, media_type = (
        ("zip", "application/zip") if body.format == "hoj" else ("xml", "application/xml")
    )
    return StreamingResponse(
        iter(partial(file.read, 64 * 1024), b""),
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="problems-{body.format}.{extension}"',
            "Content-Length": str(os.fstat(file.fileno()).st_size),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
        background=BackgroundTask(file.close),
    )
