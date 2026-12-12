"""performance.json: the live scores marked against their benchmark shorts, and aggregated.

Under test:
    site-publisher/src/performance.py
"""

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import NamedTuple

import numpy as np
import pandas as pd
import pytest
from performance import (
    CapBandSpec,
    PerformanceSpec,
    aggregate,
    bands,
    benchmark_marks,
    benchmark_of,
    book,
    borrow,
    build_performance,
    calibration,
    caps,
    current,
    entries,
    filled_orders,
    fills,
    interval,
    live_cutoff,
    marks,
    print_field,
    returns,
    sweep,
)
from schemas import Col, FeatureGroup, OrderOutcome, PrintField
from secform4strategy_clients.records import BrokerOrder

NOW = datetime(2026, 11, 25, 15, 0, tzinfo=UTC)
#: The market-capitalisation bands of spec.yaml, which caps zips against its own bounds.
SPEC_CAPS = (
    CapBandSpec('under $50M', 50_000_000),
    CapBandSpec('$50M to $300M', 300_000_000),
    CapBandSpec('$300M to $2B', 2_000_000_000),
    CapBandSpec('over $2B', 1e15),
)
SPEC = PerformanceSpec(
    days=30,
    cutoffs=(0.5, 0.7),
    bands=(0.0, 0.5, 1.01),
    caps=SPEC_CAPS,
    benchmarks={'Biotechnology': 'XBI'},
    default_benchmark='IWM',
    resamples=200,
    random_state=42,
)


class Signal(NamedTuple):
    """One scored row, as the predictions and inference groups hold it between them."""

    row_key: str
    ticker: str
    probability: float
    next_print: str
    sic_group: str | None = None
    market_cap: float | None = None
    order_outcome: str | None = None
    probability_cutoff: float | None = None
    source: str = 'live'
    scored_at: str = '2026-11-23T15:00:00Z'


class Bar(NamedTuple):
    """One daily print: a ticker's adjusted open and close of a day."""

    ticker: str
    date: str
    open: float
    close: float


def signals(*rows: Signal) -> pd.DataFrame:
    """Return the scored rows as a frame, with its two timestamp columns typed."""
    frame = pd.DataFrame([row._asdict() for row in rows])
    return frame.assign(
        next_print=pd.to_datetime(frame[Col.NEXT_PRINT], utc=True),
        scored_at=pd.to_datetime(frame[Col.SCORED_AT], utc=True),
    )


def prices(*bars: Bar) -> pd.DataFrame:
    """Return the daily prints as the market-data port returns them."""
    frame = pd.DataFrame([bar._asdict() for bar in bars], columns=list(Bar._fields))
    return frame.assign(date=pd.to_datetime(frame[Col.DATE]))


#: ACME falls from 100 to 90 while IWM falls from 200 to 198, so a short of ACME beats its benchmark.
#: HALT stops trading a day early, so it is marked on 23 November and its benchmark with it.
BARS = (
    Bar('ACME', '2026-11-23', 100.0, 102.0),
    Bar('ACME', '2026-11-24', 101.0, 90.0),
    Bar('HALT', '2026-11-23', 50.0, 48.0),
    Bar('IWM', '2026-11-23', 200.0, 201.0),
    Bar('IWM', '2026-11-24', 202.0, 198.0),
    Bar('XBI', '2026-11-23', 50.0, 51.0),
    Bar('XBI', '2026-11-24', 51.0, 52.0),
)
HALTED = Signal('k3', 'HALT', 0.8, '2026-11-23T14:30:00Z', market_cap=1.0e8, order_outcome=OrderOutcome.FAILED)
ACME = Signal('k1', 'ACME', 0.7, '2026-11-23T14:30:00Z', market_cap=4.0e8, order_outcome=OrderOutcome.SUBMITTED)


