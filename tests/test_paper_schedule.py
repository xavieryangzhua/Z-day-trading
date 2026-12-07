import copy
from datetime import datetime, timezone
import json

import pytest

import paper_calendar as cal
import paper_capital as capital
import paper_profile as profile
import paper_schedule as schedule
import paper_store as book
import paper_control
import store
from test_paper_profile import settings
from test_replay import combo

SERIES='a'*32


def test_service_repair_requires_paused_plan_and_does_not_change_parameters(monkeypatch,tmp_path):
    import plistlib
    from types import SimpleNamespace
    monkeypatch.setattr(store,'HOME',tmp_path/'storage')
    store.HOME.mkdir()
    monkeypatch.setattr(schedule.Path,'home',lambda:tmp_path)
    cfg={'enabled':True,'capital_series':SERIES,'settings':{'initial_cash':5000}}
    schedule.atomic_write(schedule.path('.json'),cfg)
    calls=[]
    monkeypatch.setattr(schedule.subprocess,'run',lambda args,**kwargs:calls.append(args) or SimpleNamespace(returncode=1))
    with pytest.raises(ValueError,match='先暂停'):schedule.restore_service()
    assert not calls
    cfg['enabled']=False;schedule.atomic_write(schedule.path('.json'),cfg)
    before=schedule.path('.json').read_bytes()
    path=tmp_path/'Library/LaunchAgents'/f'{schedule.LABEL}.plist'
    path.parent.mkdir(parents=True)
    path.write_bytes(plistlib.dumps(dict(Label=schedule.LABEL,ProgramArguments=['wrong'])))
    with pytest.raises(ValueError,match='路径'):schedule.restore_service()
    assert not calls
    path.write_bytes(plistlib.dumps(dict(Label=schedule.LABEL,ProgramArguments=[str(store.ROOT/'.venv/bin/python'),str(store.ROOT/'paper_schedule.py'),'serve'])))
    assert '保持暂停' in schedule.restore_service()
    assert [c[1] for c in calls]==['print','bootstrap']
    assert schedule.path('.json').read_bytes()==before


@pytest.fixture
def env(monkeypatch,tmp_path):
    monkeypatch.setattr(store,'HOME',tmp_path)
    book.initialize()
    cfg=dict(enabled=True,capital_series=SERIES,settings=settings(),gateway=str(schedule.GATEWAY))
    cfg['settings_hash']=store.digest(cfg['settings'])
    schedule.atomic_write(schedule.path('.json'),cfg)
    supervisor=schedule.Supervisor()
    supervisor.keep_awake=lambda enabled:None
    supervisor.open_gateway=lambda cfg:None
    monkeypatch.setattr(paper_control,'probe',lambda:dict(connected=True,portfolio=[]))
    monkeypatch.setattr(book,'candidates',lambda *args:[combo()])
    clock=datetime(2026,11,3,9,25,tzinfo=cal.NY)
    supervisor.clock=lambda:clock
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return clock.astimezone(tz or timezone.utc)
    monkeypatch.setattr(profile,'datetime',Clock)
    return supervisor,cfg,clock


def insert_session(sid,day='2026-11-02',state='stopped',series=SERIES,heartbeat=None,seed=None):
    cfg=dict(capital_series=series,trade_date=day,initial_cash=3000.)
    if seed is not None:cfg.update(initial_cash=seed,capital_seed=seed)
    now=(heartbeat or datetime.now(timezone.utc)).isoformat()
    with book.connect() as db:
        db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?,?)',
            (sid,day,now,state,'run',json.dumps(cfg),'test'))


def settlement(sid,profit=-100,tid='t',confirmed=True):
    buy=dict(shares=1,price=20.,commission=1. if confirmed else None)
    sell=dict(shares=1,price=(profit+2002)/100,commission=1. if confirmed else None)
    p=dict(remaining_quantity=0,fees_confirmed=confirmed,net_profit=profit if confirmed else None,
        orders=[dict(role='entry',fills=[buy]),dict(role='exit',fills=[sell])])
    with book.connect() as db:
        db.execute('INSERT INTO trades VALUES(?,?,?,?,?,?,?)',(tid,sid,'SPX',tid,'x','closed',json.dumps(p)))


