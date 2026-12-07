"""Lambda entry point for the live path: polls SEC's current-filings feed once and sends the new filings.

EventBridge Scheduler invokes it every minute of the trading day, and once before it with more feed
pages to collect the filings disclosed overnight. The image is the same as the batch task's; Lambda
runs ``python -m awslambdaric handler.handle`` from ``src/`` instead of ``main.py``. The clients
are built once per execution environment, at import, and reused by every invocation it serves.
"""

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from config import Sqs, config
from schemas import FORM_TYPE, PollEvent, build_messages
from secform4strategy_clients.aws.dynamodb import DynamoSeenKeys
from secform4strategy_clients.aws.sqs import SqsQueue
from secform4strategy_clients.vendors.edgar import EdgarClient

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from secform4strategy_clients.ports import MessageQueue, SeenKeys
    from secform4strategy_clients.records import Filing

logger = logging.getLogger(__name__)
# The Lambda runtime installs its own log handler first, which leaves the root logger at WARNING
logging.getLogger().setLevel(logging.INFO)

if not isinstance(config.queue, Sqs) or config.seen_table is None:
    raise TypeError('The Lambda handler needs QUEUE__BACKEND=sqs and SEEN_TABLE')
queue = SqsQueue(config.queue.region)
seen = DynamoSeenKeys(config.queue.region, config.seen_table, int(timedelta(days=config.seen_days).total_seconds()))
edgar = EdgarClient(config.sec_user_agent, config.sec_max_rate)


def publish_new(filings: Iterable[Filing], seen: SeenKeys, queue: MessageQueue, output: str) -> int:
    """Send the filings ``seen`` does not hold to ``output``, then record them.

    Recording after sending means a failed send leaves the filings unrecorded, so the next poll
    sends them again; a failed record sends them twice, which the upserts and order IDs downstream absorb.

    Args:
        filings: The filings of one poll of the current-filings feed.
        seen: The accessions already sent.
        queue: Where the filings are sent.
        output: Queue the filings are sent to.

    Returns:
        How many filings were new.
    """
    by_accession = {filing.accession: filing for filing in filings}
    if new := seen.unseen(by_accession):
        queue.send(output, build_messages(by_accession[accession] for accession in new))
        seen.record(new)
    return len(new)


def handle(event: Mapping[str, Any] | None, _context: object) -> dict[str, int]:
    """Poll the feed once and send the filings not sent before; a ``RetryableError`` fails the invocation.

    Args:
        event: The scheduler's event, if any; ``{"num_pages": n}`` reads ``n`` feed pages instead of ``NUM_PAGES``.
        _context: The Lambda context, unused; Lambda passes it to every handler.

    Returns:
        How many filings the feed listed and how many were new.
    """
    filings = edgar.fetch_current_filings(
        FORM_TYPE, PollEvent.model_validate(event or {}).num_pages or config.num_pages
    )
    new = publish_new(filings, seen, queue, config.output_queue)
    logger.info(f'{new} of {len(filings)} feed filings were new -> {config.output_queue}')
    if filings and new == len(filings):
        logger.warning('Every feed filing was new: older ones may lie past the pages read; raise num_pages')
    return {'listed': len(filings), 'new': new}
