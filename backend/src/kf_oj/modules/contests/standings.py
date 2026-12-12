"""Official standings, frozen projections and ICPC-style reveal order."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from uuid import UUID

from sqlalchemy import select

from kf_oj.contracts.contests import (
    ContestProblemCell,
    ContestResolver,
    ContestReveal,
    ContestStandingRow,
    ContestStandings,
    ContestTeam,
)
from kf_oj.contracts.judging import Verdict
from kf_oj.modules.contests.models import ContestEditorProblem, ContestEntrant, ScheduledContest
from kf_oj.modules.contests.public import (
    ContestAccessDenied,
    hidden_contest_result,
    is_entrant,
    require_contest_ip,
)
from kf_oj.modules.identity.public import Principal, submission_account_names
from kf_oj.modules.submissions.public import ContestAttempt, contest_attempts

from .team_entries import contest_teams

IGNORED = {None, Verdict.COMPILATION_ERROR, Verdict.SYSTEM_ERROR, Verdict.CANCELLED}
CellKey = tuple[UUID, UUID]


async def contest_versions(db, key: str) -> tuple[UUID, ...]:
    return tuple(
        await db.scalars(
            select(ContestEditorProblem.version_id)
            .where(ContestEditorProblem.contest_key == key)
            .order_by(ContestEditorProblem.position)
        )
    )


async def require_standings_access(db, contest, principal, client_ip, now):
    if contest.public_standings:
        return
    require_contest_ip(contest, principal, client_ip, now)
    if not (
        principal is not None
        and (principal.is_administrator or await is_entrant(db, principal, contest.key))
    ):
        raise ContestAccessDenied("contest_standings_private")


@dataclass(frozen=True, slots=True)
class Cell:
    view: ContestProblemCell
    score_at: datetime | None


def _cell(contest, version, submissions, *, hidden=0, frozen=False, oi_hidden=False, blood=None):
    pending = sum(s.pending for s in submissions) + hidden
    shown = dict(version_id=version, pending=pending, frozen=frozen, first_blood=False)
    if oi_hidden:
        return Cell(
            ContestProblemCell(
                **shown,
                attempts=len(submissions) + hidden,
                solved=None,
                penalty_minutes=None,
                score=None,
                verdict=None,
            ),
            None,
        )

    if contest.format == "oi":
        score = 0
        score_at = None
        verdict = None
        for submission in submissions:
            if submission.score is None or submission.verdict in IGNORED:
                continue
            verdict = submission.verdict
            improves = submission.score > score
            if improves:
                score_at = submission.created_at
            if improves or contest.oi_scoring_mode == "last":
                score = submission.score
        return Cell(
            ContestProblemCell(
                **shown,
                attempts=len(submissions) + hidden,
                solved=None,
                penalty_minutes=None,
                score=score,
                verdict=verdict,
            ),
            score_at,
        )

    attempts = 0
    penalty = None
    verdict = None
    first_blood = False
    for submission in submissions:
        if submission.verdict is not None:
            verdict = submission.verdict
        if submission.verdict in IGNORED:
            continue
        attempts += 1
        if submission.verdict == Verdict.ACCEPTED:
            minutes = (submission.created_at - contest.starts_at).total_seconds() // 60
            penalty = int(minutes) + 20 * (attempts - 1)
            first_blood = submission is blood
            break
    return Cell(
        ContestProblemCell(
            **(shown | {"first_blood": first_blood}),
            attempts=attempts,
            solved=penalty is not None,
            penalty_minutes=penalty,
            score=None,
            verdict=verdict,
        ),
        None,
    )


@dataclass(slots=True)
class Board:
    contest: ScheduledContest
    versions: tuple[UUID, ...]
    names: dict[UUID, str]
    cells: dict[CellKey, list[ContestAttempt]]
    hidden: dict[CellKey, list[ContestAttempt]]
    first_bloods: dict[UUID, ContestAttempt]
    cutoff: datetime | None
    oi_hidden: bool
    teams: dict[UUID, ContestTeam] | None = None
    attempts: tuple[ContestAttempt, ...] = ()

    @classmethod
    async def load(cls, db, contest, now, *, cutoff=None, oi_hidden=False):
        versions = await contest_versions(db, contest.key)
        attempts = await contest_attempts(
            db,
            contest.key,
            contest.starts_at,
            min(contest.ends_at, now),
            scoring=contest.format == "oi" and not oi_hidden,
        )
        if contest.participation_mode == "team":
            teams = await contest_teams(db, contest.key)
            names = {team.id: team.name for team in teams.values()}
        else:
            teams = None
            entries = set(
                await db.scalars(
                    select(ContestEntrant.account_id).where(
                        ContestEntrant.contest_key == contest.key
                    )
                )
            )
            entries.update(s.account_id for s in attempts)
            names = await submission_account_names(db, entries) if entries else {}
        return cls.project(contest, versions, names, attempts, cutoff, oi_hidden, teams=teams)

    @classmethod
    def project(
        cls, contest, versions, names, attempts, cutoff=None, oi_hidden=False, *, teams=None
    ):
        cells = defaultdict(list)
        hidden = defaultdict(list)
        first_bloods = {}
        solved = set()
        for submission in attempts:
            entrant = submission.team_id if teams is not None else submission.account_id
            if entrant not in names:
                continue
            key = entrant, submission.version_id
            if key in solved:
                continue
            target = hidden if cutoff is not None and submission.created_at >= cutoff else cells
            target[key].append(submission)
            if contest.format == "acm" and submission.verdict == Verdict.ACCEPTED:
                first_bloods.setdefault(submission.version_id, submission)
                if target is cells:
                    solved.add(key)
        return cls(
            contest,
            versions,
            names,
            cells,
            hidden,
            first_bloods,
            cutoff,
            oi_hidden,
            teams,
            attempts,
        )

    def row(self, account_id):
        cells = []
        for version in self.versions:
            key = account_id, version
            hidden = len(self.hidden.get(key, ()))
            cells.append(
                _cell(
                    self.contest,
                    version,
                    self.cells.get(key, ()),
                    hidden=hidden,
                    frozen=hidden > 0,
                    oi_hidden=self.oi_hidden,
                    blood=self.first_bloods.get(version),
                )
            )
        visible = tuple(c.view for c in cells)
        values = {
            "account_id": account_id if self.teams is None else None,
            "username": self.names[account_id] if self.teams is None else None,
            "team": self.teams[account_id] if self.teams is not None else None,
            "rank": 0,
            "cells": visible,
        }
        if self.contest.format == "acm":
            solved = sum(c.solved for c in visible)
            penalty = sum(c.penalty_minutes or 0 for c in visible)
            return (-solved, penalty), ContestStandingRow(
                **values,
                solved=solved,
                penalty_minutes=penalty,
                score=None,
            )
        score = None if self.oi_hidden else round(sum(c.score for c in visible), 4)
        last_score = max(
            (c.score_at for c in cells if c.score_at is not None), default=self.contest.starts_at
        )
        return (-(score or 0), last_score), ContestStandingRow(
            **values,
            solved=None,
            penalty_minutes=None,
            score=score,
        )

    @staticmethod
    def rank(projected):
        ordered = sorted(
            projected.items(),
            key=lambda item: (
                item[1][0],
                item[1][1].team.name if item[1][1].team else item[1][1].username,
                item[0],
            ),
        )
        position = 1
        for _, tied in groupby(ordered, key=lambda item: item[1][0]):
            group = tuple(tied)
            for _, (_, row) in group:
                yield row.model_copy(update={"rank": position})
            position += len(group)

    def standings(self, rows):
        return ContestStandings(
            format=self.contest.format,
            participation_mode=self.contest.participation_mode,
            frozen=self.cutoff is not None,
            freeze_at=self.cutoff,
            version_ids=self.versions,
            rows=tuple(rows),
        )

    def snapshot(self) -> ContestStandings:
        return self.standings(self.rank({account: self.row(account) for account in self.names}))

    def resolve(self) -> ContestResolver:
        projected = {account: self.row(account) for account in self.names}
        rows = tuple(self.rank(projected))
        initial = self.standings(rows)
        events = []
        remaining = set(self.names)
        while remaining:
            position, row = next(
                (position, row)
                for position, row in reversed(tuple(enumerate(rows, 1)))
                if row_id(row) in remaining
            )
            entrant = row_id(row)
            candidates = [version for version in self.versions if (entrant, version) in self.hidden]
            if not candidates:
                remaining.remove(entrant)
                continue
            # Reveal the selected team's earliest still-hidden submission first.
            version = min(candidates, key=lambda v: self.hidden[entrant, v][0].created_at)
            key = entrant, version
            for submission in self.hidden.pop(key):
                self.cells[key].append(submission)
                if self.contest.format == "acm" and submission.verdict == Verdict.ACCEPTED:
                    break
            projected[entrant] = self.row(entrant)
            rows = tuple(self.rank(projected))
            new_position, revealed = next(
                (i, candidate)
                for i, candidate in enumerate(rows, 1)
                if row_id(candidate) == entrant
            )
            events.append(
                ContestReveal(
                    version_id=version,
                    from_position=position,
                    to_position=new_position,
                    row=revealed,
                )
            )
        return ContestResolver(initial=initial, events=tuple(events))


def row_id(row: ContestStandingRow) -> UUID:
    return row.team.id if row.team is not None else row.account_id


async def problem_progress(db, contest: ScheduledContest, principal: Principal, now: datetime):
    if now < contest.ends_at and contest.format == "oi" and not principal.is_administrator:
        return {}
    accepted = await contest_attempts(
        db,
        contest.key,
        contest.starts_at,
        contest.ends_at,
        scoring=False,
        account_id=principal.account_id,
    )
    result = {}
    for submission in accepted:
        if submission.verdict != Verdict.ACCEPTED:
            continue
        if not principal.is_administrator and hidden_contest_result(
            contest, submission.created_at, submission.upsolving, now
        ):
            continue
        if not submission.upsolving:
            result[submission.version_id] = "solved"
        else:
            result.setdefault(submission.version_id, "upsolved")
    return result