@dataclass
class MemoryRows:
    """The feature store's recent rows, one frame per feature group.

    Attributes:
        tables: The rows of each reference.
        calls: Every read, as (reference, since).
    """

    tables: dict[str, pd.DataFrame]
    calls: list[tuple[str, datetime]] = field(default_factory=list)

    def read_since(self, reference: str, since: datetime, columns: Iterable[str]) -> pd.DataFrame:
        self.calls.append((reference, since))
        kept = list(columns)
        if (frame := self.tables.get(reference)) is None:
            return pd.DataFrame(columns=kept)
        return frame[kept].reset_index(drop=True)


@dataclass
class MemoryMarket:
    """Daily prints held in memory; a ticker without a bar is simply absent, as a failed download is.

    Attributes:
        bars: Every bar the download can return.
        requests: Every ``daily_prints`` call, as (symbols, start).
    """

    bars: pd.DataFrame
    requests: list[tuple[list[str], date]] = field(default_factory=list)

    def price_histories(self, symbols: Iterable[str], starts: object = None) -> pd.DataFrame:
        raise NotImplementedError

    def daily_prints(self, symbols: Iterable[str], start: date, batch: int = 150) -> pd.DataFrame:
        self.requests.append((asked := list(symbols), start))
        return self.bars[self.bars[Col.TICKER].isin(asked)].reset_index(drop=True)


class TestCurrent:
    """Only the live path's scorings count, and only the newest of each row."""

    def test_keeps_the_newest_live_scoring_of_each_row(self) -> None:
        live = current(
            signals(
                Signal('k1', 'ACME', 0.4, '2026-11-23T14:30:00Z', scored_at='2026-11-23T15:00:00Z'),
                Signal('k1', 'ACME', 0.7, '2026-11-23T14:30:00Z', scored_at='2026-11-23T16:00:00Z'),
                Signal('k2', 'BIOX', 0.2, '2026-11-23T21:00:00Z', source='backfill'),
            )
        )
        assert list(live[Col.ROW_KEY]) == ['k1']
        assert list(live[Col.PROBABILITY]) == [0.7]


class TestPrintField:
    """09:30 in market time names a session's open, whatever that is in UTC that month."""

    @pytest.mark.parametrize(
        ('moment', 'named'),
        [
            # Daylight saving: the open is 13:30 UTC and the close 20:00 UTC
            ('2026-06-15T13:30:00Z', PrintField.OPEN),
            ('2026-06-15T20:00:00Z', PrintField.CLOSE),
            # Standard time: the same session is an hour later in UTC
            ('2026-11-23T14:30:00Z', PrintField.OPEN),
            ('2026-11-23T21:00:00Z', PrintField.CLOSE),
            # A summer print at the winter open's UTC time is 10:30 in market time, so it is not an open
            ('2026-06-15T14:30:00Z', PrintField.CLOSE),
            ('2026-11-23T14:31:00Z', PrintField.CLOSE),
        ],
    )
    def test_names_the_day_s_price_in_market_time(self, moment: str, named: PrintField) -> None:
        assert print_field(pd.Timestamp(moment)) == named

    def test_a_naive_timestamp_is_read_as_utc(self) -> None:
        assert print_field(pd.Timestamp('2026-11-23 14:30')) == PrintField.OPEN
        assert print_field(pd.Timestamp('2026-06-15 13:30')) == PrintField.OPEN


class TestEntriesAndMarks:
    """An entry is its print's price of its day; a mark is the latest close downloaded."""

    def test_entry_follows_the_print_field(self) -> None:
        priced = entries(signals(ACME, Signal('k2', 'ACME', 0.3, '2026-11-23T21:00:00Z')), prices(*BARS))
        assert list(priced[Col.ENTRY]) == [100.0, 102.0]
        assert list(priced[Col.ENTRY_DAY]) == [pd.Timestamp('2026-11-23')] * 2

    def test_marks_are_each_ticker_s_own_last_close(self) -> None:
        latest = marks(prices(*BARS))
        assert latest.loc['ACME', Col.CLOSE] == 90.0
        assert latest.loc['ACME', Col.DATE] == pd.Timestamp('2026-11-24')
        assert latest.loc['IWM', Col.CLOSE] == 198.0
        # HALT stopped a day early, so its mark day is its own rather than the newest downloaded
        assert latest.loc['HALT', Col.CLOSE] == 48.0
        assert latest.loc['HALT', Col.DATE] == pd.Timestamp('2026-11-23')


