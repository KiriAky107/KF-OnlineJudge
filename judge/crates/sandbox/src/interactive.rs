//! Worker-side relay for two independently authorized factory runs.
use crate::{
    artifacts::ArtifactRoot,
    factory::{FactoryBusy, FactoryClient},
    io::{StreamPipes, write_without_sigpipe},
    launcher::run::StreamEvent,
    rpc::{ClientStream, Executed},
    spec::{ExecutionProfile, ExecutionSpec},
};
use kf_contracts::judging::{
    InteractionDirection::{self, InteractorToUser, UserToInteractor},
    InteractionTurn, MAX_TRANSCRIPT_BYTES, MAX_TRANSCRIPT_TURNS,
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
    ContestantTrafficLimit,
    InteractorTrafficLimit,
    Cancelled,
}

pub struct Pair {
    pub contestant: (Executed, u32),
    pub interactor: (Executed, u32),
    pub end: PairEnd,
    pub transcript: Option<(Vec<InteractionTurn>, bool)>,
}

#[derive(Default)]
struct Transcript {
    pending: [Vec<u8>; 2],
    turns: Vec<InteractionTurn>,
    bytes: usize,
    truncated: bool,
}

impl Transcript {
    fn finish(&mut self, direction: InteractionDirection) {
        let pending = &mut self.pending[direction as usize];
        if !pending.is_empty() {
            pending.clear();
            self.record(direction, "�".as_bytes());
        }
    }

    fn record(&mut self, direction: InteractionDirection, bytes: &[u8]) {
        if bytes.is_empty() || self.truncated {
            return;
        }
        if self.turns.len() == MAX_TRANSCRIPT_TURNS || self.bytes == MAX_TRANSCRIPT_BYTES {
            self.truncated = true;
            return;
        }

        let pending = &mut self.pending[direction as usize];
        let mut joined;
        let bytes = if pending.is_empty() {
            bytes
        } else {
            joined = std::mem::take(pending);
            joined.extend_from_slice(bytes);
            &joined
        };
        // Only an incomplete suffix may become valid on the next write.
        let mut rest = bytes;
        while let Err(error) = std::str::from_utf8(rest) {
            rest = &rest[error.valid_up_to()..];
            if let Some(len) = error.error_len() {
                rest = &rest[len..];
            } else {
                pending.extend_from_slice(rest);
                break;
            }
        }
        let complete = &bytes[..bytes.len() - pending.len()];
        if complete.is_empty() {
            return;
        }
        let mut content = String::new();
        // PostgreSQL JSONB cannot store NUL.
        let decoded = String::from_utf8_lossy(complete);
        let chars = decoded.chars().map(|c| if c == '\0' { '�' } else { c });
        for c in chars {
            if self.bytes + c.len_utf8() > MAX_TRANSCRIPT_BYTES {
                self.truncated = true;
                break;
            }
            content.push(c);
            self.bytes += c.len_utf8();
        }
        self.turns.push(InteractionTurn {
            direction,
            content,
            truncated: self.truncated,
        });
    }
}

