"""Official standings, frozen projections and ICPC-style reveal order."""

from bisect import bisect_left
from dataclasses import dataclass, field, replace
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
    freeze_at,
    is_entrant,
    require_contest_ip,
)
from kf_oj.modules.identity.public import Principal, submission_account_names
from kf_oj.modules.submissions.public import (
    ContestAttempt,
    contest_attempts,
    contest_problem_totals,
)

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


@dataclass(slots=True)
class Aggregate:
    """A single pass over attempts ordered by (created_at, id)."""

    attempts: int = 0
    pending: int = 0
    verdict: Verdict | None = None
    selected: ContestAttempt | None = None

    def add(self, contest, submission):
        if contest.format == "oi":
            self.pending += submission.pending
            self.attempts += 1
            if submission.score is None or submission.verdict in IGNORED:
                return
            if (
                self.selected is None
                or contest.oi_scoring_mode == "last"
                or submission.score > self.selected.score
            ):
                self.selected = submission
            return
        if self.selected is not None:
            return
        self.pending += submission.pending
        if submission.verdict is not None:
            self.verdict = submission.verdict
        if submission.verdict not in IGNORED:
            self.attempts += 1
            if submission.verdict == Verdict.ACCEPTED:
                self.selected = submission

    def cell(self, contest, version, hidden, oi_hidden, blood):
        oi = contest.format == "oi"
        chosen = self.selected
        penalty = None
        if not oi and chosen:
            minutes = (chosen.created_at - contest.starts_at).total_seconds() // 60
            penalty = int(minutes) + 20 * (self.attempts - 1)
        score = None
        verdict = self.verdict
        if oi and not oi_hidden:
            score = chosen.score if chosen else 0
            verdict = chosen.verdict if chosen else None
        return Cell(
            ContestProblemCell(
                version_id=version,
                pending=self.pending + hidden,
                frozen=hidden > 0,
                attempts=self.attempts + (hidden if oi else 0),
                first_blood=blood is not None and chosen is blood,
                solved=None if oi else chosen is not None,
                penalty_minutes=penalty,
                score=score,
                verdict=verdict,
            ),
            chosen.created_at if oi and not oi_hidden and chosen else None,
        )


@dataclass(slots=True)
class FrozenCell:
    first_at: datetime
    revealed: Aggregate
    count: int = 0


