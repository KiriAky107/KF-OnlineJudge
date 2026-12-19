use crate::repository::router::{RouterChannel, Session};
use crate::{config::Config, database::Error, repository::Repository};
use axum::{
    Json, Router,
    body::Bytes,
    extract::{DefaultBodyLimit, Request, State},
    http::{HeaderMap, StatusCode},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use kf_contracts::judge_control::{Action, NodeCommand, RouterAbandon};
use kf_contracts::judging_versions::{JudgementReport, StageReport, StoppedReport};
use kf_contracts::{JudgeTaskNotification, judging::*};
use serde_json::{Value, json};
use std::{
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use tokio::sync::Semaphore;
#[derive(Clone)]
pub struct App {
    pub repository: Repository,
    pub config: Arc<Config>,
    slots: Arc<Semaphore>,
    pulls: Arc<Semaphore>,
    channel: RouterChannel,
    last_legacy_ready: Arc<Mutex<Option<Instant>>>,
}
impl App {
    async fn consumer_ready(&self) -> ApiResult<bool> {
        // Only legacy consumers lack a managed heartbeat. Never extend a node's
        // freshness by caching a database observation or an empty claim.
        Ok(self.repository.has_ready_node(self.legacy_ready()).await?)
    }
    fn legacy_ready(&self) -> bool {
        self.last_legacy_ready
            .lock()
            .expect("readiness lock")
            .is_some_and(|at| at.elapsed() < Duration::from_secs(15))
    }
    fn touch_ready(&self) {
        *self.last_legacy_ready.lock().expect("readiness lock") = Some(Instant::now());
    }
    pub fn new(repository: Repository, config: Config) -> Self {
        Self {
            pulls: Arc::new(Semaphore::new(256)),
            channel: RouterChannel::new(repository.clone()),
            repository,
            config: Arc::new(config),
            last_legacy_ready: Arc::default(),
            slots: Arc::new(Semaphore::new(16)),
        }
    }
}
type ApiResult<T> = Result<T, ApiError>;
pub struct ApiError(Error);
impl From<Error> for ApiError {
    fn from(e: Error) -> Self {
        Self(e)
    }
}
impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        let (status, code) = match self.0 {
            Error::Busy => (StatusCode::TOO_MANY_REQUESTS, "capacity"),
            Error::Unavailable => (StatusCode::SERVICE_UNAVAILABLE, "unavailable"),
            Error::Unauthorized => (StatusCode::UNAUTHORIZED, "service_identity_required"),
            Error::Rejected => (StatusCode::CONFLICT, "stale_or_foreign_authority"),
            Error::Invalid => (StatusCode::UNPROCESSABLE_ENTITY, "invalid_request"),
        };
        let mut response = (status, Json(json!({"error":code}))).into_response();
        if matches!(self.0, Error::Busy) {
            response
                .headers_mut()
                .insert("retry-after", axum::http::HeaderValue::from_static("1"));
        }
        response
    }
}
fn token(headers: &HeaderMap) -> Option<&str> {
    headers
        .get("authorization")?
        .to_str()
        .ok()?
        .strip_prefix("Bearer ")
}
fn equal(a: &str, b: &str) -> bool {
    a.len() == 64
        && b.len() == 64
        && a.as_bytes()
            .iter()
            .zip(b.as_bytes())
            .fold(0u8, |v, (a, b)| v | (a ^ b))
            == 0
}
fn legacy_worker(app: &App, h: &HeaderMap) -> ApiResult<Identifier> {
    let token = token(h).ok_or(ApiError(Error::Rejected))?;
    app.config
        .workers
        .iter()
        .find(|w| equal(token, w.token.expose_secret()))
        .map(|w| w.id)
        .ok_or(ApiError(Error::Rejected))
}

fn node_credentials(h: &HeaderMap) -> ApiResult<(Identifier, String)> {
    let token = token(h)
        .filter(|token| {
            token.len() == 64
                && token
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        })
        .ok_or(ApiError(Error::Rejected))?;
    let id = h
        .get("x-judge-node-id")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.to_owned().try_into().ok())
        .ok_or(ApiError(Error::Rejected))?;
    Ok((id, crate::repository::hash(token.as_bytes())))
}

