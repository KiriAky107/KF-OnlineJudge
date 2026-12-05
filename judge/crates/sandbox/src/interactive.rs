//! Worker-side relay for two independently authorized factory runs.
use crate::{
    artifacts::ArtifactRoot,
    factory::{FactoryBusy, FactoryClient},
    io::{StreamPipes, write_without_sigpipe},
    launcher::run::StreamEvent,
    rpc::{ClientStream, Executed},
    spec::{ExecutionProfile, ExecutionSpec},
};
use rustix::{
    fd::OwnedFd,
    fs::OFlags,
    io::Errno,
    pipe::{PipeFlags, pipe_with},
};
use std::{
    io,
    sync::{
        Mutex,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    thread,
    time::{Duration, Instant},
};

const DIRECTION_LIMIT: u64 = 64 * 1024 * 1024;
const IDLE_BUFFER: Duration = Duration::from_millis(250);
const TICK: Duration = Duration::from_millis(1);
static PAIR_SLOT: Mutex<()> = Mutex::new(());

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PairEnd {
    Contestant,
    Interactor,
    Idle,
    TrafficLimit,
    Cancelled,
}

pub struct Pair {
    pub contestant: (Executed, u32),
    pub interactor: (Executed, u32),
    pub end: PairEnd,
}

struct Direction {
    source: Option<OwnedFd>,
    destination: Option<OwnedFd>,
    buffer: [u8; 16384],
    start: usize,
    end: usize,
    bytes: u64,
}
impl Direction {
    fn new(source: OwnedFd, destination: OwnedFd) -> io::Result<Self> {
        for fd in [&source, &destination] {
            rustix::fs::fcntl_setfl(fd, OFlags::NONBLOCK)?;
        }
        Ok(Self {
            source: Some(source),
            destination: Some(destination),
            buffer: [0; 16384],
            start: 0,
            end: 0,
            bytes: 0,
        })
    }

    fn pump(&mut self) -> io::Result<bool> {
        let mut progress = false;
        if self.start == self.end
            && let Some(source) = &self.source
        {
            let count = self
                .buffer
                .len()
                .min((DIRECTION_LIMIT + 1 - self.bytes) as usize);
            match rustix::io::read(source, &mut self.buffer[..count]) {
                Ok(0) => {
                    self.source = None;
                    self.destination = None;
                }
                Ok(n) => {
                    self.bytes += n as u64;
                    self.start = 0;
                    self.end = n;
                    progress = true;
                }
                Err(Errno::AGAIN | Errno::INTR) => {}
                Err(error) => return Err(error.into()),
            }
        }
        if self.bytes <= DIRECTION_LIMIT && self.start < self.end {
            if let Some(destination) = &self.destination {
                match write_without_sigpipe(destination, &self.buffer[self.start..self.end]) {
                    Ok(n) => {
                        self.start += n;
                        progress |= n > 0;
                    }
                    Err(Errno::PIPE) => self.destination = None,
                    Err(Errno::AGAIN | Errno::INTR) => {}
                    Err(error) => return Err(error.into()),
                }
            } else {
                // A peer may stop reading before its verdict is available.
                // Keep counting without closing the producer's stdout early.
                self.start = self.end;
            }
        }
        Ok(progress)
    }
}

enum State {
    Ready(usize),
    Terminal { side: usize, clean: bool },
    Finished(usize),
}

fn relay(
    mut directions: [Direction; 2],
    states: mpsc::Receiver<State>,
    ready: &[AtomicBool; 2],
    deadline: Instant,
    idle_budget: Duration,
    cancellation: &AtomicBool,
) -> io::Result<PairEnd> {
    let mut last_activity = None;
    let mut started = [false; 2];
    let mut contestant_clean = false;
    loop {
        let a = directions[0].pump()?;
        let b = directions[1].pump()?;
        if directions
            .iter()
            .any(|direction| direction.bytes > DIRECTION_LIMIT)
        {
            return Ok(PairEnd::TrafficLimit);
        }
        let now = Instant::now();
        if a || b {
            last_activity = Some(now);
        }
        if cancellation.load(Ordering::Acquire) || now >= deadline {
            return Ok(PairEnd::Cancelled);
        }
        while let Ok(event) = states.try_recv() {
            match event {
                State::Ready(side) => started[side] = true,
                State::Terminal {
                    side: 0,
                    clean: true,
                } => contestant_clean = true,
                State::Finished(0) if contestant_clean => {}
                State::Terminal { side, .. } | State::Finished(side) => {
                    return Ok(if side == 0 {
                        PairEnd::Contestant
                    } else {
                        PairEnd::Interactor
                    });
                }
            }
        }
        if started == [true, true] {
            ready[0].store(true, Ordering::Release);
            ready[1].store(true, Ordering::Release);
            if now.duration_since(*last_activity.get_or_insert(now)) >= idle_budget {
                return Ok(PairEnd::Idle);
            }
        }
        if !a && !b {
            thread::sleep(TICK);
        }
    }
}

impl FactoryClient {
    pub fn execute_interactive<'a>(
        &self,
        contestant: (ExecutionSpec, &'a ArtifactRoot),
        interactor: (ExecutionSpec, &'a ArtifactRoot),
        deadline: Instant,
        cancellation: &AtomicBool,
    ) -> io::Result<Pair> {
        let invalid = || io::Error::other("invalid interactive sandbox pair");
        if interactor.0.profile != ExecutionProfile::RunInteractor
            || !matches!(
                contestant.0.profile,
                ExecutionProfile::Native | ExecutionProfile::JavaRun | ExecutionProfile::PythonRun
            )
            || contestant.0.run_id == interactor.0.run_id
        {
            return Err(invalid());
        }
        // Reserve a pair at a time from this Worker. The factory independently
        // enforces all per-run and aggregate limits, including other clients.
        let _slot = loop {
            if cancellation.load(Ordering::Acquire) || Instant::now() >= deadline {
                return Err(io::Error::new(
                    io::ErrorKind::Interrupted,
                    "interactive allocation cancelled",
                ));
            }
            match PAIR_SLOT.try_lock() {
                Ok(slot) => break slot,
                Err(std::sync::TryLockError::WouldBlock) => thread::sleep(TICK),
                Err(std::sync::TryLockError::Poisoned(_)) => return Err(invalid()),
            }
        };
        let idle_budget = Duration::from_micros(contestant.0.limits.cpu_time_us) + IDLE_BUFFER;
        let (user_input, to_user) = pipe_with(PipeFlags::CLOEXEC)?;
        let (from_user, user_output) = pipe_with(PipeFlags::CLOEXEC)?;
        let (judge_input, to_judge) = pipe_with(PipeFlags::CLOEXEC)?;
        let (from_judge, judge_output) = pipe_with(PipeFlags::CLOEXEC)?;
        let directions = [
            Direction::new(from_user, to_judge)?,
            Direction::new(from_judge, to_user)?,
        ];
        let (sender, states) = mpsc::channel();
        let stop = [AtomicBool::new(false), AtomicBool::new(false)];
        let ready = [AtomicBool::new(false), AtomicBool::new(false)];
        thread::scope(|scope| {
            let spawn = |side: usize,
                         (spec, publication): (ExecutionSpec, &'a ArtifactRoot),
                         pipes| {
                let sender = sender.clone();
                let stop = &stop[side];
                let ready = &ready[side];
                scope.spawn(move || {
                    let mut pipes = Some(pipes);
                    let mut notify = |event| {
                        match event {
                            StreamEvent::Ready => {
                                let _ = sender.send(State::Ready(side));
                                while !ready.load(Ordering::Acquire) {
                                    if stop.load(Ordering::Acquire) || Instant::now() >= deadline {
                                        return Err(io::Error::new(
                                            io::ErrorKind::Interrupted,
                                            "interactive start cancelled",
                                        ));
                                    }
                                    thread::sleep(TICK);
                                }
                            }
                            StreamEvent::Terminal { clean } => {
                                let _ = sender.send(State::Terminal { side, clean });
                            }
                        }
                        Ok(())
                    };
                    let allocation_deadline = deadline.min(Instant::now() + Duration::from_secs(2));
                    let result = loop {
                        let result = self.execute_once(
                            spec.clone(),
                            publication,
                            Some(deadline),
                            Some(stop),
                            Some(ClientStream {
                                pipes: &mut pipes,
                                notify: &mut notify,
                            }),
                        );
                        if stop.load(Ordering::Acquire)
                            || Instant::now() >= allocation_deadline
                            || !result.as_ref().err().is_some_and(|error| {
                                error
                                    .get_ref()
                                    .is_some_and(|cause| cause.is::<FactoryBusy>())
                            })
                        {
                            break result;
                        }
                        thread::sleep(Duration::from_millis(20));
                    };
                    let _ = sender.send(State::Finished(side));
                    result
                })
            };
            let user = spawn(
                0,
                contestant,
                StreamPipes {
                    input: user_input,
                    output: user_output,
                },
            );
            let judge = spawn(
                1,
                interactor,
                StreamPipes {
                    input: judge_input,
                    output: judge_output,
                },
            );
            let end = relay(
                directions,
                states,
                &ready,
                deadline,
                idle_budget,
                cancellation,
            );
            match end {
                Ok(PairEnd::Contestant) => stop[1].store(true, Ordering::Release),
                Ok(PairEnd::Interactor) => stop[0].store(true, Ordering::Release),
                _ => {
                    for flag in &stop {
                        flag.store(true, Ordering::Release);
                    }
                }
            }
            let user = user.join().map_err(|_| invalid())?;
            let judge = judge.join().map_err(|_| invalid())?;
            Ok(Pair {
                contestant: user?,
                interactor: judge?,
                end: end?,
            })
        })
    }
}