@dataclass(slots=True)
class Board:
    contest: ScheduledContest
    versions: tuple[UUID, ...]
    names: dict[UUID, str]
    cells: dict[CellKey, Aggregate]
    hidden: dict[CellKey, FrozenCell]
    first_bloods: dict[UUID, ContestAttempt]
    cutoff: datetime | None
    oi_hidden: bool
    teams: dict[UUID, ContestTeam] | None = None
    pending: bool = False
    individual: "Board | None" = None
    empty: dict[UUID, Cell] = field(init=False)

    def __post_init__(self):
        # Wire cells are immutable and can be shared by every unattempted row.
        self.empty = {
            version: Aggregate().cell(self.contest, version, 0, self.oi_hidden, None)
            for version in self.versions
        }

    @classmethod
    async def load(cls, db, contest, now, *, cutoff=None, oi_hidden=False, settlement=False):
        versions = await contest_versions(db, contest.key)
        teams = None
        entries = set()
        if contest.participation_mode == "team":
            teams = await contest_teams(db, contest.key)
        else:
            entries.update(
                await db.scalars(
                    select(ContestEntrant.account_id).where(
                        ContestEntrant.contest_key == contest.key
                    )
                )
            )
        board = cls(contest, versions, {}, {}, {}, {}, cutoff, oi_hidden, teams)
        if teams is not None:
            board.names = {team.id: team.name for team in teams.values()}
            if settlement:
                # Project both ratings from the same evaluation snapshot.
                board.individual = cls(contest, versions, {}, {}, {}, {}, None, False)
        async for submission in contest_attempts(
            db,
            contest.key,
            contest.starts_at,
            min(contest.ends_at, now),
            scoring=contest.format == "oi" and not oi_hidden,
        ):
            board.add(submission)
            if teams is None:
                entries.add(submission.account_id)
            elif (
                board.individual is not None
                and submission.team_id in teams
                and submission.verdict not in IGNORED
            ):
                entries.add(submission.account_id)
                board.individual.add(submission)
        if entries:
            (board.individual or board).names = await submission_account_names(db, entries)
        return board

    @classmethod
    def project(
        cls, contest, versions, names, attempts, cutoff=None, oi_hidden=False, *, teams=None
    ):
        board = cls(contest, versions, names, {}, {}, {}, cutoff, oi_hidden, teams)
        for submission in attempts:
            if (submission.team_id if teams is not None else submission.account_id) in names:
                board.add(submission)
        return board

    def add(self, submission):
        self.pending |= submission.pending
        entrant = submission.account_id
        if self.teams is not None:
            entrant = submission.team_id
            if entrant not in self.teams:
                return
        key = entrant, submission.version_id
        cell = self.cells.get(key)
        if cell is None:
            cell = self.cells[key] = Aggregate()
        if self.contest.format == "acm":
            if cell.selected:
                return
            if submission.verdict == Verdict.ACCEPTED:
                self.first_bloods.setdefault(submission.version_id, submission)
        if self.cutoff is not None and submission.created_at >= self.cutoff:
            if key not in self.hidden:
                self.hidden[key] = FrozenCell(submission.created_at, replace(cell))
            frozen = self.hidden[key]
            frozen.count += 1
            cell = frozen.revealed
        cell.add(self.contest, submission)

    def row(self, account_id):
        cells = []
        for version in self.versions:
            key = account_id, version
            cell = self.cells.get(key)
            if cell is None:
                cells.append(self.empty[version])
                continue
            frozen = self.hidden.get(key)
            cells.append(
                cell.cell(
                    self.contest,
                    version,
                    frozen.count if frozen else 0,
                    self.oi_hidden,
                    self.first_bloods.get(version),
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
        score = None if self.oi_hidden else sum(c.score for c in visible)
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
        # Only the revealed entrant changes ordering. Keep active entrants in a
        # second sorted list so finding the next reveal never scans the tail.
        order = [(projected[row_id(row)][0], self.names[row_id(row)], row_id(row)) for row in rows]
        waiting = {entrant for entrant, version in self.hidden if version in self.empty}
        active = [item for item in order if item[2] in waiting]
        while active:
            old = active.pop()
            entrant = old[2]
            position = bisect_left(order, old) + 1
            order.pop(position - 1)
            candidates = [v for v in self.versions if (entrant, v) in self.hidden]
            version = min(candidates, key=lambda v: self.hidden[entrant, v].first_at)
            key = entrant, version
            self.cells[key] = self.hidden.pop(key).revealed
            score, revealed = self.row(entrant)
            item = score, self.names[entrant], entrant
            new_position = bisect_left(order, item) + 1
            rank = bisect_left(order, (score,)) + 1
            revealed = revealed.model_copy(update={"rank": rank})
            order.insert(new_position - 1, item)
            if len(candidates) > 1:
                active.insert(bisect_left(active, item), item)
            events.append(
                ContestReveal(
                    version_id=version,
                    from_position=position,
                    to_position=new_position,
                    row=revealed,
                )
            )
        # The sorted keys include OI's last scoring time, which is not on the wire.
        final_ranks = []
        for _, tied in groupby(order, key=lambda item: item[0]):
            rank = len(final_ranks) + 1
            final_ranks.extend(rank for _ in tied)
        return ContestResolver(initial=initial, events=tuple(events), final_ranks=final_ranks)


def row_id(row: ContestStandingRow) -> UUID:
    return row.team.id if row.team is not None else row.account_id


async def problem_progress(
    db, contest: ScheduledContest, principal: Principal, now: datetime, versions
):
    entry = await db.get(ContestEntrant, (principal.account_id, contest.key))
    team_id = entry.team_id if entry else None
    include_board = contest.public_standings or principal.is_administrator or entry is not None
    concealed = contest.format == "oi" and now < contest.ends_at and not principal.is_administrator
    cutoff = None if principal.is_administrator else freeze_at(contest)
    totals = await contest_problem_totals(
        db,
        contest.key,
        contest.starts_at,
        contest.ends_at,
        now,
        principal.account_id,
        team_id=team_id,
        team_mode=contest.participation_mode == "team",
        cutoff=cutoff,
        include_board=include_board,
    )
    result = {}
    for version in versions:
        row = totals.get(version)
        status = "unsolved"
        if row and not concealed:
            if row.solved:
                status = "solved"
            elif row.upsolved:
                status = "upsolved"
        values = dict(status=status, attempted=bool(row and row.attempted))
        if include_board:
            values["attempts"] = row.attempts if row else 0
            if contest.format == "acm":
                values["passed"] = row.passed if row else 0
        if team_id:
            values["team_attempts"] = row.team_attempts if row else 0
            values["team_solved"] = bool(row and row.team_solved)
        result[version] = values
    return result
