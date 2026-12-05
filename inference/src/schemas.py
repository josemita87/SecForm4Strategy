"""Domain constants, vocabularies and records for the inference microservice."""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum, StrEnum
from typing import NamedTuple

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, computed_field
from secform4strategy_clients.ports import OrderType, Side, TimeInForce


class FeatureGroup(str, Enum):
    """References for the feature groups this service reads and writes.

    Members double as their feature-store reference strings, so they can be
    passed straight to the feature-store client and used as catalog keys.
    """

    BIR4 = 'bir4'
    RT4 = 'rt4'
    PREDICTIONS = 'predictions'


class Col(StrEnum):
    """Columns this service reads or writes."""

    KEY = 'key'
    TICKER = 'ticker'
    ACCEPTED_AT = 'accepted_at'
    PROBABILITY = 'probability'
    PCT_CHANGE = 'pct_change'
    ROW_KEY = 'row_key'
    PROBABILITY_CUTOFF = 'probability_cutoff'
    MODEL_VERSION = 'model_version'
    SOURCE = 'source'
    SCORED_AT = 'scored_at'
    RUN_ID = 'run_id'
    SHORTED = 'shorted'
    CLIENT_ORDER_ID = 'client_order_id'
    ORDER_OUTCOME = 'order_outcome'


class Source(StrEnum):
    """Which path scored a prediction."""

    LIVE = 'live'
    BATCH = 'batch'


class OrderOutcome(StrEnum):
    """What placing an order did."""

    SUBMITTED = 'submitted'
    PLACED_BEFORE = 'placed_before'
    #: The broker does not trade or short the symbol
    UNTRADABLE = 'untradable'
    REJECTED = 'rejected'
    #: Failed transiently and left for a rerun
    FAILED = 'failed'


class CloseSkip(StrEnum):
    """Why the closer placed no closing order for a lot."""

    NOT_DUE = 'not_due'
    #: A closing order was placed for the lot before
    CLOSING = 'closing'
    #: No open position in the symbol
    NO_POSITION = 'no_position'
    #: The position is on the side a closing order would take
    WRONG_SIDE = 'wrong_side'
    #: The position holds no shares beyond the older due lots and the pending closing orders
    CAPPED = 'capped'


class OrderStatus(StrEnum):
    """The Alpaca order statuses the closer tells apart; every other status is still working."""

    FILLED = 'filled'
    CANCELED = 'canceled'
    EXPIRED = 'expired'
    REJECTED = 'rejected'


@dataclass(frozen=True, slots=True)
class OrderSpec:
    """How an order is placed."""

    qty: float
    side: Side
    order_type: OrderType
    time_in_force: TimeInForce


class ScoringRun(NamedTuple):
    """Which path scored the rows, when, and the run's id where it has one."""

    source: Source
    scored_at: datetime
    run_id: str | None


class Prediction(BaseModel):
    """One BIR4 row scored by one model version on one path, with the order it led to.

    ``key`` is the same for every scoring of a row by one model on one source; the record with the latest
    ``scored_at`` per key is the current one. A short's client order id is its row key, so the Alpaca order joins on it.
    """

    model_config = ConfigDict(frozen=True, use_enum_values=True)

    row_key: str
    ticker: str
    accepted_at: AwareDatetime
    probability: float = Field(ge=0, le=1)
    probability_cutoff: float = Field(gt=0, lt=1)
    model_version: str
    source: Source
    scored_at: AwareDatetime
    #: The Lambda request id of a live run; None for a batch run
    run_id: str | None
    #: None when the row was not shorted
    order_outcome: OrderOutcome | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def key(self) -> str:
        """The record's identity: ``<source>|<model version>|<row key>``."""
        return f'{self.source}|{self.model_version}|{self.row_key}'

    @computed_field  # type: ignore[prop-decorator]
    @property
    def shorted(self) -> bool:
        """Whether the probability reached the cutoff."""
        return self.probability >= self.probability_cutoff

    @computed_field  # type: ignore[prop-decorator]
    @property
    def client_order_id(self) -> str | None:
        """The short's client order id, or None when the row was not shorted."""
        return self.row_key if self.shorted else None
