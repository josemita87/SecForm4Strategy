"""Pydantic settings for the Yahoo Connect microservice."""

from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings
from schemas import FeatureGroup


class Config(BaseSettings):
    """Configuration settings for the Yahoo Connect microservice."""

    # Iceberg feature store; the catalog itself is configured by PYICEBERG_CATALOG__DEFAULT__* (docs/configuration.md)
    feature_store_namespace: str = 'secform4strategy'
    feature_group_version: int

    # The feature group this deployment takes its tickers from: bt4 on the training path, bi4 on the live one
    source_feature_group: Literal[FeatureGroup.BT4, FeatureGroup.BI4]
    # Optional column filter on that group; both set to a non-empty value, or no filter at all
    filter_key: str | None = Field(default=None, min_length=1)
    acquired_disposed: str | None = Field(default=None, min_length=1)

    # System Settings
    buffer_size: int
    # Years of daily bars a ticker without stored prices (or a rebased one) fetches
    price_history_years: int = 15
    delay: int = 0

    @model_validator(mode='after')
    def _filter_is_whole(self) -> 'Config':
        """Require the filter's column and value together, so half of one never reads the group unfiltered."""
        if (self.filter_key is None) != (self.acquired_disposed is None):
            raise ValueError('Set FILTER_KEY and ACQUIRED_DISPOSED together, or neither')
        return self


# Instantiate the configuration
config = Config()
