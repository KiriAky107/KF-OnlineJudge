import logging
from asyncio import Semaphore
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.responses import JSONResponse

from kf_oj import __version__
from kf_oj.api.availability import AvailabilityMiddleware
from kf_oj.api.body_limits import BodyLimitMiddleware
from kf_oj.api.dependency_errors import install_handlers
from kf_oj.api.v1.admin_accounts import router as admin_accounts_router
from kf_oj.api.v1.admin_imports import router as import_router
from kf_oj.api.v1.admin_judges import router as admin_judge_router
from kf_oj.api.v1.admin_judges import worker_router as judge_heartbeat_router
from kf_oj.api.v1.admin_learning import router as admin_learning_router
from kf_oj.api.v1.admin_mail import router as admin_mail_router
from kf_oj.api.v1.admin_observability import router as admin_observability_router
from kf_oj.api.v1.admin_problems import router as maintenance_router
from kf_oj.api.v1.agent_learning import router as agent_learning_router
from kf_oj.api.v1.community import router as community_router
from kf_oj.api.v1.contest_ratings import router as contest_rating_router
from kf_oj.api.v1.contest_schedule import router as contest_schedule_router
from kf_oj.api.v1.editor import router as editor_router
from kf_oj.api.v1.identity import router as identity_router
from kf_oj.api.v1.learning import router as learning_router
from kf_oj.api.v1.notifications import router as notifications_router
from kf_oj.api.v1.problems import router as problems_router
from kf_oj.api.v1.router import router
from kf_oj.api.v1.self_tests import router as self_test_router
from kf_oj.api.v1.site import router as site_router
from kf_oj.api.v1.skill_drafts import router as skill_draft_router
from kf_oj.api.v1.skill_publications import router as skill_publication_router
from kf_oj.api.v1.submissions import admin_router as admin_submission_router
from kf_oj.api.v1.submissions import router as submission_router
from kf_oj.api.v1.system_settings import router as system_settings_router
from kf_oj.api.v1.teams import router as team_router
from kf_oj.api.v1.training_management import router as training_management_router
from kf_oj.api.v1.worker_artifacts import router as worker_router
from kf_oj.core.logging import ApplicationLogBuffer, configure_logging
from kf_oj.core.settings import Settings
from kf_oj.infra.artifacts.repository import ArtifactRepository
from kf_oj.infra.artifacts.staging import ImportStaging
from kf_oj.infra.artifacts.store import ArtifactStore
from kf_oj.infra.cache_revisions import CacheRevisionListener
from kf_oj.infra.clangd_completion import ClangdCompletion
from kf_oj.infra.clangd_socket import SocketClangdCompletion
from kf_oj.infra.coordinator import CoordinatorControl
from kf_oj.infra.db.session import build_engine, build_session_factory
from kf_oj.infra.redis import RateLimitExceeded, RedisServices
from kf_oj.modules.community.service import CommunityService
from kf_oj.modules.contests.schedule import ContestSchedules
from kf_oj.modules.contests.service import ContestRatings
from kf_oj.modules.identity.service import IdentityService
from kf_oj.modules.learning.agent_application import AgentLearning
from kf_oj.modules.learning.assistant_api import AssistantApi
from kf_oj.modules.learning.diagnostic_queue import DiagnosticQueue
from kf_oj.modules.learning.hint_policy import HintPolicy
from kf_oj.modules.learning.observations import LearningObservations
from kf_oj.modules.learning.public import AGENT_TOOL_SCOPES
from kf_oj.modules.learning.service import LearningService
from kf_oj.modules.notifications.service import NotificationInbox
from kf_oj.modules.operations.queries import MaintenanceAuditQueries
from kf_oj.modules.operations.service import MaintenanceAudit
from kf_oj.modules.problems.exchange import ProblemExchange
from kf_oj.modules.problems.imports import ProblemImports
from kf_oj.modules.problems.maintenance import ProblemMaintenance
from kf_oj.modules.problems.service import ProblemService
from kf_oj.modules.skills.public import SkillDrafts, SkillPublications, SkillReports
from kf_oj.modules.submissions.performance import SubmissionPerformanceQueries
from kf_oj.modules.submissions.public import JudgeReady
from kf_oj.modules.submissions.queries import SubmissionQueries
from kf_oj.modules.submissions.rankings import PracticeStatistics
from kf_oj.modules.submissions.rejudge import RejudgeService
from kf_oj.modules.submissions.self_tests import SelfTestService
from kf_oj.modules.submissions.service import SubmissionService
from kf_oj.modules.submissions.worker_access import WorkerAccess
from kf_oj.modules.teams.service import TeamService