@pytest.mark.parametrize('stamp,phase',[
    ('2026-11-03T09:14:59-05:00','waiting'),('2026-11-03T09:15:00-05:00','gateway'),
    ('2026-11-03T09:25:00-05:00','start'),('2026-11-03T09:34:59-05:00','start'),
    ('2026-11-03T09:35:00-05:00','trading'),('2026-11-03T15:59:00-05:00','closing'),
    ('2026-11-26T09:30:00-05:00','holiday'),('2026-11-07T09:30:00-05:00','holiday'),
    ('2026-11-27T12:59:00-05:00','closing'),('2027-11-26T12:59:00-05:00','closing'),
    ('2027-12-24T09:30:00-05:00','holiday'),('2028-07-03T12:59:00-04:00','closing'),
    ('2026-03-09T13:25:00+00:00','start'),('2026-11-03T14:25:00+00:00','start'),
])
def test_exchange_clock(stamp,phase):
    assert cal.phase(datetime.fromisoformat(stamp))[0]==phase


def test_unknown_calendar_year_stops():
    with pytest.raises(ValueError):cal.phase(datetime(2029,1,2,tzinfo=cal.NY))


def test_once_daily_claim_survives_daemon_restart(env,monkeypatch):
    s,cfg,now=env;calls=[]
    monkeypatch.setattr(paper_control,'start',lambda config:calls.append(config) or 'new')
    assert s.tick(now)['code']=='starting'
    assert calls[0]['initial_cash']==3000 and calls[0]['port']==4002
    assert calls[0]['scheduled_close']=='2026-11-03T16:00:00-05:00'
    assert s.tick(now)['code']=='review'  # Process creation result alone is never enough to retry.
    s2=schedule.Supervisor();s2.keep_awake=lambda e:None
    assert s2.tick(now)['code']=='review'
    assert len(calls)==1


def test_spawn_failure_claim_prevents_retry(env,monkeypatch):
    s,_,now=env
    def fail(c):raise OSError('spawn failed')
    monkeypatch.setattr(paper_control,'start',fail)
    with pytest.raises(OSError):s.tick(now)
    assert schedule.journal('2026-11-03')['state']=='failed'
    assert s.tick(now)['code']=='review'


def test_slow_preflight_cannot_start_after_deadline(env,monkeypatch):
    s,_,now=env
    s.clock=lambda:now.replace(minute=35)
    monkeypatch.setattr(paper_control,'start',lambda c:pytest.fail('late startup'))
    assert s.tick(now)['code']=='missed'
    assert not schedule.journal('2026-11-03')


def test_login_retries_do_not_claim_and_have_no_orders(env,monkeypatch):
    s,_,now=env
    monkeypatch.setattr(paper_control,'probe',lambda:dict(connected=False))
    monkeypatch.setattr(paper_control,'start',lambda c:pytest.fail('no startup before login'))
    assert s.tick(now)['code']=='login'
    assert schedule.journal('2026-11-03') is None
    assert s.tick(now.replace(hour=10))['code']=='missed'


def test_existing_positions_block_start(env,monkeypatch):
    s,_,now=env
    monkeypatch.setattr(paper_control,'probe',lambda:dict(connected=True,portfolio=[{'quantity':1}]))
    assert s.tick(now)['code']=='review'
    assert not schedule.journal('2026-11-03')


def test_manual_session_and_stale_session_never_adopted(env):
    s,_,now=env
    insert_session('manual','2026-11-03','running',None,now)
    assert s.tick(now)['code']=='manual'
    with book.connect() as db:db.execute("UPDATE sessions SET heartbeat='2026-11-02T20:00:00+00:00'")
    assert s.tick(now)['code']=='review'
    assert book.desired('manual')=='run'


def test_close_requests_only_owned_worker_flatten(env):
    s,_,now=env
    now=now.replace(hour=15,minute=59)
    insert_session('own','2026-11-03','running',SERIES,now)
    assert s.tick(now)['code']=='running'
    assert book.desired('own')=='flatten'
    with book.connect() as db:db.execute("UPDATE sessions SET status='stopped'")
    assert s.tick(now)['code']=='finished'


