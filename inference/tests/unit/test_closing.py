"""The closer buys back each filled short at the close of the first session on or after its fill day plus 30 days.

It places nothing on a day without a session, closes each lot once, and never closes more than the open position
holds on the strategy's side.

Under test:
    inference/src/closing.py
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from closing import ClosingSpec, Lot, close_due, lots
from constants import CloseSkip, OrderOutcome
from secform4strategy_clients.fakes.broker import FakeBroker, PlacedOrder
from secform4strategy_clients.ports import RetryableError, UntradableError
from secform4strategy_clients.records import BrokerOrder, BrokerPosition, MarketSession

ET = ZoneInfo('America/New_York')
SPEC = ClosingSpec('sell', timedelta(days=30), timedelta(days=60))


def at(day: date, hour: int = 9) -> datetime:
    """``hour`` o'clock New York time on ``day``."""
    return datetime.combine(day, time(hour), ET)


def session(day: date) -> MarketSession:
    """A regular session on ``day``."""
    return MarketSession(datetime.combine(day, time(9, 30), ET), datetime.combine(day, time(16), ET))


def short(symbol: str, filled: datetime | None, qty: float = 1.0, key: str | None = None) -> BrokerOrder:
    """A sell under a row key of ``symbol``, filled at ``filled`` when given."""
    key = key or f'{symbol}@{filled or "x"}'
    submitted = (filled or at(date(2026, 11, 2))) - timedelta(minutes=1)
    return BrokerOrder(f'id-{key}', key, symbol, 'sell', qty, 'filled' if filled else 'new', submitted, filled, 10.0)


def close_order(lot_key: str, symbol: str, status: str) -> BrokerOrder:
    """A one-share closing order for the lot under ``lot_key``."""
    submitted = at(date(2026, 12, 3))
    return BrokerOrder(f'id-close-{lot_key}', f'close|{lot_key}', symbol, 'buy', 1.0, status, submitted, None, None)


def account(*orders: BrokerOrder, held: tuple[BrokerPosition, ...] = (), days: tuple[date, ...] = ()) -> FakeBroker:
    """An account with ``orders`` and positions ``held``, whose calendar has sessions on ``days``."""
    return FakeBroker(history=list(orders), held=held, trading_days=tuple(map(session, days)))


def held(symbol: str, qty: float) -> BrokerPosition:
    """A position of ``qty`` shares, negative for a short."""
    return BrokerPosition(symbol, qty, 10.0, 9.0, None, None, None)


def run(broker: FakeBroker, today: date) -> dict[str, OrderOutcome | CloseSkip]:
    """The closer at 09:00 New York time on ``today``; the orders it places are submitted then."""
    broker.now = at(today)
    return close_due(broker, broker, broker, broker.now, SPEC)


THU, FRI, MON = date(2026, 12, 3), date(2026, 12, 4), date(2026, 12, 7)
#: Due on Thursday 2026-12-03
NOV3 = short('AAA', at(date(2026, 11, 3), 10))


class TestLots:
    """Lots are filled orders on the strategy's side under a row key, dated in New York."""

    def test_only_filled_row_key_orders_on_the_side(self) -> None:
        orders = (
            NOV3,
            short('BBB', None),
            short('CCC', at(date(2026, 11, 3)), key='manual-uuid'),
            close_order('AAA@x', 'AAA', 'filled'),
        )
        assert lots(orders, 'sell') == (Lot(NOV3.client_order_id, 'AAA', 1.0, date(2026, 11, 3)),)

    def test_an_evening_fill_is_dated_in_new_york(self) -> None:
        evening = short('AAA', datetime(2026, 11, 4, 1, 0, tzinfo=UTC))
        assert lots((evening,), 'sell')[0].filled_on == date(2026, 11, 3)


class TestSessions:
    """A day without a session places nothing."""

    def test_no_session_no_orders(self) -> None:
        broker = account(NOV3, held=(held('AAA', -1),), days=(FRI,))
        assert run(broker, THU) == {}
        assert broker.placed == []