class TestBenchmarkMarks:
    """A benchmark is read on its signal's own mark day, so both legs of an excess span the same days."""

    def test_an_earlier_mark_day_reads_the_benchmark_at_that_day(self) -> None:
        days = pd.Series([pd.Timestamp('2026-11-24'), pd.Timestamp('2026-11-23')])
        found = benchmark_marks(pd.Series(['IWM', 'IWM']), days, prices(*BARS))
        assert found.tolist() == [198.0, 201.0]

    def test_a_day_before_the_first_bar_has_no_mark(self) -> None:
        found = benchmark_marks(pd.Series(['IWM']), pd.Series([pd.Timestamp('2026-11-20')]), prices(*BARS))
        assert pd.isna(found.iloc[0])

    def test_a_signal_without_a_mark_day_is_nan_rather_than_an_error(self) -> None:
        days = pd.Series([pd.NaT, pd.Timestamp('2026-11-24')])
        found = benchmark_marks(pd.Series(['IWM', 'IWM']), days, prices(*BARS))
        assert pd.isna(found.iloc[0])
        assert found.iloc[1] == 198.0

    def test_the_caller_s_order_and_index_are_kept(self) -> None:
        index = [5, 2, 9]
        benchmarks = pd.Series(['IWM', 'XBI', 'IWM'], index=index)
        days = pd.Series([pd.Timestamp('2026-11-24'), pd.Timestamp('2026-11-23'), pd.NaT], index=index)
        found = benchmark_marks(benchmarks, days, prices(*BARS))
        assert list(found.index) == index
        assert found.loc[5] == 198.0
        assert found.loc[2] == 51.0
        assert pd.isna(found.loc[9])


class TestBenchmarkOf:
    """A sector's index, or the default for a sector with none and for a missing one."""

    @pytest.mark.parametrize('sector', ['Biotechnology'])
    def test_mapped_sector(self, sector: str) -> None:
        assert benchmark_of(sector, SPEC) == 'XBI'

    @pytest.mark.parametrize('sector', ['Software', None, float('nan')])
    def test_unknown_or_missing_sector_falls_back(self, sector: object) -> None:
        assert benchmark_of(sector, SPEC) == 'IWM'


class TestReturns:
    """A short gains when the price falls, and its excess takes its benchmark's own short out."""

    def test_falling_price_is_a_gain_above_its_benchmark(self) -> None:
        priced = returns(signals(ACME), prices(*BARS), SPEC)
        row = priced.iloc[0]
        assert row[Col.ENTRY] == 100.0
        assert row[Col.MARK] == 90.0
        # (entry - mark) / entry
        assert row[Col.SHORT_RETURN] == pytest.approx(0.1)
        # IWM over the same two days: 1 - 198 / 200
        assert row[Col.BENCHMARK] == 'IWM'
        assert row[Col.BENCHMARK_RETURN] == pytest.approx(0.01)
        assert row[Col.EXCESS] == pytest.approx(0.09)

    def test_a_sector_is_marked_against_its_own_index(self) -> None:
        priced = returns(signals(ACME._replace(sic_group='Biotechnology')), prices(*BARS), SPEC)
        assert priced.iloc[0][Col.BENCHMARK] == 'XBI'
        # XBI rises from 50 to 52, so its short loses: 1 - 52 / 50
        assert priced.iloc[0][Col.BENCHMARK_RETURN] == pytest.approx(-0.04)

    def test_a_halted_ticker_is_marked_against_the_same_two_days(self) -> None:
        priced = returns(signals(ACME, HALTED), prices(*BARS), SPEC)
        halted = priced[priced[Col.TICKER] == 'HALT'].iloc[0]
        assert halted[Col.MARK_DAY] == pd.Timestamp('2026-11-23')
        assert halted[Col.MARK] == 48.0
        # IWM is read on 23 November too, where it rose from 200 to 201, so its short lost
        assert halted[Col.BENCHMARK_RETURN] == pytest.approx(-0.005)
        assert halted[Col.SHORT_RETURN] == pytest.approx(0.04)
        assert halted[Col.EXCESS] == pytest.approx(0.045)
        # The ticker that traded to the end keeps the newest day
        assert priced[priced[Col.TICKER] == 'ACME'].iloc[0][Col.MARK_DAY] == pd.Timestamp('2026-11-24')

    def test_a_ticker_without_a_price_is_dropped(self) -> None:
        priced = returns(signals(ACME, Signal('k2', 'NONE', 0.6, '2026-11-23T14:30:00Z')), prices(*BARS), SPEC)
        assert list(priced[Col.ROW_KEY]) == ['k1']


