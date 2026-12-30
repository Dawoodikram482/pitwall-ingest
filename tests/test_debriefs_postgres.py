"""The debrief store on a real Postgres: the claim is one writer per race."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine

from pitwall_ingest.adapters.db.debrief_store import PostgresDebriefStore
from pitwall_ingest.domain.debrief import STALE_AFTER, RaceRef
from tests.test_migrations import make_alembic_config

pytestmark = pytest.mark.postgres

NOW = datetime(2026, 11, 30, 20, 0, tzinfo=UTC)
QATAR = RaceRef(session_key=11446, meeting_key=1306, meeting_name="Qatar Grand Prix", year=2026)


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    config = make_alembic_config(database_url)
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    yield engine
    engine.dispose()
    command.downgrade(config, "base")


def test_claim_save_fail_round_trip(engine: Engine) -> None:
    store = PostgresDebriefStore(engine)

    claimed, go = store.claim(QATAR, NOW)
    assert go
    assert (claimed.status, claimed.attempts, claimed.updated_at) == ("writing", 1, NOW)
    assert store.claim(QATAR, NOW + timedelta(minutes=1)) == (claimed, False)

    failed = store.fail(QATAR.session_key, "x" * 5000, NOW)
    assert failed is not None
    assert failed.status == "failed"
    assert failed.error is not None
    assert len(failed.error) == 2000

    retried, go = store.claim(RaceRef(11446, None, "Qatar Grand Prix", 2026), NOW + timedelta(minutes=2))
    assert go
    assert (retried.attempts, retried.error, retried.race.meeting_key) == (2, None, 1306)

    saved = store.save(
        QATAR.session_key, title="T", markdown="# T\n", grounded=True, details={"llm": {"calls": 3}}, now=NOW
    )
    assert saved is not None
    assert (saved.status, saved.markdown, saved.details, saved.written_at) == (
        "draft",
        "# T\n",
        {"llm": {"calls": 3}},
        NOW,
    )
    assert store.claim(QATAR, NOW + timedelta(days=1))[1] is False
    assert store.fail(QATAR.session_key, "late", NOW) == saved
    assert store.claim(QATAR, NOW, force=True)[1] is True

    assert store.get(QATAR.session_key) is not None
    assert [d.race.session_key for d in store.season(2026)] == [11446]
    assert store.season(2025) == []
    assert store.get(1) is None
    assert store.save(1, title="T", markdown="m", grounded=None, details=None, now=NOW) is None
    assert store.fail(1, "e", NOW) is None


def test_an_abandoned_claim_can_be_taken_over(engine: Engine) -> None:
    store = PostgresDebriefStore(engine)
    store.claim(QATAR, NOW)

    assert store.claim(QATAR, NOW + STALE_AFTER)[1] is False
    assert store.claim(QATAR, NOW + STALE_AFTER + timedelta(seconds=1))[1] is True


def test_two_claims_at_once_give_one_writer(engine: Engine) -> None:
    store = PostgresDebriefStore(engine)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: store.claim(QATAR, NOW)[1], range(8)))

    assert results.count(True) == 1


def test_review_on_postgres(engine: Engine) -> None:
    from pitwall_ingest.domain.debrief import ReviewError

    store = PostgresDebriefStore(engine)
    store.claim(QATAR, NOW)
    store.save(QATAR.session_key, title="T", markdown="# Agent\n", grounded=True, details=None, now=NOW)
    later = NOW + timedelta(hours=1)

    edited = store.edit(QATAR.session_key, "# Person\n", later)
    assert (edited.markdown, edited.agent_markdown, edited.edited, edited.edited_at) == (
        "# Person\n",
        "# Agent\n",
        True,
        later,
    )
    approved = store.approve(QATAR.session_key, "dawood", later)
    assert (approved.status, approved.approved_by, approved.approved_at) == ("approved", "dawood", later)
    with pytest.raises(ReviewError):
        store.edit(QATAR.session_key, "no", later)
    assert store.fail(QATAR.session_key, "late", later) == approved
    reopened = store.reopen(QATAR.session_key, later)
    assert (reopened.status, reopened.approved_by, reopened.markdown) == ("draft", None, "# Person\n")
    with pytest.raises(LookupError):
        store.approve(1, "x", later)

    store.claim(QATAR, later, force=True)
    rewritten = store.save(
        QATAR.session_key, title="T", markdown="# New\n", grounded=True, details=None, now=later
    )
    assert rewritten is not None
    assert (rewritten.agent_markdown, rewritten.edited, rewritten.edited_at) == ("# New\n", False, None)


def test_the_migration_keeps_existing_drafts_as_the_agents_text(database_url: str) -> None:
    from sqlalchemy import text

    config = make_alembic_config(database_url)
    command.downgrade(config, "base")
    command.upgrade(config, "0004")
    engine = create_engine(database_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO debriefs (session_key, meeting_name, year, status, markdown) "
                "VALUES (7, 'Qatar Grand Prix', 2026, 'draft', '# Old\n')"
            )
        )
    command.upgrade(config, "head")
    found = PostgresDebriefStore(engine).get(7)
    assert found is not None
    assert (found.agent_markdown, found.edited) == ("# Old\n", False)
    PostgresDebriefStore(engine).approve(7, "dawood", NOW)
    command.downgrade(config, "0004")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT status FROM debriefs WHERE session_key = 7")).scalar() == "draft"
    engine.dispose()
    command.downgrade(config, "base")
