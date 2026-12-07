"""A filing travels as a JSON body and is read back whole; its time must carry an offset.

Under test:
    packages/secform4strategy-clients/src/secform4strategy_clients/filings.py
"""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from secform4strategy_clients.filings import FilingMessage
from secform4strategy_clients.records import Filing

FILING = Filing('0001-23-000001', 'edgar/data/1/0001-23-000001.txt', datetime(2023, 3, 22, tzinfo=UTC))


class TestRoundTrip:
    """What ``of`` sends, ``filing_of`` reads back."""

    def test_a_filing_survives_the_body_it_travels_as(self) -> None:
        assert FilingMessage.filing_of(FilingMessage.of(FILING).model_dump(mode='json')) == FILING

    def test_the_time_travels_as_iso_8601(self) -> None:
        assert FilingMessage.of(FILING).model_dump(mode='json')['filed_at'] == '2023-03-22T00:00:00Z'

    def test_an_offset_is_kept_as_it_was_given(self) -> None:
        filed = datetime.fromisoformat('2023-03-22T21:52:41-04:00')
        body = FilingMessage.of(FILING._replace(filed_at=filed)).model_dump(mode='json')
        assert body['filed_at'] == '2023-03-22T21:52:41-04:00'
        assert FilingMessage.filing_of(body).filed_at == filed

    def test_fields_the_sender_added_are_ignored(self) -> None:
        body = FilingMessage.of(FILING).model_dump(mode='json') | {'source': 'scheduler'}
        assert FilingMessage.filing_of(body) == FILING


class TestRejected:
    """A body that is not a filing message raises, so the consumer can skip it."""

    def test_a_time_without_an_offset_is_rejected(self) -> None:
        body = FilingMessage.of(FILING).model_dump(mode='json') | {'filed_at': '2023-03-22T00:00:00'}
        with pytest.raises(ValidationError, match='filed_at'):
            FilingMessage.filing_of(body)

    def test_a_filing_timed_without_an_offset_is_never_sent(self) -> None:
        with pytest.raises(ValidationError, match='filed_at'):
            FilingMessage.of(FILING._replace(filed_at=datetime.fromisoformat('2023-03-22T00:00:00')))

    @pytest.mark.parametrize('missing', ['accession', 'file_path', 'filed_at'])
    def test_every_field_is_required(self, missing: str) -> None:
        body = {k: v for k, v in FilingMessage.of(FILING).model_dump(mode='json').items() if k != missing}
        with pytest.raises(ValidationError, match=missing):
            FilingMessage.filing_of(body)

    def test_a_body_that_is_not_a_mapping_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            FilingMessage.filing_of('0001-23-000001')
