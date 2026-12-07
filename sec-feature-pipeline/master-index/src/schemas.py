"""Domain constants and records for the master-index microservice, and the messages it publishes."""

from collections.abc import Iterable
from typing import TYPE_CHECKING

import xxhash
from pydantic import BaseModel, ConfigDict, Field
from secform4strategy_clients.filings import FilingMessage
from secform4strategy_clients.records import KeyedMessage

if TYPE_CHECKING:
    from secform4strategy_clients.records import Filing

#: The SEC form this service discovers.
FORM_TYPE = '4'


class PollEvent(BaseModel):
    """The scheduler's event for one poll; the catch-up schedule sets ``num_pages`` to read further back."""

    model_config = ConfigDict(strict=True, frozen=True)

    num_pages: int | None = Field(None, gt=0)


def build_messages(filings: Iterable[Filing]) -> tuple[KeyedMessage, ...]:
    """Key filings as messages the scraper reads back with ``FilingMessage``.

    Args:
        filings: The filings to publish.

    Returns:
        One message per filing, keyed by a hash of its accession.
    """
    return tuple(
        KeyedMessage(xxhash.xxh64(filing.accession).hexdigest(), FilingMessage.of(filing).model_dump(mode='json'))
        for filing in filings
    )