class TestAggregate:
    """Equal-weighted counts of what a set of shorts did."""

    def test_counts_winners_and_benchmark_beaters(self) -> None:
        frame = pd.DataFrame({Col.SHORT_RETURN: [0.1, -0.2, 0.3], Col.EXCESS: [0.05, -0.3, -0.01]})
        summary = aggregate(frame)
        assert (summary.n, summary.winners, summary.beat_benchmark) == (3, 2, 1)
        assert summary.mean_return == pytest.approx(0.0666667)
        assert summary.median_return == pytest.approx(0.1)

    def test_an_empty_set_reports_no_averages(self) -> None:
        summary = aggregate(pd.DataFrame({Col.SHORT_RETURN: [], Col.EXCESS: []}))
        assert (summary.n, summary.mean_return, summary.median_excess) == (0, None, None)


class TestBands:
    """The probability bands partition the rows: a row on an edge lands in the band above it."""

    def test_every_row_lands_in_exactly_one_band(self) -> None:
        frame = pd.DataFrame({Col.PROBABILITY: [0.0, 0.3, 0.5, 0.9, 1.0], Col.EXCESS: [0.1, -0.1, 0.2, 0.3, -0.4]})
        split = bands(frame, SPEC.bands)
        assert [(band.low, band.high, band.n) for band in split] == [(0.0, 0.5, 2), (0.5, 1.01, 3)]
        assert sum(band.n for band in split) == len(frame)

    def test_an_empty_band_reports_no_averages(self) -> None:
        split = bands(pd.DataFrame({Col.PROBABILITY: [0.9], Col.EXCESS: [0.2]}), SPEC.bands)
        assert (split[0].n, split[0].mean_excess, split[0].win_rate) == (0, None, None)
        assert (split[1].n, split[1].win_rate) == (1, 1.0)


class TestInterval:
    """The bootstrap needs three values, and the same seed gives the same interval."""

    @pytest.mark.parametrize('values', [[], [0.1], [0.1, 0.2]])
    def test_fewer_than_three_values_has_no_interval(self, values: list[float]) -> None:
        assert interval(np.array(values, dtype=float), 100, np.random.default_rng(42)) == (None, None)

    def test_the_interval_brackets_the_mean_and_is_deterministic(self) -> None:
        excess = np.array([0.1, -0.05, 0.2, 0.0, 0.15], dtype=float)
        low, high = interval(excess, 500, np.random.default_rng(7))
        assert low is not None and high is not None
        assert low <= excess.mean() <= high
        assert interval(excess, 500, np.random.default_rng(7)) == (low, high)


