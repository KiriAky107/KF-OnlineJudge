from fastapi import HTTPException

from kf_oj.modules.submissions.public import AdmissionUnavailable

_ADMISSION_ERRORS = {
    "judge": (503, "no ready judge worker"),
    "problem": (404, "problem version unavailable"),
    "language": (422, "submission language unavailable"),
    "interactive_self_test_unavailable": (400, "interactive_self_test_unavailable"),
}


def admission_http_error(error: AdmissionUnavailable) -> HTTPException:
    status, reason = _ADMISSION_ERRORS[error.reason]
    return HTTPException(status, reason)
