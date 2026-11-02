"""Launch a persistent Paper process independently of Streamlit reruns."""
import subprocess
import sys
import paper_store as book


def start(config):
    config={**config,'web_controls':4 if config.get('execution_profile')=='local_script_v1' else 2}
    book.validate(config)
    valid={c['id']:c for c in book.candidates(config.get('execution_profile'))}
    if any(c['symbol'] not in config['symbols'] or valid.get(c['id'])!=c for c in config['combos']):
        raise ValueError('组合已经过期或不属于所选标的，请刷新。')
    if config.get('execution_profile')=='local_script_v1':
        from paper_profile import code_snapshot
        code=code_snapshot()
        config={**config,'execution_code':code,'execution_code_hash':book.store.digest(code)}
    sid=book.new_session(config)
    try:
        with (book.store.HOME/('paper-spx-runtime.log' if config['symbols']==['SPX'] else 'paper-worker.log')).open('a') as log:
            subprocess.Popen(['/usr/bin/caffeinate','-i','-s',sys.executable,'-u',str(book.store.ROOT/'paper_worker.py'),sid],cwd=book.store.ROOT,
                             stdout=log,stderr=log,start_new_session=True)
    except Exception as exc:
        book.status(sid,'failed',str(exc));raise
    return sid


def probe():
    import json
    result=subprocess.run([sys.executable,str(book.store.ROOT/'scripts/check_paper_connection.py')],cwd=book.store.ROOT,capture_output=True,text=True,timeout=20)
    for line in reversed(result.stdout.splitlines()):
        try:return json.loads(line)
        except ValueError:continue
    return dict(connected=False,message='连接检查未返回有效结果，请确认Paper Gateway已登录且4002端口开放')
