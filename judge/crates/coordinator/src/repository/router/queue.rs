//! One active matcher per Coordinator. The waiting set owns no HTTP control
//! permits, DB connections or leases. Only the selected response can get a grant.
use super::*;
use crate::database::Session as DbSession;
use std::sync::{
    Arc, Mutex, Weak,
    atomic::{AtomicBool, Ordering},
};
use tokio::sync::{mpsc, oneshot};

type Reply = Result<Option<LeaseGrant>>;
const LIMIT: usize = 256;

type Key = (Uuid, i64, u32);
type Active = Arc<Mutex<HashMap<Key, (Identifier, Arc<AtomicBool>)>>>;

// Keep the key occupied through commit and release it on HTTP cancellation too.
struct Registration(Active, Key);

impl Drop for Registration {
    fn drop(&mut self) {
        if let Ok(mut map) = self.0.lock() {
            map.remove(&self.1);
        }
    }
}

pub(super) struct Waiter {
    withdrawn: Arc<AtomicBool>,
    pub worker: Identifier,
    pub auth: Session,
    pub pull: RouterPull,
    deadline: Option<Instant>,
    reply: oneshot::Sender<Reply>,
}

impl Waiter {
    pub fn valid(&self) -> bool {
        !self.withdrawn.load(Ordering::Acquire)
            && !self.reply.is_closed()
            && self.deadline.is_none_or(|end| Instant::now() < end)
    }
    pub fn matches(&self, row: &Row) -> bool {
        self.auth.epoch == row.get::<_, i64>("session_epoch")
            && self.pull.instance_id.as_uuid() == row.get::<_, Uuid>("instance_id")
            && self.pull.capability_digest.as_str() == row.get::<_, String>("capability_digest")
            && self.pull.applied_policy_revision == row.get::<_, i64>("policy_revision") as u64
    }
}

#[derive(Clone)]
pub struct RouterChannel {
    tx: mpsc::Sender<Waiter>,
    verifying: Arc<tokio::sync::Mutex<Weak<DbSession>>>,
    active: Active,
    rates: Arc<Mutex<HashMap<Uuid, (Instant, u32)>>>,
}

impl RouterChannel {
    pub fn new(repo: Repository) -> Self {
        let (tx, rx) = mpsc::channel(LIMIT);
        tokio::spawn(run(repo, rx));
        Self {
            tx,
            verifying: Arc::default(),
            active: Arc::default(),
            rates: Arc::default(),
        }
    }

    pub fn withdraw(&self, worker: Identifier) -> Result<()> {
        let map = self.active.lock().map_err(|_| Error::Unavailable)?;
        for ((id, _, _), (_, flag)) in map.iter() {
            if *id == worker.as_uuid() {
                flag.store(true, Ordering::Release);
            }
        }
        Ok(())
    }

    pub async fn pull(
        &self,
        repo: &Repository,
        worker: Identifier,
        auth: Session,
        pull: RouterPull,
    ) -> Reply {
        let immediate = {
            // Concurrent verifications pipeline their independent SELECTs on
            // one connection. The last verifier drops it before waiting. The
            // matcher uses at most one more, leaving two permits for control.
            let db = {
                let mut verifying = self.verifying.lock().await;
                if let Some(db) = verifying.upgrade() {
                    db
                } else {
                    let db = Arc::new(repo.database.session().await?);
                    db.client.batch_execute("SET jit=off").await?;
                    *verifying = Arc::downgrade(&db);
                    db
                }
            };
            let Some(immediate) = repo.verify(&db, worker, &auth, &pull).await? else {
                return Ok(None);
            };
            let mut rates = self.rates.lock().map_err(|_| Error::Unavailable)?;
            rates.retain(|_, (at, _)| at.elapsed() < Duration::from_secs(1));
            let (_, count) = rates.entry(worker.as_uuid()).or_insert((Instant::now(), 0));
            if *count >= 128 {
                return Err(Error::Busy);
            }
            *count += 1;
            immediate || pull.wait_ms == 0
        };
        let key = (worker.as_uuid(), auth.epoch, pull.slot_index);
        let withdrawn = Arc::new(AtomicBool::new(false));
        let _registration = {
            let mut active = self.active.lock().map_err(|_| Error::Unavailable)?;
            if active.contains_key(&key)
                || active.iter().any(|((id, epoch, _), (request, _))| {
                    *id == key.0 && *epoch == key.1 && *request == pull.claim_request_id
                })
            {
                return Err(Error::Rejected);
            }
            active.insert(key, (pull.claim_request_id, withdrawn.clone()));
            Registration(self.active.clone(), key)
        };
        let deadline =
            (!immediate).then(|| Instant::now() + Duration::from_millis(pull.wait_ms.into()));
        let (reply, rx) = oneshot::channel();
        self.tx
            .try_send(Waiter {
                withdrawn,
                worker,
                auth,
                pull,
                deadline,
                reply,
            })
            .map_err(|_| Error::Busy)?;
        rx.await.map_err(|_| Error::Unavailable)?
    }
}

