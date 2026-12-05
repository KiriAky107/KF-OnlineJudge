"""Compose the outbox transport and the submissions-domain rejudge dispatcher."""

import sys

from kf_oj.infra.messaging.publisher import main as publish_outbox
from kf_oj.modules.problems.service import ProblemService
from kf_oj.modules.submissions.rejudge import RejudgeService
from kf_oj.workers.bootstrap import check_entrypoint


async def dispatch_rejudges(sessions, settings):
    problems = ProblemService(sessions, None, settings.judge_admission)
    await RejudgeService(sessions, problems, settings.judge_admission).dispatch()


def main() -> None:
    if len(sys.argv) > 1:
        check_entrypoint("outbox-publisher")
        return
    publish_outbox(dispatch=dispatch_rejudges)


if __name__ == "__main__":
    main()