def test_pause_does_not_flatten_or_reset_capital(env):
    s,cfg,now=env
    insert_session('own','2026-11-03','running',SERIES,now)
    schedule.configure(False)
    assert s.tick(now)['code']=='paused'
    assert book.desired('own')=='run'
    assert schedule.read_config()['capital_series']==SERIES


def test_capital_carries_confirmed_profit_only_and_ignores_old_manual(env,monkeypatch):
    s,_,now=env
    insert_session('a');settlement('a',-700,'a-trade')
    insert_session('b',series=None);settlement('b',-900,'b-trade')
    result=capital.balance(SERIES,'2026-11-03')
    assert result['initial_cash']==2300 and result['capital_prior_sessions']==['a']
    calls=[];monkeypatch.setattr(paper_control,'start',lambda c:calls.append(c) or 'new')
    assert s.tick(now)['code']=='starting'
    assert calls[0]['initial_cash']==2300
    capital.validate(calls[0])
    with pytest.raises(ValueError):capital.validate({**calls[0],'initial_cash':3000})


def test_floor_persists_across_days(env):
    s,_,now=env
    insert_session('loss');settlement('loss',-1001)
    assert s.tick(now)['code']=='floor'
    assert s.tick(now.replace(day=4))['code']=='floor'
    assert capital.balance(SERIES,'2026-11-04')['initial_cash']==1999
    assert not schedule.journal('2026-11-03')


@pytest.mark.parametrize('problem',['fees','unresolved','failed','remaining','cancelled_fill','shares'])
def test_unsettled_capital_blocks_next_day(env,problem):
    s,_,now=env
    insert_session('a',state='failed' if problem=='failed' else 'stopped')
    settlement('a',confirmed=problem!='fees')
    with book.connect() as db:
        t=db.execute('SELECT payload FROM trades').fetchone()
        payload=json.loads(t['payload'])
        if problem=='remaining':payload['remaining_quantity']=1
        if problem=='shares':payload['orders'][1]['fills'][0]['shares']=2
        db.execute('UPDATE trades SET payload=?,state=?',(json.dumps(payload),
            'open' if problem=='unresolved' else 'cancelled' if problem=='cancelled_fill' else 'closed'))
    with pytest.raises(ValueError):s.tick(now)
    assert not schedule.journal('2026-11-03')


def test_exact_2000_is_allowed_and_cancelled_unfilled_costs_zero(env):
    _,_,now=env
    insert_session('a');settlement('a',-1000)
    with book.connect() as db:
        db.execute('INSERT INTO trades VALUES(?,?,?,?,?,?,?)',('cancelled','a','SPX','cancelled','x','cancelled','{}'))
    values=capital.balance(SERIES,'2026-11-03')
    assert values['initial_cash']==2000
    config=profile.build(settings(),[combo()]);config.update(values,scheduled_close=cal.session(now.date())[1].isoformat())
    book.validate(config)


def test_reading_status_does_not_create_or_start(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'HOME',tmp_path)
    assert schedule.status()['enabled'] is False
    assert not list(tmp_path.iterdir())


def test_configure_explicitly_snapshots_parameters_without_reset(env,monkeypatch):
    _,_,_=env
    monkeypatch.setattr(profile,'defaults',lambda:{**settings(),'take_profit':31})
    monkeypatch.setattr(schedule,'GATEWAY',store.HOME)
    schedule.configure(False);schedule.configure(True)
    cfg=schedule.read_config()
    assert cfg['capital_series']==SERIES and cfg['settings']['take_profit']==31
    assert cfg['settings_hash']==store.digest(cfg['settings'])
    assert not schedule.path('-days.json').exists()


