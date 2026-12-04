"""Domain constants for the inference microservice."""

from enum import Enum, StrEnum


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
