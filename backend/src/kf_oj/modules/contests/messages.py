"""Contest-only correspondence. The registered roster defines the private audience."""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert

from kf_oj.contracts.contests import ContestAnnouncement, ContestInbox, ContestMessage
from kf_oj.modules.identity.public import contest_account_profiles
from kf_oj.modules.teams.public import team_profiles

from .models import ContestEditorProblem, ContestEntrant, ContestMessageRead, ScheduledContest
from .models import ContestMessageRow as Message
from .public import ContestAccessDenied, require_contest_ip
from .schedule import ScheduleConflict, ScheduleUnavailable

PAGE_SIZE = 30


async def _access(db, identity, actor, key, ip, *, writing=False, moderate=False, asking=False):
    contest = await db.get(
        ScheduledContest, key, with_for_update={"read": True} if writing else None
    )
    if moderate or actor.is_administrator:
        await identity.require_administrator(db, actor)
    else:
        await identity.require_active_session(db, actor)
    if contest is None:
        raise ScheduleUnavailable
    now = datetime.now(UTC)
    require_contest_ip(contest, actor, ip, now)
    if now < contest.starts_at or (writing and now >= contest.ends_at):
        raise ContestAccessDenied("contest_not_running")
    if actor.is_administrator and not asking:
        return None
    entrant = await db.get(ContestEntrant, (actor.account_id, key))
    if entrant is None:
        raise ContestAccessDenied("contest_registration_required")
    return entrant


def _visible(key, entrant):
    scope = Message.contest_key == key
    if entrant is None:
        return scope
    personal = Message.author_id == entrant.account_id
    if entrant.team_id is not None:
        personal = or_(personal, Message.team_id == entrant.team_id)
    return and_(scope, or_(Message.public, personal))


async def inbox(schedules, actor, key, ip, *, summary, page, version_id, status, author, since):
    async with schedules.sessions.begin() as db:
        entrant = await _access(db, schedules.identity, actor, key, ip)
        visible = _visible(key, entrant)
        receipt = ContestMessageRead
        join = and_(receipt.message_id == Message.id, receipt.account_id == actor.account_id)
        answered = Message.reply.is_not(None)
        pending = ~Message.announcement & ~answered
        unread = (Message.announcement | answered) & receipt.revision.is_distinct_from(
            Message.revision
        )
        totals = await db.execute(
            select(
                func.count().filter(unread & Message.announcement),
                func.count().filter(unread & answered),
                func.count().filter(pending),
            )
            .select_from(Message)
            .outerjoin(receipt, join)
            .where(visible)
        )
        announcements, replies, waiting = totals.one()
        result = ContestInbox(
            messages=(),
            unread_announcements=announcements,
            unread_replies=replies,
            pending=waiting,
            more=False,
        )
        if summary:
            return result
        query = select(Message, unread.label("unread")).outerjoin(receipt, join).where(visible)
        if entrant is None:
            accounts, teams = contest_account_profiles(), team_profiles()
            query = (
                query.outerjoin(accounts, accounts.c.id == Message.author_id)
                .outerjoin(teams, teams.c.id == Message.team_id)
                .add_columns(accounts.c.username, teams.c.name)
            )
            if author:
                query = query.where(
                    or_(
                        accounts.c.username.icontains(author, autoescape=True),
                        teams.c.name.icontains(author, autoescape=True),
                    )
                )
        if version_id:
            query = query.where(Message.version_id == version_id)
        if since:
            query = query.where(Message.created_at >= since)
        if status:
            query = query.where(
                {
                    "announcements": Message.announcement,
                    "pending": pending,
                    "answered": answered,
                    "unread": unread,
                }[status]
            )
        rows = (
            await db.execute(
                query.order_by(Message.pinned.desc(), Message.updated_at.desc(), Message.id.desc())
                .offset(page * PAGE_SIZE)
                .limit(PAGE_SIZE + 1)
            )
        ).all()
        messages = tuple(
            ContestMessage(
                id=m.id,
                revision=m.revision,
                created_at=m.created_at,
                updated_at=m.updated_at,
                version_id=m.version_id,
                pinned=m.pinned,
                public=m.public,
                announcement=m.announcement,
                text=m.text,
                reply=m.reply,
                unread=is_unread,
                author=names[0] if names else None,
                team=names[1] if names else None,
            )
            for m, is_unread, *names in rows[:PAGE_SIZE]
        )
        return result.model_copy(update={"messages": messages, "more": len(rows) > PAGE_SIZE})


async def mark_read(schedules, actor, key, ip, refs):
    async with schedules.sessions.begin() as db:
        entrant = await _access(db, schedules.identity, actor, key, ip)
        rows = await db.execute(
            select(Message.id, Message.revision)
            .where(
                _visible(key, entrant),
                tuple_(Message.id, Message.revision).in_([(r.id, r.revision) for r in refs]),
                Message.announcement | Message.reply.is_not(None),
            )
            .order_by(Message.id)
        )
        values = [dict(account_id=actor.account_id, message_id=i, revision=r) for i, r in rows]
        if values:
            stmt = insert(ContestMessageRead).values(values)
            await db.execute(
                stmt.on_conflict_do_update(
                    index_elements=["account_id", "message_id"],
                    set_={"revision": stmt.excluded.revision},
                    where=ContestMessageRead.revision < stmt.excluded.revision,
                )
            )


async def post_message(schedules, actor, key, ip, body, *, reply_to=None):
    announcement = isinstance(body, ContestAnnouncement)
    moderate = announcement or reply_to is not None
    async with schedules.sessions.begin() as db:
        entrant = await _access(
            db,
            schedules.identity,
            actor,
            key,
            ip,
            writing=True,
            moderate=moderate,
            asking=not moderate,
        )
        if reply_to is None and body.version_id is not None:
            if not await db.get(ContestEditorProblem, (key, body.version_id)):
                raise ScheduleUnavailable
        edit = body.edit_id if announcement else reply_to
        if edit is not None:
            row = await db.scalar(
                select(Message)
                .where(
                    Message.id == edit,
                    Message.contest_key == key,
                    Message.announcement == announcement,
                )
                .with_for_update()
            )
            if row is None:
                raise ScheduleUnavailable
            if announcement:
                if row.revision != body.expected_revision:
                    raise ScheduleConflict("announcement_changed")
                row.text, row.pinned, row.version_id = body.text, body.pinned, body.version_id
            else:
                if row.reply is not None:
                    raise ScheduleConflict("already_answered")
                row.reply, row.public = body.text, body.public
            row.moderator_id = actor.account_id
            row.revision += 1
            row.updated_at = datetime.now(UTC)
            return row.id
        now = datetime.now(UTC)
        row = Message(
            id=uuid4(),
            contest_key=key,
            version_id=body.version_id,
            author_id=actor.account_id,
            team_id=entrant.team_id if entrant else None,
            announcement=announcement,
            public=announcement,
            pinned=announcement and body.pinned,
            text=body.text,
            revision=1,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        return row.id
