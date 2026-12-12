"""performance.json: what the live scores have been worth, every signal marked against a benchmark short.

A signal's short runs from its filing's next print to the latest close the report could download. The
benchmark is the same short over the identical window in an index, so a market-wide move is taken out of
every number: an excess return is the signal's return minus its benchmark's. The window is a rolling
``days``, which is why every figure moves as new filings are scored and old ones leave.

The report never reads prices from the feature store. The live path stopped writing the prices table in
d0768df, so its last bar predates the live scores this report covers (docs/aws.md#prices).
"""

import itertools
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, NamedTuple

import numpy as np
import pandas as pd
from schemas import (
    LIVE_SOURCE,
    PLACED_OUTCOMES,
    UNBORROWABLE_OUTCOMES,
    Aggregate,
    BorrowSplit,
    CalibrationBin,
    CapBand,
    Col,
    Coverage,
    CutoffPoint,
    FeatureGroup,
    Fill,
    OrderOutcome,
    Performance,
    PrintField,
    ScoreBand,
)

if TYPE_CHECKING:
    import numpy.typing as npt
    from secform4strategy_clients.ports import MarketData, RecentRows
    from secform4strategy_clients.records import BrokerOrder

logger = logging.getLogger(__name__)

#: Columns read from the predictions feature group.
PREDICTION_COLUMNS = (
    Col.ROW_KEY,
    Col.TICKER,
    Col.PROBABILITY,
    Col.PROBABILITY_CUTOFF,
    Col.ORDER_OUTCOME,
    Col.SOURCE,
    Col.SCORED_AT,
)
#: Columns read from the live inference rows, which carry the entry print and the company context.
ROW_COLUMNS = (Col.KEY, Col.NEXT_PRINT, Col.MARKET_CAP, Col.SIC_GROUP)
#: Exchange whose wall clock the next print is scheduled on, as target builds it.
MARKET_TZ = 'America/New_York'
#: Hour and minute of a session's open in market time; a print at any other time names its close.
MARKET_OPEN = (9, 30)
#: Tenths of probability the calibration table reports.
CALIBRATION_BINS = 10
#: Values a bootstrap needs before its interval says anything.
MIN_BOOTSTRAP_VALUES = 3


class CapBandSpec(NamedTuple):
    """One market-capitalisation band: its label and its exclusive upper bound in dollars."""

    label: str
    high: float


class PerformanceSpec(NamedTuple):
    """How the report is built: its window, its benchmarks, its bands and its bootstrap."""

    days: int
    cutoffs: tuple[float, ...]
    bands: tuple[float, ...]
    caps: tuple[CapBandSpec, ...]
    benchmarks: Mapping[str, str]
    default_benchmark: str
    resamples: int
    random_state: int


def current(predictions: pd.DataFrame) -> pd.DataFrame:
    """Return the live path's latest scoring of each row, one row per predicted key.

    Args:
        predictions: Prediction records, one per scoring.

    Returns:
        The newest record per ``row_key``, for live scorings only.
    """
    live = predictions[predictions[Col.SOURCE] == LIVE_SOURCE]
    return live.sort_values(Col.SCORED_AT).drop_duplicates(subset=[Col.ROW_KEY], keep='last')


def print_field(moment: pd.Timestamp) -> str:
    """Return which of its day's prices a next print names.

    The comparison is made in market time. A 09:30 open is 14:30 UTC under eastern standard time and
    13:30 UTC under daylight saving, so a fixed UTC pair would read every summer open as a close.

    Args:
        moment: The next print.

    Returns:
        ``open`` for a session's open, ``close`` otherwise.
    """
    local = moment.tz_convert(MARKET_TZ) if moment.tzinfo else moment.tz_localize('UTC').tz_convert(MARKET_TZ)
    return PrintField.OPEN if (local.hour, local.minute) == MARKET_OPEN else PrintField.CLOSE