class TestSweep:
    """Each cutoff reports what it would have shorted, and what the broker actually placed."""

    def test_borrowable_counts_only_placed_outcomes(self) -> None:
        frame = pd.DataFrame(
            {
                Col.PROBABILITY: [0.4, 0.6, 0.8, 0.9],
                Col.EXCESS: [0.1, 0.2, -0.1, 0.3],
                Col.ORDER_OUTCOME: [
                    OrderOutcome.SUBMITTED,
                    OrderOutcome.PLACED_BEFORE,
                    OrderOutcome.REJECTED,
                    None,
                ],
            }
        )
        points = sweep(frame, SPEC)
        assert [(point.cutoff, point.n, point.borrowable_n) for point in points] == [(0.5, 3, 1), (0.7, 2, 0)]
        assert points[0].borrowable_mean_excess == pytest.approx(0.2)
        assert points[1].borrowable_mean_excess is None


class TestBorrow:
    """The four groups partition the signals at or above the live cutoff."""

    def test_every_signal_above_the_cutoff_lands_in_one_group(self) -> None:
        frame = pd.DataFrame(
            {
                Col.PROBABILITY: [0.4, 0.6, 0.6, 0.7, 0.8, 0.9],
                Col.EXCESS: [0.9, 0.1, 0.2, -0.1, 0.3, -0.2],
                Col.ORDER_OUTCOME: [
                    OrderOutcome.SUBMITTED,
                    OrderOutcome.SUBMITTED,
                    OrderOutcome.PLACED_BEFORE,
                    OrderOutcome.UNTRADABLE,
                    OrderOutcome.FAILED,
                    None,
                ],
            }
        )
        split = borrow(frame, 0.5)
        assert [(group.outcome, group.n) for group in split] == [
            ('placed', 2),
            ('unborrowable', 1),
            ('failed', 1),
            ('not ordered', 1),
        ]
        # The signal below the cutoff is out, and the rest are counted exactly once
        assert sum(group.n for group in split) == len(frame[frame[Col.PROBABILITY] >= 0.5])
        assert split[0].mean_excess == pytest.approx(0.15)

    def test_no_recorded_cutoff_splits_nothing(self) -> None:
        assert borrow(pd.DataFrame({Col.PROBABILITY: [0.9], Col.EXCESS: [0.1]}), None) == ()


class TestCaps:
    """The capitalisation bands partition the rows, against the band shape spec.yaml configures."""

    def test_the_spec_s_bands_take_every_row_once(self) -> None:
        frame = pd.DataFrame(
            {
                Col.MARKET_CAP: [1.0e7, 50_000_000, 2.9e8, 3.0e8, 2_000_000_000, 5.0e12],
                Col.EXCESS: [0.1, 0.2, 0.3, -0.1, -0.2, 0.4],
            }
        )
        split = caps(frame, SPEC_CAPS)
        assert [(band.label, band.n) for band in split] == [
            ('under $50M', 1),
            ('$50M to $300M', 2),
            ('$300M to $2B', 1),
            ('over $2B', 2),
        ]
        assert sum(band.n for band in split) == len(frame)

    def test_a_single_band_takes_everything(self) -> None:
        frame = pd.DataFrame({Col.MARKET_CAP: [1.0, 1.0e14], Col.EXCESS: [0.1, 0.2]})
        assert caps(frame, (CapBandSpec('any', 1e15),))[0].n == 2


class TestCalibration:
    """Each occupied tenth of probability, against how often its shorts beat the benchmark."""

    def test_reports_one_row_per_occupied_tenth(self) -> None:
        frame = pd.DataFrame({Col.PROBABILITY: [0.61, 0.69, 0.72], Col.EXCESS: [0.1, -0.1, 0.2]})
        rows = calibration(frame)
        assert [(row.bin, row.n, row.win_rate) for row in rows] == [(0.6, 2, 0.5), (0.7, 1, 1.0)]
        assert rows[0].mean_probability == pytest.approx(0.65)


