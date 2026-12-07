"""SEC Form 4 documents and the transaction record for the scraper microservice.

The document models are declared after the Form 4 XML schema. Pure data: each model mirrors one
element and keeps its raw text, stripped. Absent elements default to empty models, so a missing
branch reads as ``None`` values rather than failing the document; elements not declared here are
ignored. ``Trade`` is what the scraper publishes: one record per Form 4 transaction.
"""

import re
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

import xxhash
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    computed_field,
)
from pydantic_xml import BaseXmlModel, attr, element, wrapped

#: EDGAR's ``ACCEPTANCE-DATETIME`` stamp (``YYYYMMDDHHMMSS``, US/Eastern) as an aware datetime.
EdgarTimestamp = Annotated[
    datetime,
    BeforeValidator(
        lambda stamp: (
            datetime.strptime(stamp, '%Y%m%d%H%M%S').replace(tzinfo=ZoneInfo('America/New_York'))
            if isinstance(stamp, str)
            else stamp
        )
    ),
]

#: Codes and symbols as downstream joins expect them: stripped and upper-case.
Code = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True)]

#: An amount the filer left empty or absent, which reads as 0.
Number = Annotated[float, BeforeValidator(lambda v: v or 0.0)]

#: A checkbox the filer writes as '1'/'0' or 'true'/'false', unticked when empty or absent.
Flag = Annotated[bool, BeforeValidator(lambda v: v or False)]

#: Text the filer may leave empty, which reads as absent.
Text = Annotated[str | None, BeforeValidator(lambda v: v or None)]

#: A code the filer may leave empty, which reads as absent.
OptionalCode = Annotated[Code | None, BeforeValidator(lambda v: v or None)]

#: Direct or indirect ownership; a filer who reports neither is recorded as direct, as SEC's form defaults.
Ownership = Annotated[str, BeforeValidator(lambda v: v or 'D')]


def _symbol(ticker: str | None) -> str | None:
    """Return the filer's ticker cleaned up, or None for a placeholder or an empty one.

    Filers write symbols freehand: ``(SIRI)``, ``NASDAQ: AAPL``, ``BRK.B``, ``WLY/WLYB``. An exchange
    prefix and enclosing punctuation go, a one-letter share class is written after a dot however the
    filer separated it, and of several symbols the first is kept. A longer tail after a dash, such as
    ``AB-LEND``, is part of the symbol. Each price or broker adapter respells this for its own vendor.
    """
    if not ticker or ticker in {'NONE', 'N/A', 'NA', '-', '--', '---'}:
        return None
    first = re.split(r'[,;\s]+', ticker.rsplit(':', 1)[-1].strip(' ()[]*"\''))[0]
    # A dot or slash separates the share class; a tail longer than one letter is not a class, so it goes
    base, separator, share_class = first.replace('.', '/').partition('/')
    if separator:
        return (f'{base}.{share_class}' if len(share_class) == 1 else base) or None
    # Some filers write the class after a dash; a longer tail, or nothing before the dash, is not a class
    stem, _, tail = first.rpartition('-')
    return (f'{stem}.{tail}' if stem.isalnum() and len(tail) == 1 else first) or None


#: A trading symbol with any share class after a dot, or None where the filer wrote none.
Ticker = Annotated[Code | None, AfterValidator(_symbol)]


class Node(BaseXmlModel, search_mode='unordered'):
    """Base of every Form 4 element: children are matched by tag in any order."""

    model_config = ConfigDict(str_strip_whitespace=True)


class FootnoteRef(Node, tag='footnoteId'):
    """A reference from a value to a footnote."""

    id: str | None = attr(default=None)


class Value(Node):
    """A ``<value>`` wrapper and the footnotes attached to it."""

    value: str | None = element(default=None)
    footnotes: list[FootnoteRef] = element(default_factory=list)


class Issuer(Node):
    """The company whose securities were traded."""

    cik: str | None = element(tag='issuerCik', default=None)
    ticker: str | None = element(tag='issuerTradingSymbol', default=None)


class OwnerId(Node):
    """Who the reporting owner is."""

    cik: str | None = element(tag='rptOwnerCik', default=None)
    name: str | None = element(tag='rptOwnerName', default=None)


class Relationship(Node):
    """The reporting owner's relationship to the issuer (``'1'``/``'0'`` or ``'true'``/``'false'``)."""

    director: str | None = element(tag='isDirector', default=None)
    officer: str | None = element(tag='isOfficer', default=None)
    ten_percent_owner: str | None = element(tag='isTenPercentOwner', default=None)
    other: str | None = element(tag='isOther', default=None)


class ReportingOwner(Node):
    """An insider reporting the transactions."""

    id: OwnerId = element(tag='reportingOwnerId', default_factory=OwnerId)
    relationship: Relationship = element(tag='reportingOwnerRelationship', default_factory=Relationship)


