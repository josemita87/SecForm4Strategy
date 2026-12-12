"""Which files an invocation publishes, and one failing file sparing the others.

Under test:
    site-publisher/src/publisher.py
"""

from datetime import UTC, datetime

import pytest
from publisher import due, publish
from schemas import Mode, RunCounts, Section


class MemorySite:
    """The site's data files in memory."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def read(self, name: str) -> bytes | None:
        return self.files.get(name)

    def write(self, name: str, body: bytes) -> None:
        self.files[name] = body


def at_minute(minute: int) -> datetime:
    return datetime(2026, 11, 23, 15, minute, tzinfo=UTC)


def fails() -> RunCounts:
    raise RuntimeError('source down')


#: The interval sections, as the handler configures them from spec.yaml.
EVERY_MINUTES = {Section.EXPLORE: 15, Section.PERFORMANCE: 30}
#: Both interval files already exist, so neither publishes off its interval.
PUBLISHED = {Section.EXPLORE: True, Section.PERFORMANCE: True}


class TestDue:
    """live publishes live.json; all publishes everything, an interval section on its interval or when absent."""

    def test_live_mode(self) -> None:
        assert due(Mode.LIVE, at_minute(15), PUBLISHED, EVERY_MINUTES) == (Section.LIVE,)

    def test_a_section_without_an_interval_always_publishes(self) -> None:
        assert set(due(Mode.ALL, at_minute(7), PUBLISHED, EVERY_MINUTES)) == set(Section) - set(EVERY_MINUTES)

    @pytest.mark.parametrize(('section', 'minute'), [(Section.EXPLORE, 45), (Section.PERFORMANCE, 30)])
    def test_an_interval_section_publishes_on_its_interval(self, section: Section, minute: int) -> None:
        assert section in due(Mode.ALL, at_minute(minute), PUBLISHED, EVERY_MINUTES)

    @pytest.mark.parametrize(('section', 'minute'), [(Section.EXPLORE, 7), (Section.PERFORMANCE, 15)])
    def test_an_interval_section_is_skipped_off_its_interval(self, section: Section, minute: int) -> None:
        assert section not in due(Mode.ALL, at_minute(minute), PUBLISHED, EVERY_MINUTES)

    @pytest.mark.parametrize('published', [{Section.EXPLORE: False}, {}])
    def test_a_missing_file_publishes_off_the_interval(self, published: dict[Section, bool]) -> None:
        assert Section.EXPLORE in due(Mode.ALL, at_minute(7), published, EVERY_MINUTES)


class TestPublish:
    """Each section is written on its own; only every section failing fails the invocation."""

    def test_one_failure_spares_the_others(self) -> None:
        site = MemorySite()
        outcomes = publish(
            {
                Section.LIVE: fails,
                Section.HEALTH: lambda: RunCounts(succeeded=1, failed=0, running=0),
                Section.MODEL: lambda: None,
            },
            site,
        )
        assert outcomes == {Section.LIVE: 'failed', Section.HEALTH: 'written', Section.MODEL: 'current'}
        assert site.files == {'health.json': b'{"succeeded":1,"failed":0,"running":0}'}

    def test_every_section_failing_raises(self) -> None:
        with pytest.raises(RuntimeError, match='No data file published'):
            publish({Section.LIVE: fails, Section.HEALTH: fails}, MemorySite())