def entries(signals: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame:
    """Return the signals that have a price at their entry print, with that price.

    Args:
        signals: Scored rows carrying ``next_print``.
        prices: Daily open and close by ticker and date.

    Returns:
        The signals, with ``entry_day``, ``print_field`` and ``entry``.
    """
    dated = signals.assign(
        **{
            Col.ENTRY_DAY: signals[Col.NEXT_PRINT].dt.tz_localize(None).dt.normalize(),
            Col.PRINT_FIELD: signals[Col.NEXT_PRINT].map(print_field),
        }
    )
    merged = dated.merge(prices.rename(columns={Col.DATE: Col.ENTRY_DAY}), on=[Col.TICKER, Col.ENTRY_DAY], how='left')
    entry = np.where(merged[Col.PRINT_FIELD] == PrintField.OPEN, merged[Col.OPEN], merged[Col.CLOSE])
    return merged.assign(**{Col.ENTRY: entry}).drop(columns=[Col.OPEN, Col.CLOSE])


def marks(prices: pd.DataFrame) -> pd.DataFrame:
    """Return the latest close of every ticker and the day it was taken from.

    A ticker that halted or was delisted inside the window stops before the rest, so its day is its own.

    Args:
        prices: Daily open and close by ticker and date.

    Returns:
        The ``date`` and ``close`` of each ticker's last bar, indexed by ticker.
    """
    return prices.sort_values(Col.DATE).groupby(Col.TICKER)[[Col.DATE, Col.CLOSE]].last()


def benchmark_marks(benchmarks: pd.Series, days: pd.Series, prices: pd.DataFrame) -> pd.Series:
    """Return each benchmark's close on its signal's own mark day, so both legs span the same days.

    A signal whose last bar predates the rest is marked on that earlier day, and its benchmark is read
    at the last close at or before it rather than at the newest one.

    Args:
        benchmarks: The benchmark ticker of each signal.
        days: The day each signal is marked on.
        prices: Daily open and close by ticker and date.

    Returns:
        The benchmark close per signal, in the order given.
    """
    wanted = pd.DataFrame({Col.DATE: days.to_numpy(), Col.TICKER: benchmarks.to_numpy()})
    # merge_asof rejects a null key, and a signal with no mark day of its own is dropped later anyway
    asked = wanted[wanted[Col.DATE].notna()].sort_values(Col.DATE)
    found = pd.merge_asof(
        asked,
        prices[[Col.DATE, Col.TICKER, Col.CLOSE]].sort_values(Col.DATE),
        on=Col.DATE,
        by=Col.TICKER,
        direction='backward',
    )
    return found.set_axis(asked.index)[Col.CLOSE].reindex(wanted.index).set_axis(benchmarks.index)


def benchmark_of(sic_group: object, spec: PerformanceSpec) -> str:
    """Return the index a sector's shorts are measured against.

    Args:
        sic_group: The company's sector, or a missing value.
        spec: The benchmark per sector and the default.

    Returns:
        The benchmark ticker.
    """
    return spec.benchmarks.get(str(sic_group), spec.default_benchmark)


def returns(signals: pd.DataFrame, prices: pd.DataFrame, spec: PerformanceSpec) -> pd.DataFrame:
    """Return every signal that could be priced, with its short return, its benchmark's and the excess.

    A short gains when the price falls, so its return is ``(entry - mark) / entry``. The benchmark's leg
    uses the same print convention and the same two days, so the difference carries no market move. A
    signal whose own last bar predates the rest, because the ticker halted or was delisted, is marked on
    that earlier day, and its benchmark with it.

    Args:
        signals: Scored rows carrying ``next_print`` and ``sic_group``.
        prices: Daily open and close for the signals' tickers and for every benchmark.
        spec: The benchmark per sector and the default.

    Returns:
        One row per priced signal.
    """
    priced = entries(signals, prices)
    priced = priced.assign(**{Col.BENCHMARK: priced[Col.SIC_GROUP].map(lambda group: benchmark_of(group, spec))})
    latest = marks(prices)
    benchmark_entry = entries(
        priced[[Col.BENCHMARK, Col.NEXT_PRINT]].rename(columns={Col.BENCHMARK: Col.TICKER}), prices
    )[Col.ENTRY]
    mark_day = priced[Col.TICKER].map(latest[Col.DATE])
    benchmark_mark = benchmark_marks(priced[Col.BENCHMARK], mark_day, prices)
    priced = priced.assign(
        **{
            Col.MARK: priced[Col.TICKER].map(latest[Col.CLOSE]),
            Col.MARK_DAY: mark_day,
            Col.BENCHMARK_RETURN: 1 - benchmark_mark / benchmark_entry.to_numpy(),
        }
    )
    valid = priced[(priced[Col.ENTRY] > 0) & priced[Col.MARK].notna() & priced[Col.BENCHMARK_RETURN].notna()]
    short_return = 1 - valid[Col.MARK] / valid[Col.ENTRY]
    return valid.assign(
        **{Col.SHORT_RETURN: short_return, Col.EXCESS: short_return - valid[Col.BENCHMARK_RETURN]}
    ).reset_index(drop=True)


def _mean(values: pd.Series) -> float | None:
    """Return the mean, or None for an empty series.

    Args:
        values: The values.

    Returns:
        The mean.
    """
    return float(values.mean()) if len(values) else None


def _median(values: pd.Series) -> float | None:
    """Return the median, or None for an empty series.

    Args:
        values: The values.

    Returns:
        The median.
    """
    return float(values.median()) if len(values) else None


def _win_rate(values: pd.Series) -> float | None:
    """Return the share of values above zero, or None for an empty series.

    Args:
        values: The values.

    Returns:
        The share.
    """
    return float((values > 0).mean()) if len(values) else None


def aggregate(frame: pd.DataFrame) -> Aggregate:
    """Return how a set of shorts did, equal-weighted, before and after its benchmark.

    Args:
        frame: Priced signals.

    Returns:
        The summary.
    """
    return Aggregate(
        n=len(frame),
        mean_return=_mean(frame[Col.SHORT_RETURN]),
        median_return=_median(frame[Col.SHORT_RETURN]),
        mean_excess=_mean(frame[Col.EXCESS]),
        median_excess=_median(frame[Col.EXCESS]),
        winners=int((frame[Col.SHORT_RETURN] > 0).sum()),
        beat_benchmark=int((frame[Col.EXCESS] > 0).sum()),
    )


def bands(frame: pd.DataFrame, edges: Sequence[float]) -> tuple[ScoreBand, ...]:
    """Return the excess return of each probability band, lowest first.

    Args:
        frame: Priced signals.
        edges: The band boundaries, ascending; each band runs from one edge up to the next.

    Returns:
        One record per band.
    """
    return tuple(
        ScoreBand(
            low=low,
            high=high,
            n=len(excess := frame[frame[Col.PROBABILITY].between(low, high, inclusive='left')][Col.EXCESS]),
            mean_excess=_mean(excess),
            median_excess=_median(excess),
            win_rate=_win_rate(excess),
        )
        for low, high in itertools.pairwise(edges)
    )


def interval(
    excess: npt.NDArray[np.float64], resamples: int, generator: np.random.Generator
) -> tuple[float | None, float | None]:
    """Return the 95% bootstrap confidence interval of a mean, or None twice for fewer than three values.

    Args:
        excess: The excess returns.
        resamples: How many resamples to draw.
        generator: The random generator.

    Returns:
        The lower and upper bound.
    """
    if len(excess) < MIN_BOOTSTRAP_VALUES:
        return None, None
    means = generator.choice(excess, size=(resamples, len(excess)), replace=True).mean(axis=1)
    return float(np.quantile(means, 0.025)), float(np.quantile(means, 0.975))


def sweep(frame: pd.DataFrame, spec: PerformanceSpec) -> tuple[CutoffPoint, ...]:
    """Return what each candidate cutoff would have shorted, over every signal and over the borrowable ones.

    The borrowable column counts only signals the broker actually filled, so it is empty below the cutoff
    the live path was running: no order was attempted there, and whether those names could be borrowed is
    not known.

    Args:
        frame: Priced signals.
        spec: The cutoffs to try and the bootstrap settings.

    Returns:
        One record per cutoff, lowest first.
    """
    generator = np.random.default_rng(spec.random_state)
    points = []
    for cutoff in spec.cutoffs:
        at_or_above = frame[frame[Col.PROBABILITY] >= cutoff]
        excess = at_or_above[Col.EXCESS]
        borrowable = at_or_above[at_or_above[Col.ORDER_OUTCOME].isin(PLACED_OUTCOMES)][Col.EXCESS]
        low, high = interval(excess.to_numpy(dtype=float), spec.resamples, generator)
        points.append(
            CutoffPoint(
                cutoff=cutoff,
                n=len(excess),
                mean_excess=_mean(excess),
                median_excess=_median(excess),
                win_rate=_win_rate(excess),
                ci_low=low,
                ci_high=high,
                borrowable_n=len(borrowable),
                borrowable_mean_excess=_mean(borrowable),
            )
        )
    return tuple(points)


def borrow(frame: pd.DataFrame, cutoff: float | None) -> tuple[BorrowSplit, ...]:
    """Return the signals at or above the live cutoff, split by what the broker did with them.

    Args:
        frame: Priced signals.
        cutoff: The live probability cutoff, or None when no signal recorded one.

    Returns:
        One record per group: filled, refused by the broker, failed, and never ordered. The four groups
        partition the signals at or above the cutoff, so their counts add up to it.
    """
    if cutoff is None:
        return ()
    at_or_above = frame[frame[Col.PROBABILITY] >= cutoff]
    outcome = at_or_above[Col.ORDER_OUTCOME]
    groups = {
        'placed': at_or_above[outcome.isin(PLACED_OUTCOMES)],
        'unborrowable': at_or_above[outcome.isin(UNBORROWABLE_OUTCOMES)],
        'failed': at_or_above[outcome == OrderOutcome.FAILED],
        'not ordered': at_or_above[outcome.isna()],
    }
    return tuple(
        BorrowSplit(
            outcome=outcome, n=len(rows), mean_excess=_mean(rows[Col.EXCESS]), median_excess=_median(rows[Col.EXCESS])
        )
        for outcome, rows in groups.items()
    )


def caps(frame: pd.DataFrame, specs: Sequence[CapBandSpec]) -> tuple[CapBand, ...]:
    """Return the excess return of each market-capitalisation band, smallest first.

    Args:
        frame: Priced signals.
        specs: The bands, ascending by upper bound.

    Returns:
        One record per band.
    """
    bounds = (0.0, *(band.high for band in specs[:-1]))
    return tuple(
        CapBand(
            label=band.label,
            n=len(excess := frame[frame[Col.MARKET_CAP].between(low, band.high, inclusive='left')][Col.EXCESS]),
            mean_excess=_mean(excess),
            median_excess=_median(excess),
            win_rate=_win_rate(excess),
        )
        for low, band in zip(bounds, specs, strict=True)
    )


def calibration(frame: pd.DataFrame) -> tuple[CalibrationBin, ...]:
    """Return, per tenth of probability, what the model said against how often the short won.

    Args:
        frame: Priced signals.

    Returns:
        One record per occupied tenth, lowest first.
    """
    tenths = (frame[Col.PROBABILITY] * CALIBRATION_BINS).astype(int) / CALIBRATION_BINS
    return tuple(
        CalibrationBin(
            bin=float(tenth),
            n=len(rows),
            mean_probability=float(rows[Col.PROBABILITY].mean()),
            win_rate=float((rows[Col.EXCESS] > 0).mean()),
        )
        for tenth, rows in frame.groupby(tenths)
    )


def book(frame: pd.DataFrame, orders: Mapping[str, BrokerOrder]) -> pd.DataFrame:
    """Return the signals the broker filled, priced at the fill rather than at the print.

    A signal's own return runs from its filing's next print, which is what the model asked for. The account
    got the broker's fill price instead, so the book's return and excess are recomputed from it; the
    difference between the two is the slippage between the print and the fill.

    Args:
        frame: Priced signals.
        orders: Filled orders by the row key they were placed under.

    Returns:
        One row per filled short, highest score first, carrying both prices and both returns.
    """
    placed = frame[frame[Col.ROW_KEY].isin(orders)].sort_values(Col.PROBABILITY, ascending=False)
    fill_price = placed[Col.ROW_KEY].map(lambda key: orders[key].filled_avg_price)
    short_return = 1 - placed[Col.MARK] / fill_price
    return placed.assign(
        **{
            Col.PRINT_ENTRY: placed[Col.ENTRY],
            Col.SIGNAL_RETURN: placed[Col.SHORT_RETURN],
            Col.ENTRY: fill_price,
            Col.SHORT_RETURN: short_return,
            Col.EXCESS: short_return - placed[Col.BENCHMARK_RETURN],
        }
    )


def fills(filled: pd.DataFrame) -> tuple[Fill, ...]:
    """Return the published record of each filled short.

    Args:
        filled: The book, as ``book`` returns it.

    Returns:
        One record per filled short.
    """
    return tuple(
        Fill(
            ticker=row[Col.TICKER],
            row_key=row[Col.ROW_KEY],
            probability=row[Col.PROBABILITY],
            entry_day=row[Col.ENTRY_DAY].date(),
            print_field=PrintField(row[Col.PRINT_FIELD]),
            entry=row[Col.ENTRY],
            print_entry=row[Col.PRINT_ENTRY],
            mark=row[Col.MARK],
            short_return=row[Col.SHORT_RETURN],
            signal_return=row[Col.SIGNAL_RETURN],
            benchmark=row[Col.BENCHMARK],
            benchmark_return=row[Col.BENCHMARK_RETURN],
            excess=row[Col.EXCESS],
            market_cap=None if pd.isna(row[Col.MARKET_CAP]) else row[Col.MARKET_CAP],
            sic_group=None if pd.isna(row[Col.SIC_GROUP]) else row[Col.SIC_GROUP],
        )
        for _, row in filled.iterrows()
    )


def live_cutoff(signals: pd.DataFrame) -> float | None:
    """Return the probability cutoff the live path last recorded.

    Args:
        signals: Scored rows carrying ``probability_cutoff``.

    Returns:
        The cutoff, or None when no row recorded one.
    """
    recorded = signals.sort_values(Col.SCORED_AT)[Col.PROBABILITY_CUTOFF].dropna()
    return float(recorded.iloc[-1]) if len(recorded) else None


def filled_orders(orders: Iterable[BrokerOrder]) -> dict[str, BrokerOrder]:
    """Return the filled orders by the row key inference placed each one under.

    Args:
        orders: Orders of any status.

    Returns:
        The filled orders that carry a price, by client order id.
    """
    return {order.client_order_id: order for order in orders if order.filled_avg_price}


def build_performance(
    now: datetime,
    spec: PerformanceSpec,
    recent: RecentRows,
    market: MarketData,
    orders: Callable[[], Iterable[BrokerOrder]],
) -> Performance | None:
    """Read the window's live scores, mark them against their benchmarks and build performance.json.

    Args:
        now: When the report is built.
        spec: The window, the benchmarks, the bands and the bootstrap.
        recent: The feature store the predictions and inference rows are read from.
        market: Where the daily prices come from.
        orders: The broker's latest orders, which price the book at its fills.

    Returns:
        The report, or None when the window holds no live score.
    """
    since = now - timedelta(days=spec.days)
    signals = current(recent.read_since(FeatureGroup.PREDICTIONS, since, PREDICTION_COLUMNS))
    if signals.empty:
        logger.warning(f'No live prediction scored since {since}; performance.json left as it is')
        return None
    rows = recent.read_since(FeatureGroup.BIR4, since, ROW_COLUMNS)
    scored = signals.merge(rows, left_on=Col.ROW_KEY, right_on=Col.KEY, how='inner')
    if scored.empty:
        logger.warning(f'No scored row since {since} has an inference row; performance.json left as it is')
        return None
    prices = market.daily_prints(
        sorted({*scored[Col.TICKER], *spec.benchmarks.values(), spec.default_benchmark}),
        (since - timedelta(days=1)).date(),
    )
    if prices.empty:
        logger.warning(f'No price downloaded for any of {scored[Col.TICKER].nunique()} tickers; report left as it is')
        return None
    if missing := {*spec.benchmarks.values(), spec.default_benchmark} - set(prices[Col.TICKER]):
        logger.warning(f'No price for benchmark {sorted(missing)}; report left as it is')
        return None
    priced = returns(scored, prices, spec)
    cutoff = live_cutoff(signals)
    filled = book(priced, filled_orders(orders()))
    return Performance(
        generated_at=now,
        coverage=Coverage(
            scored=len(scored),
            priced=len(priced),
            tickers=int(prices[Col.TICKER].nunique()),
            marked_on=(newest := prices[Col.DATE].max()).date(),
            marked_earlier=int((priced[Col.MARK_DAY] < newest).sum()),
            window_days=spec.days,
            since=since,
        ),
        probability_cutoff=cutoff,
        book=aggregate(filled),
        fills=fills(filled),
        bands=bands(priced, spec.bands),
        sweep=sweep(priced, spec),
        borrow=borrow(priced, cutoff),
        caps=caps(priced, spec.caps),
        calibration=calibration(priced),
    )