class TestDue:
    """A lot is due on its fill day plus 30 days, or at the first session after when that day has none."""

    def test_due_on_the_thirtieth_day_at_the_close(self) -> None:
        broker = account(NOV3, held=(held('AAA', -1),), days=(THU,))
        assert run(broker, THU) == {NOV3.client_order_id: OrderOutcome.SUBMITTED}
        assert broker.placed == [PlacedOrder('AAA', 1.0, 'buy', 'market', 'cls', f'close|{NOV3.client_order_id}')]

    def test_not_due_the_day_before(self) -> None:
        broker = account(NOV3, held=(held('AAA', -1),), days=(date(2026, 12, 2),))
        assert run(broker, date(2026, 12, 2)) == {NOV3.client_order_id: CloseSkip.NOT_DUE}
        assert broker.placed == []

    def test_a_weekend_due_day_closes_on_monday(self) -> None:
        friday_fill = short('AAA', at(date(2026, 11, 6), 10))
        broker = account(friday_fill, held=(held('AAA', -1),), days=(FRI, MON))
        assert run(broker, FRI) == {friday_fill.client_order_id: CloseSkip.NOT_DUE}
        assert run(broker, MON) == {friday_fill.client_order_id: OrderOutcome.SUBMITTED}

    def test_a_long_strategy_sells_to_close(self) -> None:
        long = NOV3._replace(side='buy')
        broker = account(long, held=(held('AAA', 1),), days=(THU,))
        close_due(broker, broker, broker, at(THU), ClosingSpec('buy', SPEC.holding, SPEC.lookback))
        assert [order.side for order in broker.placed] == ['sell']


class TestIdempotence:
    """Each lot is closed once, however often the closer runs."""

    def test_a_rerun_places_nothing_more(self) -> None:
        broker = account(NOV3, held=(held('AAA', -1),), days=(THU,))
        run(broker, THU)
        assert run(broker, THU) == {NOV3.client_order_id: CloseSkip.CLOSING}
        assert len(broker.placed) == 1

    def test_a_closed_lot_does_not_take_a_later_lots_share(self) -> None:
        later = short('AAA', at(date(2026, 11, 4), 10))
        broker = account(NOV3, later, close_order(NOV3.client_order_id, 'AAA', 'filled'), held=(held('AAA', -1),))
        broker.trading_days = (session(date(2026, 12, 4)),)
        assert run(broker, FRI) == {
            NOV3.client_order_id: CloseSkip.CLOSING,
            later.client_order_id: OrderOutcome.SUBMITTED,
        }

    def test_an_id_the_broker_saw_before_is_placed_before(self) -> None:
        broker = account(NOV3, held=(held('AAA', -1),), days=(THU,))
        broker.history.append(close_order(NOV3.client_order_id, 'AAA', 'new')._replace(submitted_at=None))
        assert run(broker, THU) == {NOV3.client_order_id: OrderOutcome.PLACED_BEFORE}


class TestPositionGuard:
    """The closer never closes more than the position holds on the strategy's side."""

    def test_no_position_is_left_alone(self) -> None:
        broker = account(NOV3, days=(THU,))
        assert run(broker, THU) == {NOV3.client_order_id: CloseSkip.NO_POSITION}
        assert broker.placed == []

    def test_a_position_on_the_other_side_is_left_alone(self) -> None:
        broker = account(NOV3, held=(held('AAA', 2),), days=(THU,))
        assert run(broker, THU) == {NOV3.client_order_id: CloseSkip.WRONG_SIDE}
        assert broker.placed == []

    def test_due_lots_are_capped_at_the_position(self) -> None:
        second = short('AAA', at(date(2026, 11, 3), 11))
        broker = account(NOV3, second, held=(held('AAA', -1),), days=(THU,))
        assert run(broker, THU) == {
            NOV3.client_order_id: OrderOutcome.SUBMITTED,
            second.client_order_id: CloseSkip.CAPPED,
        }
        assert [order.client_order_id for order in broker.placed] == [f'close|{NOV3.client_order_id}']

    def test_a_partial_position_closes_part_of_a_lot(self) -> None:
        big = short('AAA', at(date(2026, 11, 3), 10), qty=3.0)
        broker = account(big, held=(held('AAA', -2),), days=(THU,))
        run(broker, THU)
        assert [order.qty for order in broker.placed] == [2.0]

    def test_working_closes_claim_their_shares(self) -> None:
        later = short('AAA', at(date(2026, 11, 3), 11))
        broker = account(NOV3, later, close_order(NOV3.client_order_id, 'AAA', 'new'), held=(held('AAA', -1),))
        broker.trading_days = (session(THU),)
        assert run(broker, THU)[later.client_order_id] == CloseSkip.CAPPED

    def test_an_unexplained_position_is_ignored(self) -> None:
        broker = account(held=(held('ZZZ', -5),), days=(THU,))
        assert run(broker, THU) == {}
        assert broker.placed == []


class TestErrors:
    """A refused close is dropped; a transient failure is left for a rerun, and the other lots still close."""

    def test_outcomes(self) -> None:
        other = short('BBB', at(date(2026, 11, 3), 10))
        broker = account(NOV3, other, held=(held('AAA', -1), held('BBB', -1)), days=(THU,))
        broker.errors = {
            f'close|{NOV3.client_order_id}': UntradableError('halted'),
            f'close|{other.client_order_id}': RetryableError('503'),
        }
        assert run(broker, THU) == {
            NOV3.client_order_id: OrderOutcome.UNTRADABLE,
            other.client_order_id: OrderOutcome.FAILED,
        }
