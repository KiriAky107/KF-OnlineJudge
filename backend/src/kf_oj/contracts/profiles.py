"""Read-only content shown on an account's profile."""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime

from kf_oj.contracts.contests import ContestRating
from kf_oj.contracts.identity import ProfileSectionVisibility, PublicProfile
from kf_oj.contracts.judging import WireModel
from kf_oj.contracts.learning import PublicTrainingListing
from kf_oj.contracts.submissions import SubmissionActivity


class ProfileNote(WireModel):
    problem_title: str
    note: str


class ProfileSubmission(WireModel):
    id: UUID
    problem_slug: str | None
    problem_title: str | None
    state: str
    verdict: str | None
    created_at: AwareDatetime


class ProfileAchievement(WireModel):
    kind: Literal["first_acceptance"]


class ProfileIdentity(PublicProfile, ProfileSectionVisibility):
    pass


class ProfileDetails(ProfileIdentity):
    is_owner: bool
    activity: SubmissionActivity
    contest_rating: ContestRating
    notes: tuple[ProfileNote, ...]
    recent_submissions: tuple[ProfileSubmission, ...]
    achievements: tuple[ProfileAchievement, ...]
    public_trainings: tuple[PublicTrainingListing, ...]
