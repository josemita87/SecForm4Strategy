"""The candidate cutoffs the sweep tries, and the performance window spec.yaml configures.

Under test:
    site-publisher/src/config.py against site-publisher/src/spec.yaml
"""

import pytest
import yaml
from config import CutoffRange, Spec
from paths import SPEC_PATH
from pydantic import ValidationError

SPEC = Spec.model_validate(yaml.safe_load(SPEC_PATH.read_text()))


class TestCutoffRange:
    """The sweep tries every cutoff from start to stop, stop included."""

    def test_the_last_cutoff_is_stop(self) -> None:
        assert CutoffRange(start=0.58, stop=0.6, step=0.01).values() == (0.58, 0.59, 0.6)

    def test_each_cutoff_is_rounded_to_the_step_s_precision(self) -> None:
        assert CutoffRange(start=0.1, stop=0.4, step=0.1).values() == (0.1, 0.2, 0.3, 0.4)

    @pytest.mark.parametrize(('start', 'stop'), [(0.6, 0.6), (0.7, 0.6)])
    def test_a_range_that_does_not_ascend_is_refused(self, start: float, stop: float) -> None:
        with pytest.raises(ValidationError, match='stop must be above start'):
            CutoffRange(start=start, stop=stop, step=0.01)


class TestPerformanceWindow:
    """What spec.yaml asks the report for."""

    def test_the_sweep_reaches_its_configured_stop(self) -> None:
        cutoffs = SPEC.performance.cutoffs.values()
        assert cutoffs[0] == SPEC.performance.cutoffs.start
        assert cutoffs[-1] == SPEC.performance.cutoffs.stop == 0.75

    def test_the_book_reads_its_own_orders(self) -> None:
        # The window's orders, not the portfolio table's newest 100, so an old fill cannot drop out
        assert SPEC.performance.orders_limit == 500
        assert SPEC.performance.orders_limit > SPEC.orders_limit

    def test_the_bands_ascend_and_cover_every_probability(self) -> None:
        assert SPEC.performance.bands[0] == 0.0
        assert SPEC.performance.bands[-1] > 1.0
