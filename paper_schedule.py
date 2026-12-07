"""macOS Paper supervisor. Explicit enable only; one attempt per NY trading day.

The supervisor never places orders, kills a worker, or closes Gateway. The existing
Paper worker owns all execution and end-of-session reconciliation.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
import uuid

import store
from paper_paths import database_path
from paper_calendar import NY, phase, session

LABEL = 'com.zday.paper'
GATEWAY = Path.home()/'Applications/IB Gateway 10.51/IB Gateway 10.51.app'


def path(name):return store.HOME/('paper-schedule'+name)


@contextmanager
def lock():
    store.HOME.mkdir(parents=True, exist_ok=True)
    with path('.lock').open('a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def read_config():
    return json.loads(path('.json').read_text()) if path('.json').exists() else {'enabled':False}


def atomic_write(target, obj):
    tmp = target.with_suffix(target.suffix+'.tmp')
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2)+'\n')
    tmp.chmod(0o600)
    tmp.replace(target)


def configure(enabled):
    with lock():
        cfg = read_config()
        if enabled:
            import paper_profile as profile
            settings = profile.defaults()
            if not settings:raise ValueError('请先在Paper页面保存默认参数。')
            draft = profile.build(settings, [])
            profile.validate(draft)
            series=cfg.get('capital_series') or uuid.uuid4().hex
            from paper_capital import balance
            seed=profile.principal(settings.get('initial_cash',3000.))
            balance(series,datetime.now(NY).date().isoformat(),seed)
            cfg.update(version=1, capital_series=series, capital_seed=seed,
                       settings=settings, settings_hash=store.digest(settings), gateway=str(GATEWAY))
            if not GATEWAY.exists():raise ValueError('未找到本机 IB Gateway 10.51。')
        cfg['enabled'] = enabled
        atomic_write(path('.json'), cfg)
    return f"已启用每日Paper；首次本金${cfg['capital_seed']:,.2f}，之后承接已确认净盈亏。" if enabled else '已暂停后续自动启动；当前持仓仍由原后台管理至收盘。'


def current_sessions():
    file = database_path()
    if not file.exists():return []
    with sqlite3.connect(file.resolve().as_uri()+'?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        # Avoid loading the large code/combination snapshots on every heartbeat.
        rows=db.execute('''SELECT id,heartbeat,status,desired,
            json_extract(config,'$.capital_series') AS series,
            json_extract(config,'$.trade_date') AS day,
            json_extract(config,'$.initial_cash') AS initial_cash
            FROM sessions ORDER BY created''')
        return [dict(id=r['id'],heartbeat=r['heartbeat'],status=r['status'],desired=r['desired'],
            config=dict(capital_series=r['series'],trade_date=r['day'],initial_cash=r['initial_cash'])) for r in rows]


def journal(day, record=None):
    # Durable claim BEFORE process creation: a crash cannot trigger duplicate buys.
    file = path('-days.json')
    days = json.loads(file.read_text()) if file.exists() else {}
    if record is not None:
        days[day] = record
        atomic_write(file, days)
    return days.get(day)


def port_open(port=4002):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=.5):return True
    except OSError:return False


class Supervisor:
    def __init__(self):
        self.awake = None
        self.last_gateway = 0.
        self.last_probe = 0.
        self.last_message = None
        self.clock = lambda: datetime.now(NY)

    def report(self, code, message, **details):
        state = dict(code=code, message=message, updated_at=datetime.now(timezone.utc).isoformat(), **details)
        atomic_write(path('-status.json'), state)
        if message != self.last_message:
            logging.info(message)
            self.last_message = message
        return state

    def keep_awake(self, enabled):
        if enabled and (self.awake is None or self.awake.poll() is not None):
            self.awake = subprocess.Popen(['/usr/bin/caffeinate','-i','-s','-w',str(os.getpid())],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif not enabled and self.awake is not None:
            if self.awake.poll() is None:self.awake.terminate()
            self.awake.wait(timeout=3)
            self.awake = None

    def open_gateway(self, cfg):
        if port_open():return
        if time.monotonic()-self.last_gateway < 300:return
        self.last_gateway = time.monotonic()
        gateway = Path(cfg['gateway'])
        if gateway != GATEWAY or not gateway.is_dir():raise ValueError('Gateway路径无效。')
        subprocess.run(['/usr/bin/open','-g',str(gateway)],check=True,timeout=10)

    def tick(self, now=None):
        now = (now or self.clock()).astimezone(NY)
        with lock():
            cfg = read_config()
            if not cfg.get('enabled'):
                self.keep_awake(False)
                return self.report('paused','自动启动已暂停；已启动的交易后台继续管理自己的持仓。')
            p, span = phase(now)
            day = now.date().isoformat()
            rows = current_sessions()
            active = [r for r in rows if r['status'] not in ('stopped','failed')]
            own = [r for r in rows if r['config'].get('capital_series')==cfg['capital_series']]
            today = [r for r in own if r['config']['trade_date']==day]
            self.keep_awake(bool(active) or p in ('gateway','start','trading'))
            # Never adopt or flatten someone else's manual session.
            if active:
                row = active[-1]
                stale = now.astimezone(timezone.utc)-datetime.fromisoformat(row['heartbeat']) > timedelta(seconds=120)
                if stale or row['status']=='needs_review':
                    return self.report('review','Paper后台失联或需核对；禁止自动重启，请在Paper页面检查持仓。',session_id=row['id'])
                if row['config'].get('capital_series') != cfg['capital_series']:
                    return self.report('manual','已有手动Paper会话，自动程序不会重复启动或接管。')
                closing = session(datetime.fromisoformat(row['config']['trade_date']).date())[1]
                if now >= closing-timedelta(minutes=1) and row['desired']=='run':
                    import paper_store as book
                    book.control(row['id'],'flatten')
                return self.report('running','Paper后台运行中；收盘前1分钟退出，成交和持仓核对完成后停止。',session_id=row['id'],initial_cash=row['config']['initial_cash'])
            claimed = journal(day)
            if today or claimed:
                row = today[-1] if today else None
                failed = row is None or row['status']!='stopped'
                return self.report('review' if failed else 'finished',
                    '今日启动已尝试；异常需人工核对，不自动重启。' if failed else '今日Paper会话已结束；明日承接已确认净盈亏。',
                    session_id=row['id'] if row else None)
            if p in ('holiday','waiting'):
                return self.report('waiting','等待纽约交易日09:15准备Gateway、09:25准备策略、09:30开始交易。')
            if p not in ('gateway','start'):
                return self.report('missed','已超过09:35自动启动截止时间，今日不补启动；等待下个交易日。')
            from paper_capital import balance
            capital = balance(cfg['capital_series'], day, cfg.get('capital_seed',3000.))
            if capital['initial_cash'] < 2000:
                return self.report('floor',f"连续策略净值${capital['initial_cash']:.2f}低于$2000，保持停开仓；不会重置。",**capital)
            self.open_gateway(cfg)
            if p=='gateway':
                return self.report('gateway','已安排打开Gateway；请保持Paper登录，09:25只读核验连接。',**capital)
            if time.monotonic()-self.last_probe < 60:
                return self.report('login','等待下一次Paper连接检查；需要认证时请在Gateway完成登录。',**capital)
            self.last_probe = time.monotonic()
            import paper_control
            check = paper_control.probe()
            if not check.get('connected'):
                return self.report('login','Paper连接未就绪；请检查Gateway登录和4002端口。09:35前每分钟重试。',**capital)
            if check.get('portfolio'):
                return self.report('review','Paper账户已有持仓，未启动新会话；请先核对。',**capital)
            import paper_profile as profile
            import paper_store as book
            settings = cfg['settings']
            if cfg.get('settings_hash') != store.digest(settings):raise ValueError('自动交易参数快照校验失败。')
            combos = [c for c in book.candidates(profile.PROFILE) if c['symbol'] in settings['symbols']]
            config = profile.build(settings, combos)
            config.update(capital, scheduled_close=span[1].isoformat())
            book.validate(config)
            launch_now=self.clock().astimezone(NY)
            if launch_now.date()!=now.date() or phase(launch_now)[0]!='start':
                return self.report('missed','连接或配置准备超过09:35截止时间；今日不补启动。')
            journal(day, {'state':'claimed','at':now.isoformat()})
            try:
                sid = paper_control.start(config)
            except Exception as exc:
                journal(day, {'state':'failed','error':str(exc),'at':now.isoformat()})
                raise
            journal(day, {'state':'started','session_id':sid,'at':now.isoformat()})
            return self.report('starting','已启动今日Paper后台；只在开盘后对新分钟信号交易。',session_id=sid,**capital)


def status():
    cfg = read_config()
    result = dict(enabled=cfg.get('enabled',False), capital_series=cfg.get('capital_series'), capital_seed=cfg.get('capital_seed',3000.))
    if path('-status.json').exists():result.update(json.loads(path('-status.json').read_text()))
    else:result.update(code='not_running', message='自动后台尚未运行。')
    if result.get('updated_at'):
        age=(datetime.now(timezone.utc)-datetime.fromisoformat(result['updated_at'])).total_seconds()
        if age>90:result.update(code='offline',message='自动后台心跳已过期，请检查Mac后台服务；旧状态不表示仍在运行。')
    result['calendar_until'] = '2028-12-31'
    return result


def restore_service():
    """Explicit repair of the supervisor only; never enable a trading plan."""
    import plistlib
    with lock():
        if read_config().get('enabled'):
            raise ValueError('请先暂停后续自动启动，再恢复后台服务；恢复不会启用交易。')
        plist = Path.home()/'Library/LaunchAgents'/f'{LABEL}.plist'
        if not plist.exists():raise ValueError('未安装后台服务，请先安装Mac程序。')
        record=plistlib.loads(plist.read_bytes())
        expected=[str(store.ROOT/'.venv/bin/python'),str(store.ROOT/'paper_schedule.py'),'serve']
        if record.get('Label')!=LABEL or record.get('ProgramArguments')!=expected:
            raise ValueError('后台服务路径与当前项目不一致，请重新安装。')
        domain=f'gui/{os.getuid()}'
        loaded=subprocess.run(['/bin/launchctl','print',domain+'/'+LABEL],capture_output=True,timeout=10)
        if loaded.returncode:
            subprocess.run(['/bin/launchctl','bootstrap',domain,str(plist)],check=True,timeout=15)
    return '后台服务已就绪，自动交易仍保持暂停。需要交易时另行启用计划。'


def setup_wake():
    zone=Path('/etc/localtime').resolve().as_posix()
    if not zone.endswith('/Europe/Paris'):
        raise ValueError('此唤醒计划适用于Europe/Paris时区；请按当前时区重新设置。')
    existing=subprocess.run(['/usr/bin/pmset','-g','sched'],capture_output=True,text=True,check=True).stdout
    if 'Repeating power events:' in existing:
        raise ValueError('Mac已有重复电源计划，请在终端核对，避免覆盖其他计划。')
    # Hardware wake requires macOS administrator authentication. No password is stored.
    script='do shell script "/usr/bin/pmset repeat wake MTWRF 13:00:00" with administrator privileges'
    subprocess.run(['/usr/bin/osascript','-e',script],check=True,timeout=180)
    print('已设置周一至周五本机13:00唤醒；请保持不自动休眠和Mac登录。')


def dashboard():
    with lock():
        try:
            with urllib.request.urlopen('http://127.0.0.1:8510/_stcore/health', timeout=2) as r:
                if r.status != 200:raise OSError('UI unavailable')
        except OSError:
            with (store.HOME/'desktop-streamlit.log').open('a') as log:
                subprocess.Popen([sys.executable,'-m','streamlit','run',str(store.ROOT/'app.py'),
                    '--server.address=127.0.0.1','--server.port=8510','--server.headless=true'],
                    cwd=store.ROOT, stdout=log, stderr=log, start_new_session=True)
            for _ in range(30):
                if port_open(8510):break
                time.sleep(.3)
    subprocess.run(['/usr/bin/open','http://127.0.0.1:8510/paper'],check=True,timeout=10)


def serve():
    store.HOME.mkdir(parents=True,exist_ok=True)
    handler=RotatingFileHandler(path('.log'),maxBytes=2_000_000,backupCount=3)
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(message)s',handlers=[handler])
    with path('-daemon.lock').open('a') as f:
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        supervisor=Supervisor()
        while True:
            try:supervisor.tick()
            except Exception as exc:supervisor.report('error','自动程序暂停本次操作：'+str(exc))
            time.sleep(10)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action', choices=['serve','enable','pause','status','dashboard','gateway','wake','restore-service'])
    action=parser.parse_args().action
    if action=='serve':serve()
    elif action in ('enable','pause'):print(configure(action=='enable'))
    elif action=='status':print(json.dumps(status(),ensure_ascii=False))
    elif action=='restore-service':print(restore_service())
    elif action=='dashboard':dashboard()
    elif action=='gateway':subprocess.run(['/usr/bin/open',str(GATEWAY)],check=True)
    elif action=='wake':setup_wake()


if __name__=='__main__':main()
