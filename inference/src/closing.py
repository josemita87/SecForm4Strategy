"""Closer: buys back each filled short at the close once it has been held as long as the training label.

The label exits at the first close on or after the entry day plus ``DELTA_PERIOD`` calendar days; the closer
places a market-on-close order on the first session on or after the fill day plus ``holding``, so a missed run
catches up the next session. Each closing order's client order id is ``close|<row key>``, so a lot is closed once.
"""

import logging
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import groupby
from typing import TYPE_CHECKING, NamedTuple
from zoneinfo import ZoneInfo

from constants import CloseSkip, OrderStatus
from inference_pipeline import OrderSpec, place
from secform4strategy_clients.ports import CLOSE_ID_PREFIX, SIDE_SIGN, Side

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from constants import OrderOutcome
    from secform4strategy_clients.ports import Broker, MarketCalendar, TradingAccount
    from secform4strategy_clients.records import BrokerOrder, BrokerPosition

logger = logging.getLogger(__name__)

#: The exchange's day: fills and sessions are dated in New York
EXCHANGE_TZ = ZoneInfo('America/New_York')

#: Alpaca's largest page of orders
ORDERS_LIMIT = 500


class Lot(NamedTuple):
    """One filled order on the strategy's side, placed under a row key, and its fill day in New York."""

    row_key: str
    symbol: str
    qty: float
    filled_on: date


@dataclass(frozen=True, slots=True)
class ClosingSpec:
    """The strategy's order side, how long a lot is held, and how far back orders are read."""

    side: Side
    holding: timedelta
    lookback: timedelta


def lots(orders: Iterable[BrokerOrder], side: Side) -> tuple[Lot, ...]:
    """Return the filled orders on ``side`` whose client order id is a row key (``<symbol>@...``), oldest first.

    Args:
        orders: The account's orders.
        side: The strategy's side.

    Returns:
        One lot per order, by fill time.
    """
    return tuple(
        sorted(
            (
                Lot(o.client_order_id, o.symbol, o.qty, o.filled_at.astimezone(EXCHANGE_TZ).date())
                for o in orders
                if o.side == side
                and o.status == OrderStatus.FILLED
                and o.filled_at
                and o.qty
                and o.client_order_id.startswith(f'{o.symbol}@')
            ),
            key=lambda lot: (lot.filled_on, lot.row_key),
        )
    )


def close_symbol(
    broker: Broker,
    symbol_lots: Sequence[Lot],
    position: BrokerPosition | None,
    closes: Mapping[str, BrokerOrder],
    today: date,
    spec: ClosingSpec,
) -> dict[str, OrderOutcome | CloseSkip]:
    """Close one symbol's due lots, oldest first, never beyond what its position holds on the strategy's side.

    The position caps the closing quantity, less the closing orders still working, so a position closed by hand
    is never flipped. A position no lot explains is not read.

    Args:
        broker: Where closing orders are placed.
        symbol_lots: The symbol's lots, oldest first.
        position: The symbol's open position, if any.
        closes: The account's closing orders by client order id.
        today: The session day, in New York.
        spec: The strategy's side and holding period.

    Returns:
        Each lot's outcome, by row key.
    """
    outcomes: dict[str, OrderOutcome | CloseSkip] = {}
    due: list[Lot] = []
    for lot in symbol_lots:
        if (close := closes.get(f'{CLOSE_ID_PREFIX}{lot.row_key}')) is not None:
            if close.status in {OrderStatus.CANCELED, OrderStatus.EXPIRED, OrderStatus.REJECTED}:
                logger.error(f'Lot {lot.row_key}: closing order {close.status}; Alpaca takes an id once, close by hand')
            else:
                logger.info(f'Lot {lot.row_key}: closing order already {close.status}')
            outcomes[lot.row_key] = CloseSkip.CLOSING
        elif today < (due_on := lot.filled_on + spec.holding):
            logger.info(f'Lot {lot.row_key}: filled {lot.filled_on}, due {due_on}')
            outcomes[lot.row_key] = CloseSkip.NOT_DUE
        else:
            due.append(lot)
    if not due:
        return outcomes
    symbol = due[0].symbol
    if position is None or position.qty * SIDE_SIGN[spec.side] <= 0:
        skip = CloseSkip.NO_POSITION if position is None else CloseSkip.WRONG_SIDE
        logger.warning(f'{symbol}: {skip} ({position}); due lots {[lot.row_key for lot in due]} left open')
        return outcomes | dict.fromkeys((lot.row_key for lot in due), skip)
    # Closing orders still working (not filled or ended) already claim their shares of the position
    available = abs(position.qty) - sum(
        close.qty or 0 for close in closes.values() if close.symbol == symbol and close.status not in OrderStatus
    )
    closing_side: Side = 'buy' if SIDE_SIGN[spec.side] < 0 else 'sell'
    for lot in due:
        if (qty := min(lot.qty, available)) <= 0:
            logger.warning(f'Lot {lot.row_key}: {symbol} position {position.qty} is spoken for; left open')
            outcomes[lot.row_key] = CloseSkip.CAPPED
            continue
        available -= qty
        outcomes[lot.row_key] = place(
            broker, symbol, f'{CLOSE_ID_PREFIX}{lot.row_key}', OrderSpec(qty, closing_side, 'market', 'cls')
        )
        logger.info(f'Lot {lot.row_key}: {closing_side} {qty} {symbol} at the close: {outcomes[lot.row_key]}')
    return outcomes


def close_due(
    broker: Broker, account: TradingAccount, calendar: MarketCalendar, now: datetime, spec: ClosingSpec
) -> dict[str, OrderOutcome | CloseSkip]:
    """Place a market-on-close order for every lot due today; nothing on a day without a session.

    Args:
        broker: Where closing orders are placed.
        account: The orders and positions.
        calendar: The exchange's sessions.
        now: The current time, tz-aware.
        spec: The strategy's side, holding period and order lookback.

    Returns:
        Each lot's outcome, by row key; empty on a day without a session.
    """
    today = now.astimezone(EXCHANGE_TZ).date()
    if not calendar.sessions(today, today):
        logger.info(f'{today} is not a session: nothing to close')
        return {}
    if len(orders := account.orders(ORDERS_LIMIT, now - spec.lookback)) == ORDERS_LIMIT:
        logger.warning(f'{ORDERS_LIMIT} orders since {now - spec.lookback:%Y-%m-%d}: the oldest lots may be missed')
    closes = {order.client_order_id: order for order in orders if order.client_order_id.startswith(CLOSE_ID_PREFIX)}
    positions = {position.symbol: position for position in account.positions()}
    outcomes: dict[str, OrderOutcome | CloseSkip] = {}
    # A stable sort keeps each symbol's lots oldest first
    for symbol, symbol_lots in groupby(
        sorted(lots(orders, spec.side), key=lambda lot: lot.symbol), lambda lot: lot.symbol
    ):
        outcomes |= close_symbol(broker, tuple(symbol_lots), positions.get(symbol), closes, today, spec)
    logger.info(f'Closer on {today}: {dict(Counter(outcomes.values()))}')
    return outcomes