class Coding(Node):
    """Transaction code, whether an equity swap was involved, and the footnotes attached to the coding."""

    code: str | None = element(tag='transactionCode', default=None)
    equity_swap: str | None = element(tag='equitySwapInvolved', default=None)
    footnotes: list[FootnoteRef] = element(default_factory=list)


class Amounts(Node):
    """Shares traded, price per share and direction."""

    shares: Value = element(tag='transactionShares', default_factory=Value)
    price: Value = element(tag='transactionPricePerShare', default_factory=Value)
    acquired_disposed: Value = element(tag='transactionAcquiredDisposedCode', default_factory=Value)


class Position(Node):
    """Shares owned after the transaction and whether directly or indirectly."""

    shares_owned: Value = wrapped(
        'postTransactionAmounts', element(tag='sharesOwnedFollowingTransaction', default_factory=Value)
    )
    ownership: Value = wrapped('ownershipNature', element(tag='directOrIndirectOwnership', default_factory=Value))


class Transaction(Position):
    """One reported transaction; both tables share this layout."""

    security_title: Value = element(tag='securityTitle', default_factory=Value)
    date: Value = element(tag='transactionDate', default_factory=Value)
    coding: Coding = element(tag='transactionCoding', default_factory=Coding)
    amounts: Amounts = element(tag='transactionAmounts', default_factory=Amounts)


class NonDerivativeTable(Node):
    """Common-stock transactions and holdings."""

    transactions: list[Transaction] = element(tag='nonDerivativeTransaction', default_factory=list)
    holdings: list[Position] = element(tag='nonDerivativeHolding', default_factory=list)


class DerivativeTable(Node):
    """Option, warrant and other derivative transactions and holdings."""

    transactions: list[Transaction] = element(tag='derivativeTransaction', default_factory=list)
    holdings: list[Position] = element(tag='derivativeHolding', default_factory=list)


class Footnote(Node, tag='footnote'):
    """A footnote's text, referenced by id."""

    id: str | None = attr(default=None)
    text: str | None = None


class OwnershipDocument(Node, tag='ownershipDocument'):
    """A Form 4 filing's XML document."""

    issuer: Issuer = element(tag='issuer', default_factory=Issuer)
    owners: list[ReportingOwner] = element(tag='reportingOwner', default_factory=list)
    aff10b5_one: str | None = element(tag='aff10b5One', default=None)
    non_derivative: NonDerivativeTable = element(tag='nonDerivativeTable', default_factory=NonDerivativeTable)
    derivative: DerivativeTable = element(tag='derivativeTable', default_factory=DerivativeTable)
    footnotes: list[Footnote] = wrapped('footnotes', element(tag='footnote', default_factory=list))


class Trade(BaseModel):
    """One insider transaction; pydantic coerces the filing's raw text, and ``model_dump(mode='json')`` is the record.

    The four relationship flags are inputs only: the record carries them as ``owner_code``.
    ``accession`` names the filing and ``position`` is the transaction's index in its table, so downstream
    steps can group transactions by filing and order them within it.
    """

    model_config = ConfigDict(frozen=True)

    link: str
    accepted_at: datetime = Field(description='When SEC accepted the filing, the moment it became public')
    derivative: bool
    accession: str
    position: int
    company_cik: Text = None
    ticker: Ticker = None
    insider_cik: Text = None
    insider_name: Text = None
    director: Flag = Field(False, exclude=True)
    officer: Flag = Field(False, exclude=True)
    ten_percent_owner: Flag = Field(False, exclude=True)
    other: Flag = Field(False, exclude=True)
    rule105b1: Flag = False
    shares: Number = 0
    acquired_disposed: OptionalCode = None
    price: Number = 0.0
    date: Text = None
    remaining_shares: Number = 0
    ownership: Ownership = 'D'
    coding: Text = None
    equity_swap: Flag = False
    direct_holding: float = 0.0
    indirect_holding: float = 0.0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def owner_code(self) -> str:
        """Relationship to the issuer as four bits: director, officer, 10% owner, other."""
        return ''.join(str(int(flag)) for flag in (self.director, self.officer, self.ten_percent_owner, self.other))

    @computed_field  # type: ignore[prop-decorator]
    @property
    def key(self) -> str:
        """Deterministic record key: the filing's accession, its table and the transaction's position in it.

        A filed accession never changes, so every redelivery of a transaction upserts the same row.
        """
        return xxhash.xxh64(f'{self.accession}:{int(self.derivative)}:{self.position}').hexdigest()


class Submission(BaseModel):
    """A filing's full EDGAR submission: when SEC accepted it, from the header, and its ownership document."""

    model_config = ConfigDict(frozen=True)

    accepted_at: EdgarTimestamp
    document: Annotated[
        OwnershipDocument,
        BeforeValidator(lambda xml: OwnershipDocument.from_xml(xml) if isinstance(xml, str | bytes) else xml),
    ]
