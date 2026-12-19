from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from kf_oj.contracts.judging import Verdict
from kf_oj.modules.contests.models import ScheduledContest
from kf_oj.modules.contests.standings import Board
from kf_oj.modules.submissions.public import ContestAttempt


def test_partial_checker_score_stays_below_full_points():
    owner, version = uuid4(), uuid4()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    contest = ScheduledContest(format="oi", oi_scoring_mode="best", starts_at=start)
    attempt = ContestAttempt(owner, version, start, Verdict.WRONG_ANSWER, False, 0.99999, False)
    board = Board.project(contest, (version,), {owner: "entrant"}, (attempt,))
    row = board.row(owner)[1]
    assert row.score == row.cells[0].score == 0.99999
    assert row.cells[0].verdict == Verdict.WRONG_ANSWER


def test_frozen_attempt_count_is_independent_of_first_acceptance():
    owner, version = uuid4(), uuid4()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    cutoff = start + timedelta(minutes=30)
    contest = ScheduledContest(format="acm", participation_mode="individual", starts_at=start)
    accepted = ContestAttempt(owner, version, cutoff, Verdict.ACCEPTED, False, None, False)
    pending = replace(
        accepted, created_at=cutoff + timedelta(minutes=1), verdict=None, pending=True
    )

    def project(first):
        return Board.project(contest, (version,), {owner: "entrant"}, (first, pending), cutoff)

    board = project(accepted)
    assert board.snapshot() == project(replace(accepted, verdict=Verdict.WRONG_ANSWER)).snapshot()
    assert board.snapshot().rows[0].cells[0].pending == 2
    revealed = board.resolve().events[0].row.cells[0]
    assert revealed.solved and revealed.first_blood
    assert (revealed.attempts, revealed.pending, revealed.penalty_minutes) == (1, 0, 30)


def test_oi_score_verdict_and_tie_order_follow_one_attempt():
    owner, rival, version = uuid4(), uuid4(), uuid4()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    contest = ScheduledContest(format="oi", participation_mode="individual", starts_at=start)
    best = ContestAttempt(owner, version, start, Verdict.ACCEPTED, False, 100, False)
    last = replace(
        best, created_at=start + timedelta(minutes=3), verdict=Verdict.WRONG_ANSWER, score=40
    )
    middle = replace(last, account_id=rival, created_at=start + timedelta(minutes=2))
    ignored = replace(last, verdict=Verdict.COMPILATION_ERROR, score=0)
    names = {owner: "owner", rival: "rival"}

    contest.oi_scoring_mode = "best"
    board = Board.project(contest, (version,), names, (best, middle, last, ignored))
    cell = board.snapshot().rows[0].cells[0]
    assert (cell.score, cell.verdict) == (100, Verdict.ACCEPTED)
    contest.oi_scoring_mode = "last"
    board = Board.project(contest, (version,), names, (best, middle, last, ignored))
    first, second = board.snapshot().rows
    assert (first.account_id, second.account_id, second.rank) == (rival, owner, 2)
    assert first.score == second.score == 40
    assert board.resolve().final_ranks == (1, 2)
    assert second.cells[0].verdict == Verdict.WRONG_ANSWER
