"""The queue contract for one SEC filing: master-index writes it, the scraper reads it back.

A body is JSON, so ``filed_at`` travels as ISO 8601 with the precision its source gives: the
current-filings feed's time for a live filing, the filing day for one read from a master index.
It must carry an offset: a naive time cannot be compared with the aware times consumers hold.
"""

from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict

from secform4strategy_clients.records import Filing


class FilingMessage(BaseModel):
    """One filing as it travels on a queue; ``model_dump(mode='json')`` is the body sent."""

    model_config = ConfigDict(frozen=True, extra='ignore')

    accession: str
    file_path: str
    filed_at: AwareDatetime

    @classmethod
    def of(cls, filing: Filing) -> 'FilingMessage':
        """Return the message carrying ``filing``.

        Args:
            filing: The filing to send.

        Returns:
            Its message.
        """
        return cls(accession=filing.accession, file_path=filing.file_path, filed_at=filing.filed_at)

    @classmethod
    def filing_of(cls, body: Any) -> Filing:
        """Return the filing a received body carries; a body that is not one raises ``ValidationError``.

        Args:
            body: The decoded JSON body of a received message.

        Returns:
            The filing it carries.
        """
        message = cls.model_validate(body)
        return Filing(message.accession, message.file_path, message.filed_at)
