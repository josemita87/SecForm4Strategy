"""A run reads the master index of every quarter it spans and keeps the filings of its window.

Under test:
    sec-feature-pipeline/master-index/src/main.py
"""

from datetime import UTC, date, datetime

from main import filed_since, quarters_between
from secform4strategy_clients.records import Filing

LIVE = Filing('0001-23-000001', 'edgar/data/1/0001-23-000001.txt', datetime.fromisoformat('2023-03-22T21:52:41-04:00'))
INDEXED = Filing('0001-23-000002', 'edgar/data/2/0001-23-000002.txt', datetime(2023, 3, 22, tzinfo=UTC))


class TestQuartersBetween:
    """The master indexes a run reads, from its first day's quarter to its last day's."""

    def test_one_day_is_its_own_quarter(self) -> None:
        assert quarters_between(date(2026, 11, 19), date(2026, 11, 19)) == ((2026, 4),)

    def test_a_week_across_new_year_reads_both_quarters(self) -> None:
        assert quarters_between(date(2025, 12, 29), date(2026, 1, 5)) == ((2025, 4), (2026, 1))

    def test_years_run_oldest_first_and_stop_at_the_end_quarter(self) -> None:
        quarters = quarters_between(date(2024, 1, 1), date(2025, 5, 2))
        assert quarters == ((2024, 1), (2024, 2), (2024, 3), (2024, 4), (2025, 1), (2025, 2))

    def test_a_start_after_the_end_reads_nothing(self) -> None:
        assert quarters_between(date(2026, 4, 1), date(2026, 3, 31)) == ()


class TestFiledSince:
    """A recent run keeps only the filings of its window."""

    def test_filings_before_the_window_are_dropped(self) -> None:
        assert filed_since([INDEXED], date(2023, 3, 23)) == []

    def test_the_first_day_of_the_window_is_kept(self) -> None:
        assert filed_since([INDEXED], date(2023, 3, 22)) == [INDEXED]

    def test_no_window_keeps_every_filing(self) -> None:
        assert filed_since([INDEXED, LIVE], None) == [INDEXED, LIVE]
