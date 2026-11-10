"""Explicit Live launch; independent process, ledger, lock and endpoint."""
import json
import subprocess
import sys
from datetime import datetime, timezone

import live_profile as profile
import store


def start(config, probe_result):
    profile.validate(config)
    try:
        age=(datetime.now(timezone.utc)-datetime.fromisoformat(probe_result['time'])).total_seconds()
        valid=(probe_result['readonly'] is True and probe_result['connected'] is True and
               probe_result['account']==config['account'] and probe_result['port']==config['port'] and
               0<=age<=60 and probe_result['flat'] is True and probe_result['usd_cash']>0)
    except (KeyError,TypeError,ValueError):valid=False
    if not valid:raise ValueError('请先完成60秒内、同一端口和账户的只读检查，确认空仓、无挂单及USD现金。')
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


def probe(port,account):
    profile.endpoint(port,account)
    result=subprocess.run([sys.executable,str(store.ROOT/'live_worker.py'),'--probe',str(port),account],
                          cwd=store.ROOT,capture_output=True,text=True,timeout=25)
    for line in reversed(result.stdout.splitlines()):
        try:return json.loads(line)
        except ValueError:continue
    return dict(connected=False,message='Live只读检查未返回有效结果。')