fn session(h: &HeaderMap) -> ApiResult<Session> {
    let epoch = h
        .get("x-judge-session-epoch")
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.parse::<i64>().ok())
        .filter(|n| *n > 0)
        .ok_or(ApiError(Error::Rejected))?;
    Ok(Session {
        epoch,
        digest: node_credentials(h)?.1,
    })
}

async fn worker(app: &App, h: &HeaderMap) -> ApiResult<(Identifier, bool)> {
    if !h.contains_key("x-judge-node-id") {
        return Ok((legacy_worker(app, h)?, true));
    }
    let (node_id, digest) = node_credentials(h)?;
    let ready = app
        .repository
        .authenticate_node(
            node_id,
            &digest,
            if h.contains_key("x-judge-session-epoch") {
                Some(session(h)?.epoch)
            } else {
                None
            },
        )
        .await?;
    Ok((node_id, ready))
}
fn platform(app: &App, h: &HeaderMap) -> ApiResult<()> {
    if token(h).is_some_and(|v| equal(v, app.config.platform_token.expose_secret())) {
        Ok(())
    } else {
        Err(ApiError(Error::Rejected))
    }
}
fn lease(h: &HeaderMap) -> ApiResult<&str> {
    let v = h
        .get("x-lease-token")
        .and_then(|v| v.to_str().ok())
        .ok_or(ApiError(Error::Rejected))?;
    if v.len() != 64 {
        return Err(ApiError(Error::Rejected));
    }
    Ok(v)
}
fn decode<T: serde::de::DeserializeOwned>(body: &Bytes) -> ApiResult<T> {
    decode_wire(body).map_err(|_| ApiError(Error::Invalid))
}
async fn bound_worker(app: &App, h: &HeaderMap, b: &LeaseBinding) -> ApiResult<Option<Session>> {
    if worker(app, h).await?.0 != b.worker_id {
        return Err(ApiError(Error::Rejected));
    }
    if h.contains_key("x-judge-session-epoch") {
        Ok(Some(session(h)?))
    } else {
        Ok(None)
    }
}
async fn guard(State(app): State<App>, req: Request, next: Next) -> Response {
    if req.uri().path().starts_with("/internal/")
        && !(legacy_worker(&app, req.headers()).is_ok()
            || node_credentials(req.headers()).is_ok()
            || platform(&app, req.headers()).is_ok())
    {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({"error":"service_identity_required"})),
        )
            .into_response();
    }
    let slots = if req.uri().path() == "/internal/router/pull" {
        &app.pulls
    } else {
        &app.slots
    };
    let Ok(_slot) = slots.clone().try_acquire_owned() else {
        return ApiError(Error::Busy).into_response();
    };
    match tokio::time::timeout(Duration::from_secs(10), next.run(req)).await {
        Ok(mut response) => {
            response.headers_mut().insert(
                "cache-control",
                "no-store".parse().expect("constant header"),
            );
            response
        }
        Err(_) => (
            StatusCode::REQUEST_TIMEOUT,
            Json(json!({"error":"request_deadline"})),
        )
            .into_response(),
    }
}
async fn live() -> Json<Value> {
    Json(json!({"status":"ok","service":"coordinator","version":env!("CARGO_PKG_VERSION")}))
}
async fn ready(State(app): State<App>) -> ApiResult<Json<Value>> {
    app.repository.database.ready().await?;
    Ok(Json(json!({"status":"ready"})))
}
async fn operations(State(app): State<App>, headers: HeaderMap) -> ApiResult<Json<Value>> {
    // The general internal guard also recognizes Workers; this projection is
    // separately restricted to platform/operator authority, never worker tokens.
    platform(&app, &headers)?;
    let counters = crate::operations::snapshot(&app.repository.database).await?;
    Ok(Json(json!({
        "schema_version": 1,
        "admission": app.config.admission,
        "configured_workers": app.config.workers.len(),
        "lease_seconds": app.config.lease_seconds,
        "counters": counters,
    })))
}
async fn judge_readiness(State(app): State<App>, headers: HeaderMap) -> ApiResult<StatusCode> {
    platform(&app, &headers)?;
    if app.consumer_ready().await? {
        return Ok(StatusCode::NO_CONTENT);
    }
    Ok(StatusCode::SERVICE_UNAVAILABLE)
}
async fn judge_status(
    State(app): State<App>,
    headers: HeaderMap,
) -> ApiResult<Json<crate::operations::JudgeStatus>> {
    platform(&app, &headers)?;
    Ok(Json(
        crate::operations::judge_status(
            &app.repository.database,
            &app.config,
            app.consumer_ready().await?,
        )
        .await?,
    ))
}
async fn notification_probe_id(
    State(app): State<App>,
    headers: HeaderMap,
) -> ApiResult<Json<Value>> {
    platform(&app, &headers)?;
    let id = crate::operations::absent_notification_id(&app.repository.database).await?;
    Ok(Json(
        json!({"schema_version":1,"evaluation_id":id,"absent":true}),
    ))
}
async fn claim(State(app): State<App>, h: HeaderMap, b: Bytes) -> ApiResult<Response> {
    let w = legacy_worker(&app, &h)?;
    let n: JudgeTaskNotification = decode(&b)?;
    let eid = n
        .evaluation_id
        .to_string()
        .try_into()
        .map_err(|_| ApiError(Error::Invalid))?;
    Ok(
        match app
            .repository
            .claim_legacy(w, Some(eid), &app.repository.admission)
            .await?
        {
            Some(g) => Json(g).into_response(),
            None => StatusCode::NO_CONTENT.into_response(),
        },
    )
}
async fn claim_next(State(app): State<App>, h: HeaderMap, body: Bytes) -> ApiResult<Response> {
    let policy = decode(&body)?;
    let grant = if h.contains_key("x-judge-node-id") {
        let (node_id, digest) = node_credentials(&h)?;
        app.repository.claim_next(node_id, &digest, &policy).await?
    } else {
        let worker = legacy_worker(&app, &h)?;
        app.repository.claim_legacy(worker, None, &policy).await?
    };
    Ok(match grant {
        Some(grant) => Json(grant).into_response(),
        None => StatusCode::NO_CONTENT.into_response(),
    })
}
async fn pull(State(app): State<App>, h: HeaderMap, b: Bytes) -> ApiResult<Response> {
    let (id, _) = node_credentials(&h)?;
    Ok(
        match app
            .channel
            .pull(&app.repository, id, session(&h)?, decode(&b)?)
            .await?
        {
            Some(grant) => Json(grant).into_response(),
            None => StatusCode::NO_CONTENT.into_response(),
        },
    )
}
async fn reconcile(State(app): State<App>, h: HeaderMap, b: Bytes) -> ApiResult<Response> {
    let (id, _) = node_credentials(&h)?;
    Ok(Json(
        app.repository
            .reconcile(id, session(&h)?, decode(&b)?)
            .await?,
    )
    .into_response())
}
async fn abandon(State(app): State<App>, h: HeaderMap, b: Bytes) -> ApiResult<StatusCode> {
    let request: RouterAbandon = decode(&b)?;
    if node_credentials(&h)?.0 != request.binding.worker_id {
        return Err(ApiError(Error::Rejected));
    }
    app.repository
        .abandon(&request, lease(&h)?, session(&h)?)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn renew(State(app): State<App>, h: HeaderMap, b: Bytes) -> ApiResult<Json<Value>> {
    let binding: LeaseBinding = decode(&b)?;
    let auth = bound_worker(&app, &h, &binding).await?;
    Ok(Json(
        json!({"expires_at_unix_ms":app.repository.renew(&binding,lease(&h)?,auth).await?}),
    ))
}
async fn progress(State(app): State<App>, h: HeaderMap, b: Bytes) -> ApiResult<Json<Value>> {
    let binding: LeaseBinding = decode(&b)?;
    let auth = bound_worker(&app, &h, &binding).await?;
    Ok(Json(
        app.repository.progress(&binding, lease(&h)?, auth).await?,
    ))
}
async fn stage(State(app): State<App>, h: HeaderMap, b: Bytes) -> ApiResult<StatusCode> {
    let r: StageReport = decode(&b)?;
    let auth = bound_worker(&app, &h, r.fields().binding).await?;
    app.repository.stage(&r, lease(&h)?, auth).await?;
    Ok(StatusCode::NO_CONTENT)
}
async fn report(State(app): State<App>, h: HeaderMap, b: Bytes) -> ApiResult<StatusCode> {
    let r: JudgementReport = decode(&b)?;
    let auth = bound_worker(&app, &h, r.fields().binding).await?;
    app.repository.report(&r, lease(&h)?, auth).await?;
    Ok(StatusCode::NO_CONTENT)
}
async fn stopped(State(app): State<App>, h: HeaderMap, b: Bytes) -> ApiResult<StatusCode> {
    let r: StoppedReport = decode(&b)?;
    let auth = bound_worker(&app, &h, r.binding()).await?;
    app.repository.stopped(&r, auth).await?;
    Ok(StatusCode::NO_CONTENT)
}
async fn pending(State(app): State<App>, h: HeaderMap) -> ApiResult<Json<Value>> {
    let (worker_id, ready) = worker(&app, &h).await?;
    let pending = app.repository.pending_stops(worker_id).await?;
    if pending.as_array().is_some_and(|items| !items.is_empty()) {
        app.channel.withdraw(worker_id)?;
    }
    if !h.contains_key("x-judge-node-id")
        && ready
        && h.get("x-judge-consumer-ready")
            .is_some_and(|value| value == "1")
        && pending.as_array().is_some_and(Vec::is_empty)
    {
        app.touch_ready();
    }
    Ok(Json(pending))
}
async fn node_command(
    State(app): State<App>,
    axum::extract::Path(id): axum::extract::Path<uuid::Uuid>,
    h: HeaderMap,
    b: Bytes,
) -> ApiResult<StatusCode> {
    platform(&app, &h)?;
    let command: NodeCommand = decode(&b)?;
    match command.action {
        Action::ResetCircuit => app.repository.reset_circuit(id, command).await?,
        Action::ForceCleanup => app.repository.force_cleanup(id, command).await?,
        _ => return Err(ApiError(Error::Rejected)),
    }
    Ok(StatusCode::NO_CONTENT)
}
async fn cancel(State(app): State<App>, h: HeaderMap, b: Bytes) -> ApiResult<StatusCode> {
    platform(&app, &h)?;
    let n: JudgeTaskNotification = decode(&b)?;
    app.repository
        .cancel(
            n.evaluation_id
                .to_string()
                .try_into()
                .map_err(|_| ApiError(Error::Invalid))?,
        )
        .await?;
    Ok(StatusCode::NO_CONTENT)
}
pub fn router() -> Router {
    Router::new().route("/health/live", get(live))
}
pub fn application(app: App) -> Router {
    Router::new()
        .route("/health/live", get(live))
        .route("/health/ready", get(ready))
        .route("/internal/operations/status", get(operations))
        .route(
            "/internal/operations/judges",
            get(judge_status).head(judge_readiness),
        )
        .route("/internal/operations/probe-id", get(notification_probe_id))
        .route("/internal/claim", post(claim))
        .route("/internal/claim-next", post(claim_next))
        .route("/internal/diagnostics/pending", get(diagnostic_pending))
        .route("/internal/diagnostics/start", post(diagnostic_start))
        .route("/internal/diagnostics/finish", post(diagnostic_finish))
        .route("/internal/router/pull", post(pull))
        .route("/internal/router/reconcile", post(reconcile))
        .route("/internal/router/abandon", post(abandon))
        .route("/internal/renew", post(renew))
        .route("/internal/stage", post(stage))
        .route("/internal/progress", post(progress))
        .route("/internal/report", post(report))
        .route("/internal/stopped", post(stopped))
        .route("/internal/pending-stops", get(pending))
        .route(
            "/internal/operations/router/nodes/{node_id}/commands",
            post(node_command),
        )
        .route("/internal/cancel", post(cancel))
        .layer(DefaultBodyLimit::max(MAX_WIRE_BYTES))
        .layer(middleware::from_fn_with_state(app.clone(), guard))
        .with_state(app)
}

async fn diagnostic_start(State(app): State<App>, h: HeaderMap, b: Bytes) -> ApiResult<StatusCode> {
    app.repository
        .diagnostic_start(node_credentials(&h)?.0, session(&h)?, decode(&b)?)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}
async fn diagnostic_finish(
    State(app): State<App>,
    h: HeaderMap,
    b: Bytes,
) -> ApiResult<StatusCode> {
    app.repository
        .diagnostic_finish(node_credentials(&h)?.0, session(&h)?, decode(&b)?)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn diagnostic_pending(State(app): State<App>, h: HeaderMap) -> ApiResult<Response> {
    Ok(
        match app
            .repository
            .diagnostic_pending(node_credentials(&h)?.0, session(&h)?)
            .await?
        {
            Some(command) => Json(command).into_response(),
            None => StatusCode::NO_CONTENT.into_response(),
        },
    )
}