def test_custom_principal_carries_profit_to_next_day(env,monkeypatch):
    s,cfg,now=env
    cfg.update(capital_seed=5000.)
    cfg['settings']['initial_cash']=5000.
    cfg['settings_hash']=store.digest(cfg['settings'])
    schedule.atomic_write(schedule.path('.json'),cfg)
    assert capital.balance(SERIES,'2026-11-02',5000.)['initial_cash']==5000.
    insert_session('a',seed=5000.);settlement('a',-700.)
    calls=[]
    monkeypatch.setattr(paper_control,'start',lambda config:calls.append(config) or 'new')
    assert s.tick(now)['code']=='starting'
    assert calls[0]['initial_cash']==4300.
    assert calls[0]['capital_seed']==calls[0]['execution_settings']['initial_cash']==5000.
    book.validate(calls[0])
    with pytest.raises(ValueError):book.validate({**calls[0],'capital_seed':3000.})


@pytest.mark.parametrize('day,state',[('2026-11-02','stopped'),('2026-11-03','failed'),('2026-11-03','running')])
def test_started_series_principal_locked_and_rejected_update_atomic(env,monkeypatch,day,state):
    insert_session('a',day=day,state=state)
    monkeypatch.setattr(profile,'defaults',lambda:{**settings(),'initial_cash':5000.})
    monkeypatch.setattr(schedule,'GATEWAY',store.HOME)
    before=schedule.path('.json').read_bytes()
    with pytest.raises(ValueError,match='首次本金已锁定'):schedule.configure(True)
    assert schedule.path('.json').read_bytes()==before


def test_principal_can_change_before_first_auto_session(env,monkeypatch):
    monkeypatch.setattr(profile,'defaults',lambda:{**settings(),'initial_cash':6000.})
    monkeypatch.setattr(schedule,'GATEWAY',store.HOME)
    schedule.configure(True)
    cfg=schedule.read_config()
    assert cfg['capital_series']==SERIES and cfg['capital_seed']==6000.
    assert schedule.status()['capital_seed']==6000.
    assert not schedule.path('-days.json').exists()


def test_capital_two_days_and_changed_receipt_invalidates_snapshot(env):
    insert_session('a','2026-10-30');settlement('a',200,'one')
    insert_session('b','2026-11-02');settlement('b',-300,'two')
    with book.connect() as db:
        cfg=json.loads(db.execute("SELECT config FROM sessions WHERE id='b'").fetchone()['config'])
        cfg['initial_cash']=3200
        db.execute("UPDATE sessions SET config=? WHERE id='b'",(json.dumps(cfg),))
    values=capital.balance(SERIES,'2026-11-03')
    assert values['initial_cash']==2900
    cfg={**values,'trade_date':'2026-11-03'}
    capital.validate(cfg)
    with book.connect() as db:
        payload=json.loads(db.execute("SELECT payload FROM trades WHERE id='two'").fetchone()['payload'])
        payload['orders'][0]['fills'][0]['commission']=2
        db.execute("UPDATE trades SET payload=? WHERE id='two'",(json.dumps(payload),))
    with pytest.raises(ValueError):capital.validate(cfg)


def test_real_session_creation_and_next_day_capital_without_broker(env,monkeypatch):
    s,_,now=env
    launched=[]
    monkeypatch.setattr(paper_control.subprocess,'Popen',lambda args,**kwargs:launched.append(args))
    first=s.tick(now)
    assert first['code']=='starting'
    sid=first['session_id']
    cfg=book.session(sid)['config']
    assert cfg['initial_cash']==3000 and cfg['capital_series']==SERIES
    assert cfg['execution_code_hash']==store.digest(profile.code_snapshot())
    book.status(sid,'stopped','test closed');settlement(sid,250,'receipt1')
    tomorrow=now.replace(day=4)
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return tomorrow.astimezone(tz or timezone.utc)
    monkeypatch.setattr(profile,'datetime',Clock)
    monkeypatch.setattr(book,'now',lambda:tomorrow.astimezone(timezone.utc).isoformat())
    s.clock=lambda:tomorrow;s.last_probe=0
    second=s.tick(tomorrow)
    assert second['code']=='starting'
    cfg=book.session(second['session_id'])['config']
    assert cfg['initial_cash']==3250 and cfg['capital_prior_sessions']==[sid]
    assert len(launched)==2 and all('paper_worker.py' in a[-2] for a in launched)
    assert s.tick(tomorrow)['code']=='running'
    assert len(launched)==2
