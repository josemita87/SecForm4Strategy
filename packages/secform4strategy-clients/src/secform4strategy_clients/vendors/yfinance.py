"""Market-data client backed by yfinance.

Hides the yfinance download call, its symbol spelling and its column layout behind tidy daily bars. yfinance
reports a failed download, network errors included, as an empty frame, so the client cannot tell
a delisted symbol from an outage: both raise ``PermanentError``. The batch
:meth:`MarketDataClient.price_histories` skips such a symbol; nothing is stored for it, so the
next refresh asks for it again.
"""

import logging
from collections.abc import Iterable, Mapping
from datetime import date

import pandas as pd
import yfinance as yf

from secform4strategy_clients.ports import PermanentError

logger = logging.getLogger(__name__)


def _yahoo_symbol(symbol: str) -> str:
    """Return a ticker as Yahoo spells it: a one-letter share class joins with a dash, not a dot.

    Callers pass the share class after a dot (``BRK.B``), the spelling SEC filers and most brokers
    use. Yahoo writes that class after a dash (``BRK-B``). A dot before anything longer, such as a
    market suffix, is left alone.
    """
    base, dot, share_class = symbol.rpartition('.')
    return f'{base}-{share_class}' if dot and len(share_class) == 1 else symbol


class MarketDataClient:
    """Look up market-data fields for a ticker via yfinance."""

    def daily_bars(self, symbol: str, start: date | None = None) -> pd.DataFrame:
        """Return the daily history for ``symbol``: adjusted open and close, the close as traded, and corporate actions.

        ``open`` and ``close`` are adjusted for later splits and dividends (as yfinance's
        ``auto_adjust`` does), so returns between any two days are comparable.
        ``close_as_traded`` is the price on the day itself, in that day's shares: yfinance's
        split-adjusted ``Close`` times every split ratio after that day. ``split`` (ratio) and
        ``dividend`` (per share) are the day's corporate actions, 0 when none.

        Args:
            symbol: Ticker symbol to download, with any share class after a dot (``BRK.B``).
            start: Optional inclusive start date; when None, the full available
                history is returned (``period='max'``).

        Returns:
            A DataFrame with ``date``, ``open``, ``close``, ``close_as_traded``, ``split`` and ``dividend`` columns.

        Raises:
            PermanentError: yfinance returned no bars for the symbol.
        """
        # Without a start yfinance returns only its default one-month period, so ask for all of it
        window = {'start': start} if start else {'period': 'max'}
        bars: pd.DataFrame = yf.download(
            requested := _yahoo_symbol(symbol), **window, auto_adjust=False, actions=True, multi_level_index=False
        )
        if bars.empty:
            # Named as sent, so a batch log line shows both the caller's spelling and Yahoo's
            raise PermanentError(f'No price data for {requested}')
        # A split's ratio sits on its first post-split day; each day is scaled by the splits strictly after it
        later_splits = bars['Stock Splits'].replace(0, 1)[::-1].cumprod()[::-1].shift(-1, fill_value=1)
        return pd.DataFrame(
            {
                'date': bars.index,
                'open': bars['Open'] * bars['Adj Close'] / bars['Close'],
                'close': bars['Adj Close'],
                'close_as_traded': bars['Close'] * later_splits,
                'split': bars['Stock Splits'],
                'dividend': bars['Dividends'],
            }
        ).reset_index(drop=True)

    def price_histories(self, symbols: Iterable[str], starts: Mapping[str, date] | None = None) -> pd.DataFrame:
        """Return concatenated daily history (``daily_bars``) for many symbols, tagged by ticker.

        Best-effort: a symbol that returns no bars (``PermanentError``) is logged
        and skipped rather than aborting the whole batch. The result uses
        storage-friendly dtypes (``float32`` prices, categorical ticker), sorted by
        ticker then date.

        Args:
            symbols: Iterable of ticker symbols to download.
            starts: Optional mapping of symbol to inclusive start date; symbols
                absent from the mapping fetch their full available history.

        Returns:
            A DataFrame with ``date``, ``open``, ``close``, ``close_as_traded``, ``split``, ``dividend`` and
            ``ticker`` columns.
        """
        starts = starts or {}
        frames = []
        for symbol in symbols:
            try:
                frames.append(self.daily_bars(symbol, start=starts.get(symbol)).assign(ticker=symbol))
            except PermanentError as error:
                logger.warning(f'Skipping {symbol}: {error}')

        if not frames:
            logger.warning('No price history downloaded for any symbol')
        # Typed even when empty, so callers can rely on the column dtypes
        return (
            (
                pd.concat(frames, ignore_index=True)
                if frames
                else pd.DataFrame(columns=['date', 'open', 'close', 'close_as_traded', 'split', 'dividend', 'ticker'])
            )
            .astype(
                {
                    'open': 'float32',
                    'close': 'float32',
                    'close_as_traded': 'float32',
                    'split': 'float32',
                    'dividend': 'float32',
                    'ticker': 'category',
                }
            )
            .assign(date=lambda df: pd.to_datetime(df['date']))
            .sort_values(['ticker', 'date'], ignore_index=True)
        )
