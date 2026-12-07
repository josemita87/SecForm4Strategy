"""Filings become messages keyed by accession, with their filing time as ISO 8601; a poll may ask for more pages.

Under test:
    sec-feature-pipeline/master-index/src/schemas.py
"""

from datetime import UTC, datetime

import pytest
import xxhash
from schemas import PollEvent, build_messages
from secform4strategy_clients.filings import FilingMessage
from secform4strategy_clients.records import Filing

LIVE = Filing('0001-23-000001', 'edgar/data/1/0001-23-000001.txt', datetime.fromisoformat('2023-03-22T21:52:41-04:00'))
INDEXED = Filing('0001-23-000002', 'edgar/data/2/0001-23-000002.txt', datetime(2023, 3, 22, tzinfo=UTC))


class TestBuildMessages:
    """One message per filing; the scraper reads it back with ``FilingMessage``."""

    def test_messages_are_keyed_by_a_hash_of_the_accession(self) -> None:
        message, *_ = build_messages([LIVE])
        assert message.key == xxhash.xxh64(LIVE.accession).hexdigest()

    def test_a_message_carries_the_filing_with_its_time_as_iso(self) -> None:
        message, *_ = build_messages([LIVE])
        assert message.body == {
            'accession': LIVE.accession,
            'file_path': LIVE.file_path,
            'filed_at': '2023-03-22T21:52:41-04:00',
        }
        assert datetime.fromisoformat(message.body['filed_at']) == LIVE.filed_at

    def test_a_master_index_filing_is_timed_at_utc_midnight(self) -> None:
        message, *_ = build_messages([INDEXED])
        assert message.body['filed_at'] == '2023-03-22T00:00:00Z'

    def test_every_filing_gets_its_own_message(self) -> None:
        assert len({message.key for message in build_messages([LIVE, INDEXED])}) == 2

    def test_a_message_round_trips_through_the_shared_model(self) -> None:
        message, *_ = build_messages([LIVE])
        assert FilingMessage.filing_of(message.body) == LIVE


class TestPollEvent:
    """The minute poll sends no pages and reads ``NUM_PAGES``; the catch-up asks for more."""

    def test_an_empty_event_asks_for_no_pages(self) -> None:
        assert PollEvent.model_validate({}).num_pages is None

    def test_the_catch_up_asks_for_its_pages(self) -> None:
        assert PollEvent.model_validate({'num_pages': 20}).num_pages == 20

    def test_other_scheduler_fields_are_ignored(self) -> None:
        assert PollEvent.model_validate({'num_pages': 3, 'source': 'scheduler'}).num_pages == 3

    @pytest.mark.parametrize('pages', [0, -1, '20', 2.5, True])
    def test_pages_must_be_a_positive_integer(self, pages: object) -> None:
        with pytest.raises(ValueError, match='num_pages'):
            PollEvent.model_validate({'num_pages': pages})
