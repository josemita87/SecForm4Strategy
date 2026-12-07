"""Models are saved to versioned local folders, and promoting one copies it to the path loads read.

Under test:
    packages/secform4strategy-clients/src/secform4strategy_clients/store/model_store.py
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from secform4strategy_clients.records import CutoffShorts, ModelMetadata, Scores
from secform4strategy_clients.store.model_store import LocalModelStore

METADATA_RECORD = ModelMetadata(
    trained_at=datetime(2026, 11, 13, 6, 0, tzinfo=UTC),
    git_sha='abc123',
    sklearn_version='1.7.0',
    feature_group_version=1,
    target='return_5d',
    features=('a', 'b'),
    model_params={'alpha': 0.5},
    train_rows=100,
    test_rows=20,
    test_start=datetime(2026, 10, 1, tzinfo=UTC),
    metrics={'model': Scores(short_return=0.02, n_shorts=5, average_precision=0.3)},
    probability_cutoff=0.55,
    cutoff_sweep=(CutoffShorts(0.55, 5, 0.02, None),),
)
#: A regressor's metadata, saved before the classifier fields existed
REGRESSOR_JSON = b"""{"trained_at": "2026-11-20T21:06:17Z", "git_sha": "abc", "sklearn_version": "1.9.1",
 "feature_group_version": 1, "target": "pct_change", "features": ["a"], "model_params": {"loss": "absolute_error"},
 "train_rows": 100, "test_rows": 20, "test_start": "2026-10-01T00:00:00Z",
 "metrics": {"model": {"mae": 0.12, "short_return": 0.02, "n_shorts": 5}}, "prediction_threshold": -0.05,
 "validation_mae": [0.11], "validation_zero_mae": [0.1], "report_thresholds": [0.0, -0.05]}"""


@pytest.fixture
def store(tmp_path: Path) -> LocalModelStore:
    """A store whose promoted model sits at ``models/model.joblib`` in a temporary directory."""
    return LocalModelStore(tmp_path / 'models' / 'model.joblib')


class TestSave:
    """The pair goes to a version folder, and nothing is promoted."""

    def test_the_pair_is_written_to_the_version_folder(self, store: LocalModelStore) -> None:
        assert store.save({'weights': [1, 2]}, METADATA_RECORD) == '20261113T060000Z'
        assert store.metadata('20261113T060000Z') == METADATA_RECORD
        assert (store.path.parent / '20261113T060000Z' / 'model.joblib').exists()

    def test_saving_promotes_nothing(self, store: LocalModelStore) -> None:
        store.save({'weights': [1, 2]}, METADATA_RECORD)
        assert store.latest_version() is None
        assert not store.path.exists()


class TestPromote:
    """Promoting a version makes it the one loaded."""

    def test_the_promoted_version_is_loaded(self, store: LocalModelStore) -> None:
        store.promote(store.save({'weights': [1, 2]}, METADATA_RECORD))
        assert store.latest_version() == '20261113T060000Z'
        assert store.load() == ({'weights': [1, 2]}, METADATA_RECORD)

    def test_an_unsaved_version_cannot_be_promoted(self, store: LocalModelStore) -> None:
        store.path.parent.mkdir(parents=True)
        with pytest.raises(FileNotFoundError):
            store.promote('20991231T000000Z')
        assert store.latest_version() is None


class TestOlderMetadata:
    """A model saved before the classifier fields still loads, with those fields unset."""

    def test_a_regressors_metadata_loads_without_a_cutoff(self, store: LocalModelStore) -> None:
        folder = store.path.parent / '20261120T210617Z'
        folder.mkdir(parents=True)
        (folder / 'model.meta.json').write_bytes(REGRESSOR_JSON)
        metadata = store.metadata('20261120T210617Z')
        assert (metadata.probability_cutoff, metadata.train_rows) == (None, 100)
        assert metadata.metrics['model'] == Scores(short_return=0.02, n_shorts=5)
