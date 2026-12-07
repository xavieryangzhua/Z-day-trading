"""Live identity and capital settings, separate from shared strategy defaults."""
import copy
import json
import re
from pathlib import Path

import store
import paper_profile
import shared_parameters
from paper_capital import principal

CLIENT_ID = 307
PORTS = (4001, 7496)
FUNDING_MODES = ('usd_cash','account_funds')


def runtime_dir():
    return Path.home()/'Library'/'Application Support'/'Z-Day-Trading'/'live'


def database_path():
    return runtime_dir()/'live.sqlite3'


def defaults():
    file=store.HOME/'live-defaults.json'
    own=json.loads(file.read_text()) if file.exists() else {}
    values=paper_profile.defaults() or dict(symbols=[],threshold_mode='percent',take_profit=25.,stop_loss=20.,strategy_exit=True)
    values={k:v for k,v in values.items() if k in shared_parameters.FIELDS}
    values.update(initial_cash=principal(own.get('initial_cash',3000.)),
                  host='127.0.0.1',port=own.get('port'),account=own.get('account',''),
                  funding_mode=own.get('funding_mode','usd_cash'))
    return values


def endpoint(port, account):
    if type(port) is not int or port not in PORTS:
        raise ValueError('请先选择本机Live Gateway 4001或Live TWS 7496；不接受Paper端口。')
    if not isinstance(account,str) or not re.fullmatch(r'U[0-9]+',account):
        raise ValueError('请输入独立个人实盘U账户；不接受DU模拟账户或多账户顾问结构。')


def account_identity(accounts, expected):
    if list(accounts)!=[expected] or not re.fullmatch(r'U[0-9]+',expected or ''):
        raise RuntimeError('Live账户不匹配：必须仅连接指定U实盘账户，拒绝DU或其他账户。')
    return expected


def save_defaults(values, expected_revision=None):
    import shared_parameters
    import replay_parameters
    replay_parameters.validate(values)
    cash=principal(values.get('initial_cash',3000.))
    funding=values.get('funding_mode','usd_cash')
    if funding not in FUNDING_MODES:raise ValueError('Live资金口径无效。')
    port=values.get('port');account=values.get('account','').strip()
    if port is not None and port not in PORTS:raise ValueError('无效Live端口。')
    if account and not re.fullmatch(r'U[0-9]+',account):raise ValueError('Live账户必须为U实盘账户。')
    shared_parameters.save(values,'Live',expected_revision)
    store.HOME.mkdir(parents=True,exist_ok=True)
    path=store.HOME/'live-defaults.json';temp=path.with_suffix('.tmp')
    temp.write_text(json.dumps(dict(initial_cash=cash,port=port,account=account,funding_mode=funding),ensure_ascii=False,indent=2)+'\n')
    temp.replace(path)


def build(settings, combos, confirmation):
    values=copy.deepcopy(settings)
    for key in ('host','port','account'):values.pop(key,None)
    funding=values.get('funding_mode','usd_cash')
    config=paper_profile.build(values,combos,funding_mode=funding)
    config.update(environment='live',host='127.0.0.1',port=settings.get('port'),
                  account=settings.get('account','').strip(),client_id=CLIENT_ID,
                  live_confirmation=confirmation,web_controls=4)
    config['option_prequote']=True
    return config


def validate(config):
    if config.get('environment')!='live':raise ValueError('Live账本拒绝非Live配置。')
    endpoint(config.get('port'),config.get('account'))
    if config.get('host')!='127.0.0.1' or config.get('client_id')!=CLIENT_ID:raise ValueError('Live连接配置不受支持。')
    if config.get('live_confirmation')!='LIVE '+config['account']:raise ValueError('尚未明确确认实盘账户及启动真实交易。')
    if not paper_profile.is_profile(config) or config.get('capital_series'):raise ValueError('Live仅支持独立手动启动的共享执行方案。')
    if config.get('funding_mode') not in FUNDING_MODES:raise ValueError('Live资金口径无效。')
    if type(config.get('option_prequote',False)) is not bool:raise ValueError('期权预热开关无效。')
    # Reuse all strategy validation without weakening Paper's endpoint guard.
    paper_config={**config,'environment':'paper','port':4002}
    import paper_store
    paper_store.validate(paper_config)
    if (config.get('entry_type')!='LMT' or config.get('exit_type')!='MKT' or
        config.get('entry_offset')!=0 or config.get('exit_offset')!=0 or config.get('tif')!='DAY' or
        config.get('web_controls')!=4 or config.get('auto_trade') is not True):
        raise ValueError('Live仅支持零偏移限价买入、DAY委托和共享逐笔风控。')


def code_snapshot():
    names=('live_profile.py','live_worker.py','live_control.py','execution_store.py')
    return {**paper_profile.code_snapshot(),**{name:(store.ROOT/name).read_text() for name in names}}


def repository():
    from execution_store import SessionStore
    return SessionStore(database_path,validate)
