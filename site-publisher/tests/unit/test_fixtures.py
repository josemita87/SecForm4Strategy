"""The site's sample data files match the records the publisher writes.

The fixtures hold live account and score data, so they are not committed; ``scripts/sync_fixtures.sh pull``
copies them from the site bucket. Each test skips when its file has not been pulled.

Under test:
    site/fixtures/*.json against site-publisher/src/schemas.py
"""

from typing import TYPE_CHECKING

import pytest
from schemas import Explore, Health, Live, ModelReport, Performance, Portfolio, Section, file_name

from tests.paths import FIXTURES

if TYPE_CHECKING:
    from schemas import DataFile


@pytest.mark.parametrize(
    ('section', 'record'),
    [
        (Section.LIVE, Live),
        (Section.HEALTH, Health),
        (Section.PORTFOLIO, Portfolio),
        (Section.MODEL, ModelReport),
        (Section.EXPLORE, Explore),
        (Section.PERFORMANCE, Performance),
    ],
)
def test_fixture_validates(section: Section, record: type[DataFile]) -> None:
    if not (fixture := FIXTURES / file_name(section)).exists():
        pytest.skip(f'{fixture.name} not pulled; run scripts/sync_fixtures.sh pull')
    record.model_validate_json(fixture.read_bytes())