def create_app(
    settings: Settings | None = None, *, judge_ready: JudgeReady | None = None
) -> FastAPI:
    settings = settings or Settings()
    redis = RedisServices(settings)
    revision_listener = None

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        nonlocal revision_listener
        configure_logging(settings.log_level, production=settings.environment == "production")
        application_logs = ApplicationLogBuffer()
        app.state.application_logs = application_logs
        logging.getLogger().addHandler(application_logs)
        logger = logging.getLogger("kf_oj.api")
        logger.info("Platform API started")
        budget_engine = None
        engine = None
        store = None
        staging = None
        editor = None
        try:
            if settings.database_url is not None:
                engine = build_engine(settings)
                if redis.configured:
                    revision_listener = CacheRevisionListener(
                        engine.url,
                        redis.invalidate_public_revisions,
                        redis.set_revision_listener_ready,
                    )
                    await revision_listener.start()
                # Some admissions already hold a business transaction. A separate
                # pool prevents starvation and keeps failed attempts accounted for.
                budget_engine = build_engine(settings)
                redis.budget_sessions = build_session_factory(budget_engine)
                app.state.sessions = build_session_factory(engine)
                app.state.identity = IdentityService(
                    app.state.sessions,
                    lifetime_seconds=settings.session_lifetime_seconds,
                    batch_password_key=settings.batch_password_key,
                    smtp_key=settings.smtp_encryption_key,
                    public_registration_enabled=settings.public_registration_enabled,
                    redis=redis,
                )
                app.state.assistant_api = AssistantApi(app.state.sessions, settings)
                app.state.coordinator = (
                    CoordinatorControl(
                        settings.coordinator_url, settings.coordinator_token.get_secret_value()
                    )
                    if settings.coordinator_url and settings.coordinator_token
                    else None
                )

                async def consumer_ready() -> bool:
                    if not (settings.judge_admission and app.state.coordinator):
                        return False
                    return await app.state.coordinator.consumer_ready()

                app.state.judge_ready = judge_ready or consumer_ready
                app.state.practice_statistics = PracticeStatistics(app.state.sessions, redis=redis)
                app.state.community = CommunityService(
                    app.state.sessions, app.state.identity, redis
                )
                app.state.notification_inbox = NotificationInbox(app.state.sessions)
                app.state.teams = TeamService(app.state.sessions, app.state.identity)
                app.state.submission_performance = SubmissionPerformanceQueries(app.state.sessions)
                app.state.contest_ratings = ContestRatings(
                    app.state.sessions, app.state.identity, redis=redis
                )
                app.state.contest_schedules = ContestSchedules(
                    app.state.sessions,
                    app.state.identity,
                    settings.batch_password_key,
                    redis=redis,
                    admission=settings.judge_admission,
                )
                if settings.editor_completion_socket is not None:
                    editor = SocketClangdCompletion(settings.editor_completion_socket)
                elif settings.editor_toolchain_usr is not None:
                    editor = ClangdCompletion(settings.editor_toolchain_usr)
                if editor is not None:
                    if await editor.available():
                        app.state.editor_completion = editor
                        app.state.editor_completion_slots = Semaphore(2)
                        app.state.editor_completion_busy = set()
                    else:
                        logger.warning(
                            "Isolated language analysis unavailable; keeping basic completion"
                        )
                app.state.learning = LearningService(app.state.sessions)
                app.state.learning_observations = LearningObservations(
                    app.state.sessions, app.state.identity
                )
                source_reader = None
                artifacts = None
                if settings.artifact_root is not None:
                    store = ArtifactStore(
                        settings.artifact_root,
                        max_bytes=settings.artifact_max_bytes,
                        max_files=settings.artifact_max_files,
                    )
                    artifacts = ArtifactRepository(store)
                    if (
                        settings.import_staging_root is not None
                        and settings.judge_admission is not None
                    ):
                        staging = ImportStaging(settings.import_staging_root)
                        app.state.problem_imports = ProblemImports(
                            app.state.sessions,
                            staging,
                            app.state.identity,
                            MaintenanceAudit(),
                            settings.judge_admission,
                        )
                app.state.problem_maintenance = ProblemMaintenance(
                    app.state.sessions,
                    app.state.identity,
                    MaintenanceAudit(),
                    artifacts,
                    settings.judge_admission,
                )
                app.state.problem_exchange = ProblemExchange(
                    app.state.sessions,
                    app.state.identity,
                    MaintenanceAudit(),
                    artifacts,
                    settings.judge_admission,
                )
                app.state.maintenance_audit = MaintenanceAuditQueries(
                    app.state.sessions, app.state.identity
                )
                app.state.problems = ProblemService(
                    app.state.sessions, artifacts, settings.judge_admission, redis=redis
                )
                app.state.rejudge = RejudgeService(
                    app.state.sessions,
                    app.state.problems,
                    settings.judge_admission if artifacts is not None else None,
                    app.state.identity,
                )
                if artifacts is not None:
                    app.state.submissions = SubmissionService(
                        app.state.sessions,
                        app.state.problems,
                        artifacts,
                        settings.judge_admission,
                        app.state.judge_ready,
                        redis=redis,
                    )
                    app.state.self_tests = SelfTestService(
                        app.state.sessions,
                        app.state.problems,
                        artifacts,
                        settings.judge_admission,
                        app.state.judge_ready,
                        redis=redis,
                    )
                    app.state.worker_access = WorkerAccess(
                        app.state.sessions, app.state.problems, artifacts
                    )
                    source_reader = SubmissionQueries(
                        app.state.sessions, artifacts, app.state.coordinator
                    )
                    app.state.submission_queries = source_reader
                app.state.agent_learning = AgentLearning(
                    app.state.sessions,
                    app.state.identity,
                    source_reader=source_reader,
                    on_demand_tools=settings.learning_review_mcp_enabled,
                    redis=redis,
                    hint_policy=HintPolicy(
                        settings.learning_chat_max_hint_level,
                        settings.learning_member_max_hint_level,
                        settings.learning_admin_max_hint_level,
                    ),
                    diagnostics=(
                        DiagnosticQueue(
                            app.state.sessions,
                            app.state.identity,
                            ubsan_enabled=settings.learning_diagnostics_ubsan_enabled,
                            batch_offers=settings.learning_diagnostic_batch_offers,
                        )
                        if artifacts is not None and settings.learning_diagnostics_enabled
                        else None
                    ),
                )
                app.state.skill_drafts = SkillDrafts(
                    app.state.sessions,
                    app.state.identity,
                    app.state.agent_learning.catalog,
                    AGENT_TOOL_SCOPES,
                )
                app.state.skill_publications = SkillPublications(
                    app.state.sessions, app.state.identity
                )
                app.state.skill_reports = SkillReports(app.state.sessions, app.state.identity)
            yield
        finally:
            logging.getLogger().removeHandler(application_logs)
            application_logs.close()
            if isinstance(editor, ClangdCompletion):
                await editor.close()
            app.state.skill_reports = None
            app.state.skill_publications = None
            app.state.skill_drafts = None
            app.state.agent_learning = None
            app.state.learning = None
            app.state.learning_observations = None
            app.state.coordinator = None
            app.state.practice_statistics = None
            app.state.community = None
            app.state.notification_inbox = None
            app.state.teams = None
            app.state.identity = None
            app.state.problems = None
            app.state.worker_access = None
            app.state.self_tests = None
            app.state.rejudge = None
            app.state.submissions = None
            app.state.submission_queries = None
            app.state.submission_performance = None
            app.state.problem_imports = None
            app.state.problem_maintenance = None
            app.state.problem_exchange = None
            app.state.maintenance_audit = None
            if revision_listener is not None:
                await revision_listener.close()
                revision_listener = None
            if engine is not None:
                await engine.dispose()
            if budget_engine is not None:
                await budget_engine.dispose()
            if store is not None:
                store.close()
            if staging is not None:
                staging.close()
            await redis.aclose()
            logger.info("Platform API stopped")

    app = FastAPI(
        title="KF-OnlineJudge Platform API",
        version=__version__,
        description="平台 API。身份使用真实可撤销会话，业务接口按模块逐项接入。",
        docs_url="/api/docs" if settings.environment != "production" else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.environment != "production" else None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.redis = redis

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        return JSONResponse(
            {"status": "ok", "redis": await redis.health()}, headers={"Cache-Control": "no-store"}
        )

    @app.exception_handler(RateLimitExceeded)
    async def rate_limited(_, error):
        return JSONResponse(
            {"detail": "request rate limit reached"},
            status_code=429,
            headers={"Cache-Control": "no-store", "Retry-After": str(error.retry_after)},
        )

    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(AvailabilityMiddleware, settings=settings)

    @app.middleware("http")
    async def private_responses(request, call_next):
        response = await call_next(request)
        if (
            revision_listener is not None
            and request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and 200 <= response.status_code < 400
        ):
            await revision_listener.synchronize()
        if request.url.path.startswith(
            (
                "/api/v1/auth",
                "/api/v1/submissions",
                "/api/v1/self-tests",
                "/api/v1/internal",
                "/api/v1/admin",
                "/api/v1/learning",
                "/api/v1/trainings",
                "/api/v1/discussions",
                "/api/v1/teams",
            )
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_, __):
        return JSONResponse({"detail": "invalid request"}, status_code=422)

    install_handlers(app)

    app.include_router(router, prefix="/api/v1")
    app.include_router(site_router, prefix="/api/v1")
    app.include_router(community_router, prefix="/api/v1")
    app.include_router(notifications_router, prefix="/api/v1")
    app.include_router(contest_rating_router, prefix="/api/v1")
    app.include_router(contest_schedule_router, prefix="/api/v1")
    app.include_router(editor_router, prefix="/api/v1")
    app.include_router(admin_accounts_router, prefix="/api/v1")
    app.include_router(admin_mail_router, prefix="/api/v1")
    app.include_router(admin_observability_router, prefix="/api/v1")
    app.include_router(system_settings_router, prefix="/api/v1")
    app.include_router(identity_router, prefix="/api/v1")
    app.include_router(training_management_router, prefix="/api/v1")
    app.include_router(learning_router, prefix="/api/v1")
    app.include_router(admin_judge_router, prefix="/api/v1")
    app.include_router(judge_heartbeat_router, prefix="/api/v1")
    app.include_router(admin_learning_router, prefix="/api/v1")
    app.include_router(team_router, prefix="/api/v1")
    app.include_router(agent_learning_router, prefix="/api/v1")
    app.include_router(skill_draft_router, prefix="/api/v1")
    app.include_router(skill_publication_router, prefix="/api/v1")
    app.include_router(problems_router, prefix="/api/v1")
    app.include_router(worker_router, prefix="/api/v1")
    app.include_router(submission_router, prefix="/api/v1")
    app.include_router(admin_submission_router, prefix="/api/v1")
    app.include_router(self_test_router, prefix="/api/v1")
    app.include_router(import_router, prefix="/api/v1")
    app.include_router(maintenance_router, prefix="/api/v1")
    return app