class TestBook:
    """A filled short is repriced at the broker's fill, while the print's own return is kept beside it."""

    def test_a_fill_above_the_print_beats_the_signal_for_a_short(self) -> None:
        priced = returns(signals(ACME), prices(*BARS), SPEC)
        filled = book(priced, {'k1': order('k1', 110.0)})
        row = filled.iloc[0]
        # The print entry and its return stay as the model asked for them
        assert row[Col.PRINT_ENTRY] == 100.0
        assert row[Col.SIGNAL_RETURN] == pytest.approx(0.1)
        # The account shorted higher, so it fell further: 1 - 90 / 110
        assert row[Col.ENTRY] == 110.0
        assert row[Col.SHORT_RETURN] == pytest.approx(0.1818182)
        assert row[Col.SHORT_RETURN] > row[Col.SIGNAL_RETURN]
        assert row[Col.EXCESS] == pytest.approx(row[Col.SHORT_RETURN] - row[Col.BENCHMARK_RETURN])

    def test_a_fill_below_the_print_is_worse_than_the_signal(self) -> None:
        priced = returns(signals(ACME), prices(*BARS), SPEC)
        row = book(priced, {'k1': order('k1', 95.0)}).iloc[0]
        assert row[Col.SHORT_RETURN] == pytest.approx(1 - 90 / 95)
        assert row[Col.SHORT_RETURN] < row[Col.SIGNAL_RETURN]

    def test_an_unfilled_signal_is_not_on_the_book(self) -> None:
        priced = returns(signals(ACME), prices(*BARS), SPEC)
        assert book(priced, {}).empty

    def test_fills_publish_both_prices_and_both_returns(self) -> None:
        priced = returns(signals(ACME), prices(*BARS), SPEC)
        published = fills(book(priced, {'k1': order('k1', 110.0)}))
        assert len(published) == 1
        assert published[0].ticker == 'ACME'
        assert published[0].entry_day == date(2026, 11, 23)
        assert published[0].print_field is PrintField.OPEN
        assert published[0].print_entry == 100.0
        assert published[0].signal_return == pytest.approx(0.1)
        assert published[0].sic_group is None


def order(key: str, filled_avg_price: float | None) -> BrokerOrder:
    """Return a broker order placed under a row key, filled at a price or not filled at all."""
    return BrokerOrder(
        id=f'o-{key}',
        client_order_id=key,
        symbol='ACME',
        side='sell',
        qty=1.0,
        status='filled' if filled_avg_price else 'canceled',
        submitted_at=NOW,
        filled_at=NOW if filled_avg_price else None,
        filled_avg_price=filled_avg_price,
    )


class TestFilledOrders:
    """Only an order with a fill price counts, keyed by the row key it was placed under."""

    def test_keeps_the_filled_orders_by_client_order_id(self) -> None:
        kept = filled_orders([order('k1', 110.0), order('k2', None), order('k3', 0.0)])
        assert list(kept) == ['k1']
        assert kept['k1'].filled_avg_price == 110.0


class TestLiveCutoff:
    """The cutoff is the newest one a scored row recorded."""

    def test_takes_the_newest_recorded_cutoff(self) -> None:
        frame = signals(
            Signal('k1', 'ACME', 0.7, '2026-11-23T14:30:00Z', probability_cutoff=0.5),
            Signal('k2', 'BIOX', 0.8, '2026-11-24T14:30:00Z', probability_cutoff=0.6, scored_at='2026-11-24T15:00:00Z'),
            Signal('k3', 'CUSP', 0.9, '2026-11-24T14:30:00Z', scored_at='2026-11-24T16:00:00Z'),
        )
        assert live_cutoff(frame) == 0.6

    def test_no_recorded_cutoff_is_none(self) -> None:
        assert live_cutoff(signals(ACME)) is None


