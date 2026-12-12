"""Domain constants and published records for the site publisher, with the data file name of each section."""

from datetime import UTC, date, datetime
from enum import Enum, StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, PlainSerializer
from secform4strategy_clients.records import RunStatus


class FeatureGroup(str, Enum):
    """References for the feature groups this service reads; members double as catalog keys."""

    RT4 = 'rt4'
    BT4 = 'bt4'
    BI4 = 'bi4'
    BIR4 = 'bir4'
    PREDICTIONS = 'predictions'


class Col(StrEnum):
    """Columns this service reads or writes."""

    KEY = 'key'
    TICKER = 'ticker'
    ACCEPTED_AT = 'accepted_at'
    LABEL_KNOWN_AT = 'label_known_at'
    INSIDER_CIK = 'insider_cik'
    INSIDER_NAME = 'insider_name'
    OWNER_CODE = 'owner_code'
    ACQUIRED_DISPOSED = 'acquired_disposed'
    DERIVATIVE = 'derivative'
    SHARES = 'shares'
    PRICE = 'price'
    VALUE = 'value'
    PROBABILITY = 'probability'
    ACTUAL = 'actual'
    DATE = 'date'
    CLOSE = 'close'
    DAY = 'day'
    STRATEGY = 'strategy'
    SPY = 'spy'
    INSIDERS = 'insiders'
    FIRST_ACCEPTED_AT = 'first_accepted_at'
    LAST_ACCEPTED_AT = 'last_accepted_at'
    ROW_KEY = 'row_key'
    SOURCE = 'source'
    SCORED_AT = 'scored_at'
    SHORTED = 'shorted'
    ORDER_OUTCOME = 'order_outcome'
    CLIENT_ORDER_ID = 'client_order_id'
    PROBABILITY_CUTOFF = 'probability_cutoff'
    NEXT_PRINT = 'next_print'
    MARKET_CAP = 'market_cap'
    SIC_GROUP = 'sic_group'
    OPEN = 'open'
    ENTRY = 'entry'
    MARK = 'mark'
    SHORT_RETURN = 'short_return'
    BENCHMARK = 'benchmark'
    BENCHMARK_RETURN = 'benchmark_return'
    EXCESS = 'excess'
    PRINT_FIELD = 'print_field'
    ENTRY_DAY = 'entry_day'
    PRINT_ENTRY = 'print_entry'
    MARK_DAY = 'mark_day'
    SIGNAL_RETURN = 'signal_return'


class Skip(StrEnum):
    """Why a finished live run scored nothing."""

    NO_SALE = 'no_sale'
    STALE = 'stale'


class OrderOutcome(StrEnum):
    """What placing a short's order did, as inference recorded it."""

    SUBMITTED = 'submitted'
    PLACED_BEFORE = 'placed_before'
    #: The broker does not trade or short the symbol
    UNTRADABLE = 'untradable'
    REJECTED = 'rejected'
    FAILED = 'failed'


class Section(StrEnum):
    """The site's data files, each written to ``data/<section>.json``."""

    LIVE = 'live'
    HEALTH = 'health'
    PORTFOLIO = 'portfolio'
    MODEL = 'model'
    EXPLORE = 'explore'
    PERFORMANCE = 'performance'


def file_name(section: Section) -> str:
    """Return a section's data file name.

    Args:
        section: The section.

    Returns:
        Its file name, such as ``live.json``.
    """
    return f'{section.value}.json'


class Mode(StrEnum):
    """What an invocation publishes: ``live`` after each live-score run, ``all`` on the 30-minute schedule."""

    ALL = 'all'
    LIVE = 'live'


#: The ``source`` of a prediction made by the live path, as inference records it.
LIVE_SOURCE = 'live'
#: Order outcomes that put a short on the book; the rest never reached a position.
PLACED_OUTCOMES = (OrderOutcome.SUBMITTED, OrderOutcome.PLACED_BEFORE)
#: Order outcomes that mean the broker would not short the symbol.
UNBORROWABLE_OUTCOMES = (OrderOutcome.UNTRADABLE, OrderOutcome.REJECTED)


class PrintField(StrEnum):
    """Which price of its day a filing's next print is: the 09:30 open or the 16:00 close."""

    OPEN = 'open'
    CLOSE = 'close'


#: Acquired-disposed code of a sale.
DISPOSED = 'D'
#: ``owner_code`` bits, in order: director, officer, 10% owner, other.
ROLES = ('Director', 'Officer', '10% Owner', 'Other')


