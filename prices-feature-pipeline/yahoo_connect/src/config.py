"""Pydantic settings for the Yahoo Connect microservice."""

from pydantic_settings import BaseSettings
from schemas import FeatureGroup


class Config(BaseSettings):
    """Configuration settings for the Yahoo Connect microservice."""

    # Iceberg feature store; the catalog itself is configured by PYICEBERG_CATALOG__DEFAULT__* (docs/configuration.md)
    feature_store_namespace: str = 'secform4strategy'
    feature_group_version: int

    # The feature group this deployment takes its tickers from: bt4 on the training path, bi4 on the live one
    source_feature_group: FeatureGroup
    # Optional column filter on that group; both set, or no filter at all
    filter_key: str | None = None
    acquired_disposed: str | None = None

    # System Settings
    buffer_size: int
    # Years of daily bars a ticker without stored prices (or a rebased one) fetches
    price_history_years: int = 15
    delay: int = 0


# Instantiate the configuration
config = Config()
