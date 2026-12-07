"""Explicit history-only download from the user's logged-in local Gateway.

Uses readonly=True; no trading controls, order submission, or account mutations.
Keeps additions in replay supplements, preserving frozen research source hashes.
"""
import argparse
import asyncio
from datetime import date,datetime,timedelta,timezone
import fcntl
import json
from pathlib import Path
import re
import shutil
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pandas as pd
import replay_data as data
import store


def write_json(path,value):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n');tmp.replace(path)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,choices=(4001,4002),default=4002)
    parser.add_argument('--end',type=date.fromisoformat,required=True)
    args=parser.parse_args()
    if not data.completed_session(args.end):raise ValueError('只能下载已收盘的纽约交易日')
    asyncio.set_event_loop(asyncio.new_event_loop())
    from ib_insync import IB,Index,Stock,util
    symbols=('SPY',*data.SYMBOLS)
    with (store.HOME/'market-data-update.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        base,extra=data.manifests();folder=data.supplement_dir();folder.mkdir(parents=True,exist_ok=True)
        backup=store.HOME/'backups'/('download-'+datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S'))
        backup.mkdir(parents=True)
        manifest=folder/'sources.json'
        if manifest.exists():shutil.copy2(manifest,backup/'supplement-sources.json')
        missing={s:sorted(set(data.session_dates(date.fromisoformat(min(base[s]['rows_by_day'])),args.end))
                         -set(base[s]['rows_by_day'])-set(extra.get(s,{}))) for s in symbols}
        ib=IB();ib.RequestTimeout=55
        try:
            ib.connect('127.0.0.1',args.port,clientId=319,readonly=True,timeout=10)
            accounts=ib.managedAccounts();pattern=r'U[0-9]+' if args.port==4001 else r'DU[0-9]+'
            if len(accounts)!=1 or not re.fullmatch(pattern,accounts[0]):
                raise ValueError('连接账户与Gateway端口环境不匹配，停止下载')
            print('CONNECTED readonly',args.port,flush=True)
            for symbol in symbols:
                needed=set(missing[symbol])
                if not needed:continue
                contract=Index('SPX','CBOE','USD') if symbol=='SPX' else Stock(symbol,'SMART','USD',primaryExchange='ARCA' if symbol=='SPY' else 'NASDAQ')
                qualified=ib.qualifyContracts(contract)
                if len(qualified)!=1 or contract.conId!=base[symbol]['conId']:
                    raise ValueError(f'{symbol}: 合约身份与原数据不一致')
                cursor=datetime.combine(args.end+timedelta(days=1),datetime.min.time(),data.NY)
                earliest=date.fromisoformat(min(needed))
                while cursor.date()>earliest and needed:
                    start=cursor.date()-timedelta(days=7)
                    if any(start<=date.fromisoformat(d)<cursor.date() for d in needed):
                        print('DOWNLOAD',symbol,'through',cursor.date()-timedelta(days=1),flush=True)
                        raw=ib.reqHistoricalData(contract,endDateTime=min(cursor,datetime.now(data.NY)),durationStr='1 W',
                            barSizeSetting='1 min',whatToShow='TRADES',useRTH=True,formatDate=2,timeout=45)
                        if not raw:raise ValueError(f'{symbol}: Gateway未返回历史行情')
                        frame=util.df(raw);frame.index=pd.DatetimeIndex(pd.to_datetime(frame['date'],utc=True)).tz_convert(data.NY)
                        for d,day in frame.groupby(frame.index.date):
                            key=d.isoformat()
                            if key not in needed:continue
                            clean=day[['open','high','low','close','volume']]
                            data.validate_bars(clean,symbol)
                            file=folder/f'{symbol}_{key}.csv';out=clean.copy()
                            out.insert(0,'timestamp',clean.index.tz_convert('UTC').astype(str))
                            tmp=file.with_suffix('.tmp');out.to_csv(tmp,index=False);tmp.replace(file)
                            extra.setdefault(symbol,{})[key]=dict(file=file.name,sha256=data.digest_file(file),rows=len(clean),
                                conId=contract.conId,retrieved_at=datetime.now(timezone.utc).isoformat(),
                                source=f'IBKR TRADES / {"Live" if args.port==4001 else "Paper"} Gateway readonly / RTH 1min')
                            needed.remove(key)
                        write_json(manifest,extra)
                        ib.sleep(1)
                    cursor-=timedelta(days=7)
                if needed:raise ValueError(f'{symbol}: 未补齐 {sorted(needed)}')
        finally:ib.disconnect()
        report=dict(through=args.end.isoformat(),readonly=True,port=args.port,backup=str(backup),symbols={})
        for symbol in symbols:
            dates=missing[symbol] or [args.end.isoformat()]
            days,hv,_=data.load(symbol,dates)
            counts={d:len(days[d]) for d in missing[symbol]}
            report['symbols'][symbol]=dict(downloaded_rows=sum(counts.values()),rows_by_day=counts,
                last_complete_day=args.end.isoformat(),hv_verified=list(hv))
            print('VERIFIED',symbol,counts,flush=True)
        report['total_downloaded_rows']=sum(r['downloaded_rows'] for r in report['symbols'].values())
        report['state']='complete';report['checked_at']=datetime.now(timezone.utc).isoformat()
        write_json(store.HOME/f'history-download-audit-{datetime.now(data.NY):%Y%m%d}.json',report)
        print('COMPLETE',report['total_downloaded_rows'],flush=True)


if __name__=='__main__':main()
