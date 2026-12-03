from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from kf_oj.api.dependencies import current_principal, unsafe_principal
from kf_oj.contracts.editor import EditorCompletion, EditorCompletionAccess, EditorCompletionRequest
from kf_oj.infra.clangd_completion import CompletionUnavailable, completion_offset
from kf_oj.modules.contests.public import blocks_semantic_completion
from kf_oj.modules.identity.public import Principal
from kf_oj.modules.problems.public import editor_problem_titles

router = APIRouter(tags=["editor"])
_ACCESS_STATUS = {
    "not_configured": 503,
    "service_unavailable": 503,
    "problem_unavailable": 404,
    "contest_disabled": 403,
}
_ANALYSIS_STATUS = {
    "analysis_failed": 502,
    "invalid_analysis_response": 502,
    "analysis_timeout": 504,
    "analysis_busy": 429,
    "language_unavailable": 503,
    "service_unavailable": 503,
}


async def completion_block(state, account_id, version_id):
    if getattr(state, "editor_completion", None) is None:
        if state.settings.editor_completion_socket or state.settings.editor_toolchain_usr:
            return "service_unavailable"
        return "not_configured"
    async with state.sessions() as db:
        if version_id not in await editor_problem_titles(db, (version_id,), account_id=account_id):
            return "problem_unavailable"
        if await blocks_semantic_completion(db, account_id, version_id):
            return "contest_disabled"
    return None


@router.get(
    "/problems/versions/{version_id}/editor-completion",
    response_model=EditorCompletionAccess,
    response_model_exclude_none=True,
)
async def semantic_completion_access(
    version_id: UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    request: Request,
    response: Response,
):
    response.headers["Cache-Control"] = "no-store"
    reason = await completion_block(request.app.state, principal.account_id, version_id)
    return EditorCompletionAccess(enabled=reason is None, reason=reason)


@router.post(
    "/problems/versions/{version_id}/editor-completion",
    response_model=tuple[EditorCompletion, ...],
    responses={
        403: {"description": "Browser or contest policy rejected completion"},
        404: {"description": "Problem version is unavailable"},
        429: {"description": "Analysis capacity is busy"},
        502: {"description": "Language analysis failed"},
        503: {"description": "Language analysis is unavailable"},
        504: {"description": "Language analysis timed out"},
    },
)
async def semantic_completion(
    version_id: UUID,
    body: EditorCompletionRequest,
    principal: Annotated[Principal, Depends(unsafe_principal)],
    request: Request,
    response: Response,
):
    response.headers["Cache-Control"] = "no-store"
    state = request.app.state
    reason = await completion_block(state, principal.account_id, version_id)
    if reason is not None:
        if body.prepare:
            return ()
        raise HTTPException(_ACCESS_STATUS[reason], reason)
    slots = state.editor_completion_slots
    busy = state.editor_completion_busy
    if slots.locked() or principal.account_id in busy:
        if body.prepare:
            return ()
        raise HTTPException(429, "analysis_busy")
    scope = f"{principal.account_id}/{version_id}"
    busy.add(principal.account_id)
    try:
        async with slots:
            if body.prepare:
                if len(body.source.encode("utf-8")) > 16 * 1024:
                    raise HTTPException(422, "editor preamble is too large")
                await state.editor_completion.prepare(body.language, body.source, scope)
                return ()
            completion_offset(body.source, body.line, body.character)
            items = await state.editor_completion.complete(
                body.language, body.source, body.line, body.character, scope
            )
    except ValueError as error:
        detail = str(error)
        if detail not in ("source_too_large", "invalid_position", "invalid_source"):
            detail = "invalid_source"
        raise HTTPException(422, detail) from None
    except CompletionUnavailable as error:
        if body.prepare:
            return ()
        if error.reason not in _ANALYSIS_STATUS:
            raise HTTPException(502, "invalid_analysis_response") from None
        raise HTTPException(_ANALYSIS_STATUS[error.reason], error.reason) from None
    finally:
        busy.discard(principal.account_id)
    reason = await completion_block(state, principal.account_id, version_id)
    if reason is not None:
        raise HTTPException(_ACCESS_STATUS[reason], reason)
    return tuple(EditorCompletion(name=item.name, kind=item.kind) for item in items)
