"""Read-only tool ports shared by the learning application and model adapter."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from pydantic import BaseModel

from kf_oj.contracts.learning_model import ReviewResourceName


@dataclass(frozen=True, slots=True)
class ReviewTool:
    arguments: type[BaseModel]
    load: Callable[[BaseModel], Awaitable[dict | None]]


ReviewResources = Mapping[ReviewResourceName, ReviewTool | Callable[[], Awaitable[str]]]
