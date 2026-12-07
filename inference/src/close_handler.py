"""Lambda entry point of the closer: buys back the shorts held for the label's holding period at today's close.

A schedule invokes it once each weekday morning, New York time (docs/aws.md#live-path). The image is the
inference image; Lambda runs ``python -m awslambdaric close_handler.handle`` from ``src/``.
"""

import logging
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from closing import ClosingSpec, close_due
from config import config
from schemas import OrderOutcome
from secform4strategy_clients.ports import RetryableError
from secform4strategy_clients.vendors.alpaca import AlpacaClient

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)
# The Lambda runtime installs its own log handler, so the level is set here
logging.getLogger().setLevel(logging.INFO)

broker = AlpacaClient(config.alpaca_api_key, config.alpaca_api_secret, config.alpaca_base_url)


def handle(_event: Mapping[str, Any], _context: object) -> dict[str, object]:
    """Place a market-on-close order for every lot due today.

    A transient failure raises after the other lots are placed, so Lambda's asynchronous retries rerun the closer;
    a rerun places nothing twice, as each closing order's client order id is ``close|<row key>``. A lot still
    unclosed stays due, and the next weekday's run closes it.

    Args:
        _event: Ignored; the schedule sends ``{}``.
        _context: The Lambda context, unused; Lambda passes it to every handler.

    Returns:
        How many lots ended in each outcome, and the row keys whose closing order was submitted.

    Raises:
        RetryableError: A closing order failed transiently.
    """
    outcomes = close_due(
        broker,
        broker,
        broker,
        datetime.now(UTC),
        ClosingSpec(config.side, timedelta(days=config.holding_days), timedelta(days=config.close_lookback_days)),
    )
    if retry_later := [key for key, outcome in outcomes.items() if outcome == OrderOutcome.FAILED]:
        raise RetryableError(f'Closing orders left for a retry: {retry_later}')
    return {
        'outcomes': dict(Counter(outcomes.values())),
        'submitted': [key for key, outcome in outcomes.items() if outcome == OrderOutcome.SUBMITTED],
    }
