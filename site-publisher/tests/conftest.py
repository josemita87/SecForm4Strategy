"""Shared test setup for site-publisher: marks tests by directory and sets the config its modules need at import."""

import os

import pytest

os.environ.setdefault('AWS_REGION', 'eu-west-1')
os.environ.setdefault('SITE_BUCKET', 'site')
os.environ.setdefault('LIVE_SCORE_STATE_MACHINE_ARN', 'arn:aws:states:eu-west-1:1:stateMachine:live')
os.environ.setdefault('RETRAIN_STATE_MACHINE_ARN', 'arn:aws:states:eu-west-1:1:stateMachine:retrain')
os.environ.setdefault('POLLER_SCHEDULE_NAME', 'poller')
os.environ.setdefault('RETRAIN_SCHEDULE_NAME', 'retrain')
os.environ.setdefault('ALPACA_API_KEY', 'key')
os.environ.setdefault('ALPACA_API_SECRET', 'secret')
os.environ.setdefault('ALPACA_BASE_URL', 'https://paper-api.alpaca.markets')
os.environ.setdefault('FEATURE_GROUP_VERSION', '1')
os.environ.setdefault('MODEL_STORE__BACKEND', 's3')
os.environ.setdefault('MODEL_STORE__REGION', 'eu-west-1')
os.environ.setdefault('MODEL_STORE__BUCKET', 'models')


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark tests by their directory."""
    for item in items:
        if '/unit/' in str(item.path):
            item.add_marker(pytest.mark.unit)
