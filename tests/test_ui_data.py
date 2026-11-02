"""Regression tests for read-only views, freshness, and execution isolation."""
from contextlib import contextmanager
from datetime import date
import hashlib
import json
import sqlite3

import pytest
from streamlit.testing.v1 import AppTest

import store
import ui_data


def test_summary_never_reads_trade_blobs_and_invalidates(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'HOME', tmp_path)
    store.initialize()
    path = tmp_path / 'research.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO runs(id,created_at,idea_id,signature,engine_hash,source,snapshot,parameters,summary,trades) VALUES(1,'now','buy','sig','hash','{}','{}','{}',?,?)",
                   (json.dumps([{'sell_id': 'sell', 'trades': 3, 'win_rate': 2/3}]), 'invalid JSON: must never be read'))
    real_readonly = ui_data.readonly
    @contextmanager
    def guarded(path):
        with real_readonly(path) as db:
            def authorize(action, table, column, *_):
                if action == sqlite3.SQLITE_READ and column in ('trades', 'equity'):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorize)
            yield db
    monkeypatch.setattr(ui_data, 'readonly', guarded)
    run = ui_data.latest('buy')
    assert ui_data.profit_counts(run) == {'sell': 2}
    assert 'trades' not in run
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE excluded_combinations(symbol,buy_id,sell_id)")
        db.execute("INSERT INTO excluded_combinations VALUES('SPY','buy','sell')")
    assert ui_data.latest('buy')['summary'] == []
    with ui_data.readonly(path) as db, pytest.raises(sqlite3.OperationalError):
        db.execute('DELETE FROM runs')


def test_file_validation_rechecks_changed_bytes(tmp_path):
    path = tmp_path / 'quotes.csv'
    path.write_text('a')
    assert ui_data.file_hash(ui_data.file_version(path)) == hashlib.sha256(b'a').hexdigest()
    path.write_text('b')
    assert ui_data.file_hash(ui_data.file_version(path)) == hashlib.sha256(b'b').hexdigest()


def test_research_browsing_does_not_sync_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'HOME', tmp_path)
    store.initialize()
    before = (tmp_path / 'research.sqlite3').read_bytes()
    def forbidden(*args, **kwargs):
        raise AssertionError('Rendering must use read-only helpers')
    monkeypatch.setattr(store, 'initialize', forbidden)
    monkeypatch.setattr(store, 'connect', forbidden)
    monkeypatch.setattr(store, 'ideas', forbidden)
    app = AppTest.from_string("import research_ui\nresearch_ui.render('结果')").run()
    assert not app.exception
    app.run()
    assert not app.exception
    assert (tmp_path / 'research.sqlite3').read_bytes() == before


def test_connection_probe_is_nonblocking_and_only_explicit(tmp_path, monkeypatch):
    from concurrent.futures import Future
    import trading_ui
    monkeypatch.setattr(store, 'HOME', tmp_path)
    future = Future()
    calls = []
    class Executor:
        def submit(self, func):
            calls.append(func)
            return future
    monkeypatch.setattr(trading_ui, 'probe_executor', lambda: Executor())
    app = AppTest.from_string("import trading_ui\ntrading_ui.render('Paper 交易')").run()
    assert not app.exception and calls == []
    next(b for b in app.button if b.label == '检查 Paper 连接').click().run()
    assert not app.exception and len(calls) == 1
    assert any('状态区继续刷新' in x.value for x in app.info)
    future.set_result({'connected': True, 'message': '测试快照', 'time': 'test'})
    app.run()
    assert not app.exception
    assert any(x.value == '测试快照' for x in app.success)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('page', ['Paper 交易', 'Live 交易', '模拟交易结果', '本地 script 交易'])
def test_opening_trading_pages_never_starts_or_initializes(tmp_path, monkeypatch, page):
    import paper_control
    import paper_store
    import trading_ui
    monkeypatch.setattr(store, 'HOME', tmp_path)
    def forbidden(*args, **kwargs):
        raise AssertionError('Page render must not execute, initialize, or read research')
    for module, name in [(paper_control, 'start'), (paper_control, 'probe'),
                         (paper_store, 'initialize'), (paper_store, 'candidates'),
                         (store, 'initialize'), (ui_data, 'research_data'), (trading_ui, 'eligible')]:
        monkeypatch.setattr(module, name, forbidden)
    app = AppTest.from_string(f'import trading_ui\ntrading_ui.render({page!r})').run()
    assert not app.exception
    app.run()
    assert not app.exception
    assert list(tmp_path.iterdir()) == []


def make_paper_db(path):
    with sqlite3.connect(path) as db:
        db.executescript('''CREATE TABLE sessions(id,created,heartbeat,status,desired,config,message);
            CREATE TABLE trades(id,session_id,symbol,signal_time,combo_id,state,payload);
            CREATE TABLE events(id INTEGER PRIMARY KEY,session_id,time,message);''')
        db.execute("INSERT INTO sessions VALUES('s','2026-11-01','2026-11-01T12:00:00+00:00','stopped','stop','{}','done')")
        for i, (stamp, state) in enumerate([
            ('2026-10-31T23:59:59-04:00', 'closed'),
            ('2026-11-01T00:00:00-04:00', 'closed'),
            ('2026-11-01T23:59:59-05:00', 'open'),
            ('2026-11-02T00:00:00-05:00', 'closed')]):
            db.execute('INSERT INTO trades VALUES(?,?,?,?,?,?,?)', (str(i), 's', 'SPX', stamp, 'c', state, '{}'))
        db.executemany("INSERT INTO events(session_id,time,message) VALUES('s','now',?)", [(str(i),) for i in range(40)])


def test_paper_day_dst_and_polling_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'HOME', tmp_path)
    path = tmp_path / 'paper.sqlite3'
    make_paper_db(path)
    before = path.read_bytes()
    assert ui_data.day_bounds(date(2026, 11, 1)) == ('2026-11-01T04:00:00+00:00', '2026-11-02T05:00:00+00:00')
    assert {r['id'] for r in ui_data.paper_history(date(2026, 11, 1))} == {'1', '2'}
    _, active, events, commands = ui_data.paper_dashboard()
    assert [r['id'] for r in active] == ['2']
    assert len(events) == 30
    assert commands == []
    assert path.read_bytes() == before


def test_local_snapshot_and_paginated_history_are_readonly(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'HOME', tmp_path)
    path = tmp_path / 'custom-account.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript('CREATE TABLE account(id,payload); CREATE TABLE events(id INTEGER PRIMARY KEY,time,kind,payload);')
        db.execute('INSERT INTO account VALUES(1,?)', (json.dumps({'cash': 3000, 'combos': ['large catalog'], 'positions': {}}),))
        db.executemany('INSERT INTO events(time,kind,payload) VALUES(?,?,?)',
                       [('2026-11-01T12:00:00+00:00', 'sell', json.dumps({'profit': p})) for p in (10, -3, 0)])
    before = path.read_bytes()
    assert ui_data.local_accounts() == [path]
    state, events = ui_data.local_snapshot(path)
    assert 'combos' not in state and len(events) == 3
    summary, rows, total = ui_data.local_history(path, date(2026, 11, 1), limit=1, offset=1)
    assert summary == {'closed': 3, 'net': 7, 'wins': 1}
    assert total == 3 and len(rows) == 1
    assert rows[0]['payload']['profit'] == -3
    app = AppTest.from_string("import trading_ui\ntrading_ui.render('本地 script 交易')").run()
    assert not app.exception
    assert path.read_bytes() == before
