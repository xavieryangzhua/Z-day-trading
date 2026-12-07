"""Explicit Live launch; independent process, ledger, lock and endpoint."""
import json
import math
import subprocess
import sys
from datetime import datetime, timezone

import live_profile as profile
import store


def probe_problem(probe_result, port, account, funding_mode='usd_cash'):
    """Use the same eligibility explanation in the UI and final launch guard."""
    if not probe_result:
        return '尚未完成只读检查。请点击「只读检查Live连接」。'
    if probe_result.get('readonly') is not True or probe_result.get('connected') is not True:
        return '只读连接检查未通过，请重新检查 Gateway 连接。'
    if probe_result.get('port') != port or probe_result.get('account') != account:
        return '端口或账户与上次检查不同，请对当前设置重新进行只读检查。'
    if funding_mode not in profile.FUNDING_MODES or probe_result.get('funding_mode','usd_cash')!=funding_mode:
        return '资金口径已改变，请重新进行只读检查。'
    try:
        age=(datetime.now(timezone.utc)-datetime.fromisoformat(probe_result['time'])).total_seconds()
    except (KeyError,TypeError,ValueError):
        return '检查时间无效，请重新进行只读检查。'
    if not 0<=age<=60:
        return '只读检查已过期（有效期60秒），请重新检查后启动。'
    if probe_result.get('flat') is not True:
        return '账户仍有持仓或挂单，无法启动新策略；请先在 IBKR 核对。'
    cash=probe_result.get('available_funds_usd' if funding_mode=='account_funds' else 'usd_cash')
    label='账户可用资金（美元折算）' if funding_mode=='account_funds' else 'USD 现金'
    if type(cash) not in (int,float) or not math.isfinite(cash):
        return f'尚未读到可核验的 {label}，无法启动；请重新检查。'
    if cash<=0:
        return f'已读取 {label}，但余额不大于0，无法启动。'
    return ''


def start(config, probe_result):
    profile.validate(config)
    problem=probe_problem(probe_result,config['port'],config['account'],config['funding_mode'])
    if problem:raise ValueError(problem)
    book=profile.repository()
    current={c['id']:c for c in book.candidates(config['execution_profile'])}
    if any(current.get(c['id'])!=c for c in config['combos']):raise ValueError('研究组合已变化，请刷新参数。')
    code=profile.code_snapshot()
    config={**config,'execution_code':code,'execution_code_hash':store.digest(code)}
    sid=book.new_session(config)
    try:
        with (profile.runtime_dir()/'live-worker.log').open('a') as log:
            subprocess.Popen(['/usr/bin/caffeinate','-i','-s',sys.executable,'-u',str(store.ROOT/'live_worker.py'),sid],
                cwd=store.ROOT,stdout=log,stderr=log,start_new_session=True)
    except Exception as exc:
        book.status(sid,'failed',str(exc));raise
    return sid


def probe(port,account,funding_mode='usd_cash'):
    profile.endpoint(port,account)
    if funding_mode not in profile.FUNDING_MODES:raise ValueError('Live资金口径无效。')
    result=subprocess.run([sys.executable,str(store.ROOT/'live_worker.py'),'--probe',str(port),account,funding_mode],
                          cwd=store.ROOT,capture_output=True,text=True,timeout=25)
    for line in reversed(result.stdout.splitlines()):
        try:return json.loads(line)
        except ValueError:continue
    return dict(connected=False,message='Live只读检查未返回有效结果。')