def _aware(moment: datetime) -> datetime:
    """Reject a naive timestamp, whose zone the site could only guess.

    Args:
        moment: A timestamp.

    Returns:
        The timestamp, unchanged.

    Raises:
        ValueError: If it has no time zone.
    """
    if moment.tzinfo is None:
        raise ValueError(f'Timestamp {moment} has no time zone')
    return moment


#: A time-zone-aware timestamp, written as ISO 8601 UTC to the second, e.g. ``2026-11-23T15:02:11Z``.
UtcTime = Annotated[
    datetime,
    AfterValidator(_aware),
    PlainSerializer(lambda moment: moment.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ'), return_type=str),
]


class Record(BaseModel):
    """A published record: immutable, and NaN or infinity written as JSON ``null``."""

    model_config = ConfigDict(frozen=True, ser_json_inf_nan='null')


class DataFile(Record):
    """A data file's top-level record, stamped with when it was built."""

    generated_at: UtcTime


# live.json
class Step(Record):
    """One state the run entered: when, and how it ended."""

    name: str
    started_at: UtcTime
    stopped_at: UtcTime | None
    status: RunStatus


class OrderFill(Record):
    """The Alpaca order placed for a filing."""

    id: str
    status: str
    filled_avg_price: float | None


class Prediction(Record):
    """One row of inference's ``predictions`` output: its probability of a short winner and its order outcome.

    Both are None in runs from before the field was added.
    """

    key: str
    ticker: str
    accepted_at: UtcTime
    probability: float | None = None
    order_outcome: OrderOutcome | None = None


class LiveFiling(Prediction):
    """One scored row: its probability, whether it was shorted, and its order."""

    shorted: bool
    order: OrderFill | None


class Run(Record):
    """One live-score execution."""

    id: str
    status: RunStatus
    started_at: UtcTime
    stopped_at: UtcTime | None
    # From the output, or from the messages that started the run when the output names none
    tickers: tuple[str, ...]
    steps: tuple[Step, ...]
    error: str | None
    # Why the run scored nothing; None for runs that scored, are running or failed
    skip: Skip | None
    # The cutoff inference shorted at; None for runs that scored nothing, or predate the classifier
    probability_cutoff: float | None
    filings: tuple[LiveFiling, ...]


class Live(DataFile):
    """live.json."""

    probability_cutoff: float | None
    poller_enabled: bool
    runs: tuple[Run, ...]


# health.json
class Switches(Record):
    """What runs: the stack (the publisher itself runs only while it is on), the live poller, the weekly retrain."""

    stack: bool
    live_poller: bool
    weekly_retrain: bool


class QueueHealth(Record):
    """One queue's messages waiting and in flight, and its dead-letter queue's depth."""

    name: str
    depth: int
    in_flight: int
    dlq_depth: int | None


class LambdaHealth(Record):
    """One live Lambda's last hour."""

    name: str
    invocations_1h: int
    errors_1h: int
    p90_duration_ms: float | None


class RunCounts(Record):
    """Live-score runs of the last 24 hours by outcome; failed counts timeouts and aborts too."""

    succeeded: int
    failed: int
    running: int


class Retrain(Record):
    """The latest retrain execution and the state it is in, or ended in."""

    name: str
    status: RunStatus
    step: str | None
    started_at: UtcTime
    stopped_at: UtcTime | None


class ModelInfo(Record):
    """The model the live path trades with."""

    version: str
    trained_at: UtcTime
    git_sha: str


class Health(DataFile):
    """health.json."""

    switches: Switches
    queues: tuple[QueueHealth, ...]
    lambdas: tuple[LambdaHealth, ...]
    live_runs_24h: RunCounts
    retrain: Retrain | None
    model: ModelInfo | None


# portfolio.json
class AccountSummary(Record):
    """The account's balances and status."""

    equity: float
    cash: float
    buying_power: float
    status: str
    paper: bool


class Equity(Record):
    """The account's equity at one time."""

    t: UtcTime
    equity: float


class Position(Record):
    """One open position; a short has a negative quantity."""

    symbol: str
    qty: float
    avg_entry_price: float
    current_price: float | None
    market_value: float | None
    unrealized_pl: float | None
    unrealized_plpc: float | None


class Order(Record):
    """One order of any status."""

    id: str
    client_order_id: str
    symbol: str
    side: str
    qty: float | None
    status: str
    submitted_at: UtcTime | None
    filled_at: UtcTime | None
    filled_avg_price: float | None


class Portfolio(DataFile):
    """portfolio.json."""

    account: AccountSummary
    equity_history: tuple[Equity, ...]
    positions: tuple[Position, ...]
    orders: tuple[Order, ...]


# model.json
class Fold(Record):
    """One walk-forward fold: the chosen model's average precision against the fold's share of short winners."""

    fold: int
    model_ap: float
    base_rate: float


class Metric(Record):
    """A predictor's holdout ranking scores and the captured returns of the shorts it takes at the cutoff."""

    average_precision: float | None
    roc_auc: float | None
    precision: float | None
    short_return: float
    median_return: float | None
    trimmed_return: float | None
    n_shorts: int


class CutoffRow(Record):
    """The holdout shorts at one probability cutoff; the returns are null when none is taken."""

    cutoff: float
    n_shorts: int
    mean_return: float | None
    median_return: float | None


class CumulativePoint(Record):
    """Cumulative return by entry date: each short summed once, and the benchmark shorted over the same windows."""

    date: date
    strategy: float
    spy: float | None


class Importance(Record):
    """A feature's permutation importance: the fall in holdout average precision when it is shuffled."""

    feature: str
    importance: float


class ModelReport(DataFile):
    """model.json."""

    version: str
    trained_at: UtcTime
    git_sha: str
    params: dict[str, bool | int | float | str | None]
    train_rows: int
    test_rows: int
    test_start: UtcTime
    probability_cutoff: float
    label_return: float | None
    base_rate: float | None
    folds: tuple[Fold, ...]
    metrics: dict[str, Metric]
    cutoffs: tuple[CutoffRow, ...]
    cumulative: tuple[CumulativePoint, ...]
    importance: tuple[Importance, ...]


# explore.json
class Sale(Record):
    """One insider sale."""

    ticker: str
    insider: str | None
    role: str | None
    shares: float
    value: float
    accepted_at: UtcTime


class Cluster(Record):
    """A ticker sold by several insiders within the window."""

    ticker: str
    insiders: int
    value: float
    first_accepted_at: UtcTime
    last_accepted_at: UtcTime


class Explore(DataFile):
    """explore.json."""

    largest_sales_7d: tuple[Sale, ...]
    clusters_7d: tuple[Cluster, ...]


# performance.json
class Fill(Record):
    """One short the broker filled, against the score that asked for it."""

    ticker: str
    row_key: str
    probability: float
    entry_day: date
    print_field: PrintField
    entry: float
    print_entry: float
    mark: float
    short_return: float
    signal_return: float
    benchmark: str
    benchmark_return: float
    excess: float
    market_cap: float | None
    sic_group: str | None


class Aggregate(Record):
    """How a set of shorts did: equal-weighted, before and after its benchmark."""

    n: int
    mean_return: float | None
    median_return: float | None
    mean_excess: float | None
    median_excess: float | None
    winners: int
    beat_benchmark: int


class ScoreBand(Record):
    """Every scored row in one probability band, marked against its benchmark."""

    low: float
    high: float
    n: int
    mean_excess: float | None
    median_excess: float | None
    win_rate: float | None


class CutoffPoint(Record):
    """What a cutoff would have shorted, over every scored row and over the borrowable ones alone."""

    cutoff: float
    n: int
    mean_excess: float | None
    median_excess: float | None
    win_rate: float | None
    ci_low: float | None
    ci_high: float | None
    borrowable_n: int
    borrowable_mean_excess: float | None


class BorrowSplit(Record):
    """Signals at or above the live cutoff, split by what the broker did with them."""

    outcome: str
    n: int
    mean_excess: float | None
    median_excess: float | None


class CapBand(Record):
    """Every scored row in one market-capitalisation band."""

    label: str
    n: int
    mean_excess: float | None
    median_excess: float | None
    win_rate: float | None


class CalibrationBin(Record):
    """One tenth of probability: what the model said against what happened."""

    bin: float
    n: int
    mean_probability: float
    win_rate: float


class Coverage(Record):
    """How much of the window the report could price, and the day everything is marked at.

    The report is not built at all when no price could be downloaded, so there is always a day.
    ``marked_earlier`` counts the signals whose own last bar predates it, because the ticker stopped trading.
    """

    scored: int
    priced: int
    tickers: int
    marked_on: date
    marked_earlier: int
    window_days: int
    since: UtcTime


class Performance(DataFile):
    """performance.json."""

    coverage: Coverage
    probability_cutoff: float | None
    book: Aggregate
    fills: tuple[Fill, ...]
    bands: tuple[ScoreBand, ...]
    sweep: tuple[CutoffPoint, ...]
    borrow: tuple[BorrowSplit, ...]
    caps: tuple[CapBand, ...]
    calibration: tuple[CalibrationBin, ...]