struct Direction {
    source: Option<OwnedFd>,
    destination: Option<OwnedFd>,
    buffer: [u8; 16384],
    start: usize,
    end: usize,
    bytes: u64,
    limit: u64,
}
impl Direction {
    fn new(source: OwnedFd, destination: OwnedFd, stdout_bytes: u64) -> io::Result<Self> {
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
            limit: stdout_bytes.min(DIRECTION_LIMIT),
        })
    }

    fn pump(&mut self, tap: Option<(&mut Transcript, InteractionDirection)>) -> io::Result<bool> {
        let mut progress = false;
        if self.start == self.end
            && let Some(source) = &self.source
        {
            let count = self
                .buffer
                .len()
                .min((self.limit + 1 - self.bytes) as usize);
            match rustix::io::read(source, &mut self.buffer[..count]) {
                Ok(0) => {
                    if let Some((transcript, direction)) = tap {
                        transcript.finish(direction);
                    }
                    self.source = None;
                    self.destination = None;
                    return Ok(false);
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
        if self.bytes <= self.limit && self.start < self.end {
            if let Some(destination) = &self.destination {
                match write_without_sigpipe(destination, &self.buffer[self.start..self.end]) {
                    Ok(n) => {
                        if let Some((transcript, direction)) = tap {
                            transcript.record(direction, &self.buffer[self.start..self.start + n]);
                        }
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
    mut transcript: Option<&mut Transcript>,
) -> io::Result<PairEnd> {
    let mut last_activity = None;
    let mut started = [false; 2];
    let mut contestant_clean = false;
    loop {
        let a = directions[0].pump(transcript.as_deref_mut().map(|tap| (tap, UserToInteractor)))?;
        let b = directions[1].pump(transcript.as_deref_mut().map(|tap| (tap, InteractorToUser)))?;
        if directions[1].bytes > directions[1].limit {
            return Ok(PairEnd::InteractorTrafficLimit);
        }
        if directions[0].bytes > directions[0].limit {
            return Ok(PairEnd::ContestantTrafficLimit);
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
        capture_transcript: bool,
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
            Direction::new(from_user, to_judge, contestant.0.limits.stdout_bytes)?,
            Direction::new(from_judge, to_user, interactor.0.limits.stdout_bytes)?,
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
            let mut transcript = capture_transcript.then(Transcript::default);
            let end = relay(
                directions,
                states,
                &ready,
                deadline,
                idle_budget,
                cancellation,
                transcript.as_mut(),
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
                transcript: transcript.map(|mut tap| {
                    // The relay may terminate before either pipe signals EOF.
                    tap.finish(UserToInteractor);
                    tap.finish(InteractorToUser);
                    (tap.turns, tap.truncated)
                }),
            })
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn transcript_decodes_interleaved_split_writes() -> io::Result<()> {
        let mut transcript = Transcript::default();
        let (source, writer) = pipe_with(PipeFlags::CLOEXEC)?;
        let (_reader, destination) = pipe_with(PipeFlags::CLOEXEC)?;
        let mut stream = Direction::new(source, destination, 16)?;
        for (i, byte) in "中".bytes().enumerate() {
            rustix::io::write(&writer, &[byte])?;
            stream.pump(Some((&mut transcript, UserToInteractor)))?;
            transcript.record(InteractorToUser, &"文".as_bytes()[i..=i]);
        }
        assert_eq!(transcript.turns.len(), 2);
        assert_eq!(transcript.turns[0].content, "中");
        assert_eq!(transcript.turns[1].content, "文");
        assert_eq!(transcript.bytes, 6);
        rustix::io::write(&writer, &[0xf0, 0x9f])?;
        stream.pump(Some((&mut transcript, UserToInteractor)))?;
        drop(writer);
        stream.pump(Some((&mut transcript, UserToInteractor)))?;
        assert_eq!(transcript.turns[2].content, "�");
        Ok(())
    }

    #[test]
    fn transcript_preserves_forward_order_and_caps_bytes_and_turns() -> io::Result<()> {
        let direction = || -> io::Result<_> {
            let (source, writer) = pipe_with(PipeFlags::CLOEXEC)?;
            let (reader, destination) = pipe_with(PipeFlags::CLOEXEC)?;
            Ok((Direction::new(source, destination, 4)?, writer, reader))
        };
        let (mut to_user, interactor, user_input) = direction()?;
        let (mut to_judge, user, judge_input) = direction()?;
        let mut transcript = Transcript::default();
        rustix::io::write(&interactor, b" 10\n")?;
        to_user.pump(Some((&mut transcript, InteractorToUser)))?;
        rustix::io::write(&user, b"! 7\n")?;
        to_judge.pump(Some((&mut transcript, UserToInteractor)))?;
        assert_eq!(transcript.turns[0].direction, InteractorToUser);
        assert_eq!(transcript.turns[0].content, " 10\n");
        assert_eq!(transcript.turns[1].direction, UserToInteractor);
        assert_eq!(transcript.turns[1].content, "! 7\n");
        let mut received = [0; 4];
        assert_eq!(rustix::io::read(&user_input, &mut received)?, 4);
        assert_eq!(&received, b" 10\n");
        assert_eq!(rustix::io::read(&judge_input, &mut received)?, 4);
        assert_eq!(&received, b"! 7\n");

        rustix::io::write(&interactor, b"x")?;
        to_user.pump(Some((&mut transcript, InteractorToUser)))?;
        assert!(to_user.bytes > to_user.limit);
        assert_eq!(to_judge.bytes, to_judge.limit);
        assert_eq!(transcript.turns.len(), 2);

        // Invalid UTF-8 expands to replacement characters and consumes the decoded byte budget.
        let bytes = [0xff; MAX_TRANSCRIPT_BYTES];
        transcript.record(InteractorToUser, &bytes);
        assert!(transcript.truncated);
        assert!(transcript.turns[2].truncated);
        assert!(transcript.turns[2].content.starts_with('�'));
        assert!((MAX_TRANSCRIPT_BYTES - 2..=MAX_TRANSCRIPT_BYTES).contains(&transcript.bytes));
        let bytes = transcript
            .turns
            .iter()
            .map(|turn| turn.content.len())
            .sum::<usize>();
        assert_eq!(bytes, transcript.bytes);
        transcript.record(UserToInteractor, b"more");
        assert_eq!(transcript.turns.len(), 3);

        let mut transcript = Transcript::default();
        for _ in 0..MAX_TRANSCRIPT_TURNS {
            transcript.record(InteractorToUser, b"\n");
        }
        assert!(!transcript.truncated);
        transcript.record(UserToInteractor, b"more");
        assert!(transcript.truncated);
        assert_eq!(transcript.turns.len(), MAX_TRANSCRIPT_TURNS);
        assert!(!transcript.turns.last().unwrap().truncated);
        Ok(())
    }
}