fn enqueue(waiting: &mut Vec<Waiter>, w: Waiter) {
    if waiting.len() >= LIMIT {
        let _ = w.reply.send(Err(Error::Busy));
    } else {
        waiting.push(w);
    }
}

fn expire(waiting: &mut Vec<Waiter>, immediate: bool) {
    for i in (0..waiting.len()).rev() {
        if !waiting[i].valid() || (immediate && waiting[i].deadline.is_none()) {
            let _ = waiting.swap_remove(i).reply.send(Ok(None));
        }
    }
}

async fn dispatch(
    repo: &Repository,
    waiting: &mut Vec<Waiter>,
    cursors: &mut HashMap<i16, Uuid>,
) -> Result<bool> {
    let mut db = repo.database.session().await?;
    let Some(choice) = repo.choose(&mut db.client, waiting, cursors).await? else {
        return Ok(false);
    };
    let w = waiting.swap_remove(choice.node.index);
    let result = repo.commit_choice(&mut db.client, &w, choice).await;
    let granted = matches!(result, Ok(Some(_)));
    let _ = w.reply.send(result);
    Ok(granted)
}

async fn run(repo: Repository, mut rx: mpsc::Receiver<Waiter>) {
    let mut waiting = Vec::new();
    let mut cursors = HashMap::new();
    let mut delay = 100;
    loop {
        expire(&mut waiting, false);
        if waiting.is_empty() {
            let Some(w) = rx.recv().await else { return };
            let batch = w.deadline.is_some_and(|until| {
                until.saturating_duration_since(Instant::now()) > Duration::from_millis(40)
            });
            enqueue(&mut waiting, w);
            delay = 100;
            if batch {
                tokio::time::sleep(Duration::from_millis(20)).await;
            }
        }
        while let Ok(w) = rx.try_recv() {
            enqueue(&mut waiting, w);
        }
        expire(&mut waiting, false);
        if waiting.is_empty() {
            continue;
        }
        match dispatch(&repo, &mut waiting, &mut cursors).await {
            Ok(true) => {
                delay = 100;
                tokio::task::yield_now().await;
                continue;
            }
            Err(error) => {
                for w in waiting.drain(..) {
                    let _ = w.reply.send(Err(error));
                }
                continue;
            }
            Ok(false) => {}
        }
        expire(&mut waiting, true);
        if let Some(end) = waiting.iter().filter_map(|w| w.deadline).min() {
            let sleep = end
                .saturating_duration_since(Instant::now())
                .min(Duration::from_millis(delay));
            match tokio::time::timeout(sleep, rx.recv()).await {
                Ok(Some(w)) => {
                    enqueue(&mut waiting, w);
                    delay = 100;
                }
                Ok(None) => return,
                Err(_) => delay = (delay * 2).min(500),
            }
        }
    }
}
