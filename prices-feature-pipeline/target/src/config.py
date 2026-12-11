"""Pydantic settings for the target microservice."""

from pathlib import Path

import yaml
from paths import COMPANIES_PATH, MARKET_CAPS_PATH, SPEC_PATH
from pydantic import Field, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict
from schemas import Direction, FeatureGroup, RunMode


class Config(BaseSettings):
    """Configuration settings for the target microservice."""

    # Iceberg feature store; the catalog itself is configured by PYICEBERG_CATALOG__DEFAULT__* (docs/configuration.md)
    feature_store_namespace: str = 'secform4strategy'
    feature_group_version: int

    # Investment settings
    delta_period: int
    filter_key: str
    acquired_disposed: Direction

    # Reference data (docs/configuration.md)
    market_caps_path: Path = MARKET_CAPS_PATH
    companies_path: Path = COMPANIES_PATH

    # Days of preceding filings counted as a ticker's cluster of insiders (spec.yaml)
    cluster_window_days: int = Field(
        default_factory=lambda: yaml.safe_load(SPEC_PATH.read_text())['cluster_window_days']
    )
    # Largest plausible label; a higher return is left unlabelled (spec.yaml)
    max_label_return: float = Field(
        default_factory=lambda: yaml.safe_load(SPEC_PATH.read_text())['max_label_return'], gt=0
    )

    # System settings
    # The path this deployment runs: training labels BT4 into RT4, inference prepares BI4 rows as BIR4
    run_mode: RunMode
    delay: int = 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def source_feature_group(self) -> FeatureGroup:
        """Return the group the run reads: BT4 on the training path, BI4 on the inference one."""
        return FeatureGroup.BT4 if self.run_mode is RunMode.TRAINING else FeatureGroup.BI4

    model_config = SettingsConfigDict(env_file='.env', env_file_encoding='utf-8')


# Instantiate the configuration
config = Config()
