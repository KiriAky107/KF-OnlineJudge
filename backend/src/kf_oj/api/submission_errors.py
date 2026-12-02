from fastapi import HTTPException

from kf_oj.modules.submissions.public import AdmissionUnavailable

_ADMISSION_ERRORS = {
    "judge": (503, "judge admission unavailable"),
    "problem": (404, "problem version unavailable"),
    "language": (422, "submission language unavailable"),
}


def admission_http_error(error: AdmissionUnavailable) -> HTTPException:
    status, reason = _ADMISSION_ERRORS[error.reason]
    return HTTPException(status, reason)
