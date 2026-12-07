"""Entry point: reads the tickers to price, refreshes their daily bars, and stores them in the prices (P) group."""

import logging
import time
from typing import TYPE_CHECKING

import numpy as np
from config import config
from paths import SPEC_PATH
from prices import refresh_prices
from pyiceberg.catalog import load_catalog
from schemas import Col, FeatureGroup
from secform4strategy_clients.store.feature_groups import load_feature_group_catalog
from secform4strategy_clients.store.feature_store import IcebergFeatureStore
from secform4strategy_clients.vendors.yfinance import MarketDataClient

if TYPE_CHECKING:
    from secform4strategy_clients.ports import FeatureStore

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(message)s',
)


if __name__ == '__main__':
    # Prices follow the tickers of the active system's transactions; training keeps one direction only
    if config.system_inference:
        source, where = FeatureGroup.BI4, None
    elif config.system_training:
        source, where = FeatureGroup.BT4, {config.filter_key: config.acquired_disposed}
    else:
        raise RuntimeError('No run mode selected: set SYSTEM_INFERENCE or SYSTEM_TRAINING')

    time.sleep(config.delay)
    store: FeatureStore = IcebergFeatureStore(
        load_catalog('default'),
        config.feature_store_namespace,
        load_feature_group_catalog(SPEC_PATH, config.feature_group_version),
    )
    refresh_prices(
        store,
        MarketDataClient(),
        np.unique(store.read(source, where=where, columns=(Col.TICKER,))[Col.TICKER]).tolist(),
        config.buffer_size,
        config.price_history_years,
    )
