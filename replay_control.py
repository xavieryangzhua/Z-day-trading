"""Explicit start/cancel of local historical simulations, independent of Streamlit."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import os
import subprocess
import sys

import store
import replay_store as book
from replay_engine import validate


def code_snapshot():
    names = ('replay_engine.py', 'daily_limits.py','replay_parameters.py', 'replay_data.py', 'replay_store.py', 'replay_control.py', 'scripts/run_replay.py',
             'engine.py', 'equities.py', 'store.py', 'paper_logic.py', 'local_sim.py',
             'option_pricing.py', 'research_pricing.py', 'risk_metrics.py', 'option_expiry.py', 'return_risk.py')
    return {n: (store.ROOT/n).read_text() for n in names}


@contextmanager
def worker_lock(blocking=False):
    store.HOME.mkdir(parents=True, exist_ok=True)
    with (store.HOME/'replay-worker.lock').open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            raise ValueError('已有后台历史回放正在执行。') from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def start(config):
    validate(config)
    with worker_lock():
        # Holding the worker lock proves that no replay engine is running.
        for old in book.jobs():
            age = (datetime.now(timezone.utc)-datetime.fromisoformat(old['updated'])).total_seconds()
            if old['status'] == 'running' or (old['status'] == 'queued' and age > 30):
                book.update(old['id'], status='failed', error='后台进程已中断；部分日志保留，请新建回放。')
        sid = book.create(config, store.digest(code_snapshot()))
        try:
            env = {**os.environ, 'ZDAY_STORAGE': str(store.HOME), 'OMP_NUM_THREADS': '1',
                   'OPENBLAS_NUM_THREADS': '1', 'MKL_NUM_THREADS': '1', 'VECLIB_MAXIMUM_THREADS': '1'}
            with (store.HOME/'replay-worker.log').open('a') as log:
                subprocess.Popen([sys.executable, '-u', str(store.ROOT/'scripts/run_replay.py'), sid],
                                 cwd=store.ROOT, stdout=log, stderr=log, env=env, start_new_session=True)
        except Exception as exc:
            book.update(sid, status='failed', error=str(exc))
            raise
    return sid
