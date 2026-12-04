"""An in-memory ``Broker``, ``TradingAccount`` and ``MarketCalendar``: one Alpaca account."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, NamedTuple

from secform4strategy_clients.records import BrokerAccount, BrokerOrder, BrokerPosition, MarketSession

if TYPE_CHECKING:
    from secform4strategy_clients.ports import Broker, MarketCalendar, OrderType, Side, TimeInForce, TradingAccount
    from secform4strategy_clients.records import EquityPoint


class PlacedOrder(NamedTuple):
    """One order the fake accepted, as it was placed."""

    symbol: str
    qty: float
    side: Side
    order_type: OrderType
    time_in_force: TimeInForce
    client_order_id: str


@dataclass
class FakeBroker:
    """An account whose orders, positions and sessions are given; it deduplicates client order ids as Alpaca does.

    An accepted order joins ``history`` as a new, unfilled order submitted at ``now``, so a rerun sees it.

    Attributes:
        history: The account's orders, in any order.
        held: The open positions.
        trading_days: The sessions the calendar knows.
        errors: The error raised for an order's client order id.
        now: The submission time of accepted orders.
        placed: Every order accepted, in order.
        paper: Always True.
    """

    history: list[BrokerOrder] = field(default_factory=list)
    held: tuple[BrokerPosition, ...] = ()
    trading_days: tuple[MarketSession, ...] = ()
    errors: Mapping[str, Exception] = field(default_factory=dict)
    now: datetime = datetime(2026, 1, 1, tzinfo=UTC)
    placed: list[PlacedOrder] = field(default_factory=list)
    paper: bool = True

    def place_order(
        self,
        symbol: str,
        qty: float,
        side: Side,
        order_type: OrderType,
        time_in_force: TimeInForce,
        client_order_id: str,
    ) -> object | None:
        """Accept the order, or return None for a client order id already used; raise the id's error if it has one."""
        if error := self.errors.get(client_order_id):
            raise error
        if any(order.client_order_id == client_order_id for order in self.history):
            return None
        self.placed.append(order := PlacedOrder(symbol, qty, side, order_type, time_in_force, client_order_id))
        self.history.append(
            BrokerOrder(f'id-{client_order_id}', client_order_id, symbol, side, qty, 'new', self.now, None, None)
        )
        return order

    def account(self) -> BrokerAccount:
        """Return a fixed account."""
        return BrokerAccount(100_000.0, 100_000.0, 200_000.0, 'ACTIVE')

    def positions(self) -> tuple[BrokerPosition, ...]:
        """Return the open positions."""
        return self.held

    def orders(self, limit: int, after: datetime | None = None) -> tuple[BrokerOrder, ...]:
        """Return up to ``limit`` orders submitted after ``after``, newest first; unsubmitted ones are left out."""
        return tuple(
            sorted(
                (o for o in self.history if o.submitted_at and (after is None or o.submitted_at > after)),
                key=lambda o: o.submitted_at or self.now,
                reverse=True,
            )[:limit]
        )

    def equity_history(self, period: str, timeframe: str) -> tuple[EquityPoint, ...]:
        """Return no history."""
        return ()

    def sessions(self, start: date, end: date) -> tuple[MarketSession, ...]:
        """Return the known sessions opening from ``start`` to ``end``, oldest first."""
        return tuple(sorted(s for s in self.trading_days if start <= s.open.date() <= end))


_conforms_broker: Broker = FakeBroker()
_conforms_account: TradingAccount = FakeBroker()
_conforms_calendar: MarketCalendar = FakeBroker()
