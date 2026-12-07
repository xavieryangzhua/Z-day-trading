"""Quote checks after broker callbacks must use a clock sampled after the tick."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

from paper_worker import Worker, underlying_spot
from paper_profile_worker import ProfileWorker


@pytest.mark.parametrize('worker_type', [Worker, ProfileWorker])
def test_contract_resamples_clock_after_funding_received_a_new_tick(worker_type):
    now = datetime.now(timezone.utc)
    before_funding = now - timedelta(seconds=2)
    feed = dict(ticker=NS(marketDataType=1), observation={'last': (7500., now)},
                chain=NS(strikes=[7500.], tradingClass='SPXW'))
    # This reproduces the old check's false rejection of a genuinely fresh tick.
    with pytest.raises(ValueError, match='Last年龄=-'):
        underlying_spot('SPX', feed, before_funding)
    worker = worker_type.__new__(worker_type)
    worker.config = {'strike': 'ATM'}
    worker.date = now.date()

    def lookup(contract):
        raise LookupError('contract lookup reached')

    worker.ib = NS(reqContractDetails=lookup)
    # Passing the earlier clock must no longer prevent contract selection.
    with pytest.raises(LookupError, match='contract lookup reached'):
        worker.contract('SPX', feed, before_funding)


@pytest.mark.parametrize('worker_type', [Worker, ProfileWorker])
def test_resampled_clock_still_rejects_truly_stale_index(worker_type):
    now = datetime.now(timezone.utc)
    worker = worker_type.__new__(worker_type)
    worker.config = {'strike': 'ATM'}
    feed = dict(ticker=NS(marketDataType=1),
                observation={'last': (7500., now - timedelta(seconds=30))})
    with pytest.raises(ValueError, match='Last年龄='):
        worker.contract('SPX', feed, now - timedelta(seconds=25))


@pytest.mark.parametrize('data_type', [2, 3, 4])
def test_delayed_or_frozen_index_is_not_accepted(data_type):
    now = datetime.now(timezone.utc)
    feed = dict(ticker=NS(marketDataType=data_type), observation={'last': (7500., now)})
    with pytest.raises(ValueError, match=f'行情类型={data_type}'):
        underlying_spot('SPX', feed, now)


def test_missing_tick_has_a_distinct_diagnostic():
    feed = dict(ticker=NS(marketDataType=1), observation={'last': None})
    with pytest.raises(ValueError, match='尚未收到'):
        underlying_spot('SPX', feed, datetime.now(timezone.utc))
