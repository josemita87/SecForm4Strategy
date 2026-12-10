"""Entry point: label training transactions (BT4 -> RT4) or prepare inference ones (BI4 -> BIR4)."""

import logging
import time
from typing import TYPE_CHECKING

import pandas as pd
from config import config
from features import compute_target, disclosure_rows, known_label_mean, publish_inference_rows
from helpers import load_reference, normalize_prices
from paths import SPEC_PATH
from pyiceberg.catalog import load_catalog
from schemas import PRICE_COLUMNS, TRANSACTION_COLUMNS, Col, FeatureGroup, RunMode
from secform4strategy_clients.store.feature_groups import load_feature_group_catalog
from secform4strategy_clients.store.feature_store import IcebergFeatureStore

if TYPE_CHECKING:
    from secform4strategy_clients.ports import FeatureStore

logger = logging.getLogger(__name__)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(message)s',
)


if __name__ == '__main__':
    time.sleep(config.delay)
    store: FeatureStore = IcebergFeatureStore(
        load_catalog('default'),
        config.feature_store_namespace,
        load_feature_group_catalog(SPEC_PATH, config.feature_group_version),
    )
    reference = load_reference(config.market_caps_path, config.companies_path)
    window = pd.Timedelta(days=config.cluster_window_days)
    source = config.source_feature_group
    transactions = store.read(source, where={config.filter_key: config.acquired_disposed}, columns=TRANSACTION_COLUMNS)
    logger.info(f'{len(tickers := transactions[Col.TICKER].unique())} tickers in {source.value.upper()}')
    # Without prices no feature or target can be computed, so a failed read fails the run
    P = normalize_prices(store.read(FeatureGroup.PRICES, where={Col.TICKER: tickers}, columns=PRICE_COLUMNS))
    if config.run_mode is RunMode.TRAINING:
        daily = disclosure_rows(transactions, P, reference, window)
        # Every labelled row is kept, its average missing until a label of its ticker is known
        RT4 = compute_target(daily, P, config.delta_period, config.max_label_return).dropna(
            subset=[Col.LABEL_KNOWN_AT, Col.PCT_CHANGE]
        )
        store.push(FeatureGroup.RT4, RT4.assign(**{Col.AVG_TARGET_EXPANDING: known_label_mean(RT4, RT4)}))
        logger.info(f'Pushed {len(RT4)} labelled rows of {len(daily)} disclosure rows to RT4')
    else:
        publish_inference_rows(store, transactions, P, reference, window)