def store(*rows: Signal) -> MemoryRows:
    """Return the predictions and inference rows of the scored signals, as the feature groups hold them."""
    frame = signals(*rows)
    return MemoryRows(
        {
            FeatureGroup.PREDICTIONS: frame,
            FeatureGroup.BIR4: frame.rename(columns={Col.ROW_KEY: Col.KEY}),
        }
    )


class TestBuildPerformance:
    """The report over the window, and the window that holds nothing to report."""

    def test_reports_the_window_s_live_shorts(self) -> None:
        market = MemoryMarket(prices(*BARS))
        report = build_performance(NOW, SPEC, store(ACME), market, lambda: [order('k1', 110.0), order('k2', None)])
        assert report is not None
        assert report.generated_at == NOW
        assert report.coverage.scored == 1
        assert report.coverage.priced == 1
        assert report.coverage.marked_on == date(2026, 11, 24)
        assert report.coverage.marked_earlier == 0
        assert report.coverage.window_days == 30
        assert report.probability_cutoff is None
        # Every benchmark is downloaded beside the scored tickers, from the day before the window
        assert market.requests[0] == (['ACME', 'IWM', 'XBI'], date(2026, 10, 25))
        assert report.book.n == 1
        assert report.fills[0].row_key == 'k1'
        assert sum(band.n for band in report.bands) == 1

    def test_a_ticker_without_prices_is_dropped_from_the_report(self) -> None:
        unpriced = Signal('k2', 'NONE', 0.8, '2026-11-23T14:30:00Z', market_cap=1.0e9)
        report = build_performance(NOW, SPEC, store(ACME, unpriced), MemoryMarket(prices(*BARS)), list)
        assert report is not None
        assert report.coverage.scored == 2
        assert report.coverage.priced == 1
        assert report.coverage.priced < report.coverage.scored

    def test_a_signal_marked_earlier_is_counted(self) -> None:
        report = build_performance(NOW, SPEC, store(ACME, HALTED), MemoryMarket(prices(*BARS)), list)
        assert report is not None
        assert report.coverage.priced == 2
        # HALT's last bar predates the newest day the report marks everything else on
        assert report.coverage.marked_on == date(2026, 11, 24)
        assert report.coverage.marked_earlier == 1

    def test_the_book_holds_whatever_orders_the_caller_reads(self) -> None:
        report = build_performance(
            NOW, SPEC, store(ACME, HALTED), MemoryMarket(prices(*BARS)), lambda: [order('k3', 60.0)]
        )
        assert report is not None
        assert [fill.row_key for fill in report.fills] == ['k3']

    def test_a_window_without_a_live_score_publishes_nothing(self, caplog: pytest.LogCaptureFixture) -> None:
        backfilled = store(ACME._replace(source='backfill'))
        with caplog.at_level(logging.WARNING):
            assert build_performance(NOW, SPEC, backfilled, MemoryMarket(prices(*BARS)), list) is None
        assert 'No live prediction scored since' in caplog.text

    def test_a_score_without_an_inference_row_publishes_nothing(self, caplog: pytest.LogCaptureFixture) -> None:
        orphaned = MemoryRows({FeatureGroup.PREDICTIONS: signals(ACME)})
        with caplog.at_level(logging.WARNING):
            assert build_performance(NOW, SPEC, orphaned, MemoryMarket(prices(*BARS)), list) is None
        assert 'has an inference row' in caplog.text

    def test_a_failed_download_publishes_nothing(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.WARNING):
            assert build_performance(NOW, SPEC, store(ACME), MemoryMarket(prices()), list) is None
        assert 'No price downloaded' in caplog.text

    def test_a_benchmark_without_a_price_publishes_nothing(self, caplog: pytest.LogCaptureFixture) -> None:
        without_xbi = MemoryMarket(prices(*(bar for bar in BARS if bar.ticker != 'XBI')))
        with caplog.at_level(logging.WARNING):
            assert build_performance(NOW, SPEC, store(ACME), without_xbi, list) is None
        assert "No price for benchmark ['XBI']" in caplog.text
