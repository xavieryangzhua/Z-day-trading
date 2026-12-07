"""Explicit read-only history refresh and optional full research rebuild.

Preserves original CSVs/manifests and all research rows. Never starts trading.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor,as_completed
from datetime import date,datetime,timedelta,timezone
import fcntl
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import equities
import replay_data as data
import store

SYMBOLS=('SPY',*data.SYMBOLS)


def write_json(path,value):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
    tmp.replace(path)


def promote(end,backup):
    base,extra=data.manifests()
    stage=backup/'staged';stage.mkdir(parents=True)
    sources=[]
    for symbol in SYMBOLS:
        original=equities.DATA_DIR/base[symbol]['file']
        if data.digest_file(original)!=base[symbol]['sha256']:raise ValueError(f'{symbol} base hash mismatch')
        bars=data.read_csv(original)
        frames=[bars]
        used=[]
        for day,entry in sorted(extra.get(symbol,{}).items()):
            if day>end.isoformat() or day in base[symbol]['rows_by_day']:continue
            path=data.supplement_dir()/entry['file']
            if data.digest_file(path)!=entry['sha256']:raise ValueError(f'{symbol} {day} supplement hash mismatch')
            frames.append(data.read_csv(path));used.append(dict(day=day,**entry))
        import pandas as pd
        merged=pd.concat(frames).sort_index()
        data.validate_bars(merged,symbol)
        expected=set(data.session_dates(merged.index[0].date(),end))
        present={str(d) for d in merged.index.date}
        if expected-present:raise ValueError(f'{symbol} missing {sorted(expected-present)}')
        output=merged.copy();output.insert(0,'timestamp',merged.index.tz_convert('UTC').astype(str))
        target=stage/original.name;output.to_csv(target,index=False)
        record={**base[symbol], 'sha256':data.digest_file(target),'rows':len(merged),'days':len(present),
                'rows_by_day':{str(d):len(g) for d,g in merged.groupby(merged.index.date)},
                'first_bar':merged.index[0].tz_convert('UTC').isoformat(),
                'last_bar':merged.index[-1].tz_convert('UTC').isoformat(),
                'requested_end_exclusive':datetime.combine(end+timedelta(days=1),datetime.min.time(),data.NY).isoformat(),
                'updated_at':datetime.now(timezone.utc).isoformat(),
                'extension_sources':used,'previous_sha256':base[symbol]['sha256'],
                'previous_data_backup':str(backup/original.name)}
        sources.append(record)
        print('STAGED',symbol,len(merged),record['last_bar'],flush=True)
    # All nine datasets validated before replacing any active source.
    for source in sources:
        original=equities.DATA_DIR/source['file']
        shutil.copy2(original,backup/original.name)
    for path,label in ((equities.DATA_DIR/'sources.json','base-sources.json'),
                       (store.ROOT/'data/source.json','spy-source.json'),
                       (data.supplement_dir()/'sources.json','supplement-sources.json'),
                       (store.HOME/'ideas.json','ideas.json')):
        if path.exists():shutil.copy2(path,backup/label)
    write_json(backup/'promotion.json',dict(end=end.isoformat(),sources=sources,status='prepared'))
    for source in sources:
        (stage/source['file']).replace(equities.DATA_DIR/source['file'])
    write_json(equities.DATA_DIR/'sources.json',sources)
    spy=next(s for s in sources if s['symbol']=='SPY')
    original_spy=json.loads((backup/'spy-source.json').read_text())
    write_json(store.ROOT/'data/source.json',{**original_spy,**spy,
        'early_close_dates':[d for d,n in spy['rows_by_day'].items() if n==210],
        'session_rows':{'regular':spy['rows']},
        'file':str((equities.DATA_DIR/spy['file']).relative_to(store.ROOT/'data'))})
    # Keep supplement files and provenance; base now owns these dates.
    for source in sources:
        for day in source['rows_by_day']:extra.get(source['symbol'],{}).pop(day,None)
    write_json(data.supplement_dir()/'sources.json',extra)
    write_json(backup/'promotion.json',dict(end=end.isoformat(),sources=sources,status='complete'))


def research_symbol(symbol):
    import engine
    if symbol=='SPY':
        with store.locked():
            items=store._read()
            for item in items:
                if item['kind']=='buy' and item.get('implementation',{}).get('type') not in ('rsi11_ladder','spx_first_round_touch'):
                    item['realize']=False
            store._write(items)
        result=engine.run_pending()
        if result['errors']:raise ValueError(str(result['errors']))
    else:equities.run_stocks((symbol,))
    return symbol


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--end',required=True,type=date.fromisoformat)
    parser.add_argument('--rebuild',action='store_true')
    parser.add_argument('--research-only',action='store_true',help='Resume research against already verified active datasets')
    args=parser.parse_args()
    if not data.completed_session(args.end):raise ValueError('End must be a completed NY session')
    store.HOME.mkdir(parents=True,exist_ok=True)
    with (store.HOME/'market-data-update.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        status=store.HOME/'market-data-update.json'
        base,_=data.manifests()
        start=min(date.fromisoformat(max(base[s]['rows_by_day'])) for s in SYMBOLS)+timedelta(days=1)
        dates=data.session_dates(start,args.end)
        try:
            if args.research_only:
                previous=json.loads(status.read_text()) if status.exists() else {}
                backup=Path(previous['backup']) if previous.get('backup') else Path(base['SPY']['previous_data_backup']).parent
            else:
                write_json(status,dict(state='downloading',end=str(args.end)))
                if dates:data.download_missing(SYMBOLS,dates,progress=lambda m:print(m,flush=True))
                backup=store.HOME/'backups'/('market-data-'+datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S'))
                backup.mkdir(parents=True)
                write_json(status,dict(state='validating',end=str(args.end),backup=str(backup)))
                promote(args.end,backup)
            for symbol in SYMBOLS:
                days,hv,_=data.load(symbol,[args.end.isoformat()])
                print('VERIFIED',symbol,len(days[args.end.isoformat()]),'HV',hv[args.end.isoformat()],flush=True)
            done=[]
            if args.rebuild or args.research_only:
                write_json(status,dict(state='rebuilding',end=str(args.end),backup=str(backup),completed=done))
                errors={}
                with ProcessPoolExecutor(max_workers=2) as pool:
                    futures={pool.submit(research_symbol,s):s for s in SYMBOLS}
                    for future in as_completed(futures):
                        symbol=futures[future]
                        try:
                            done.append(future.result())
                            print('RESEARCH_COMPLETE',symbol,flush=True)
                        except Exception as exc:
                            errors[symbol]=str(exc);print('RESEARCH_FAILED',symbol,str(exc),flush=True)
                        write_json(status,dict(state='rebuilding',end=str(args.end),backup=str(backup),completed=done,errors=errors))
                if errors:raise ValueError(str(errors))
                import layered_research
                layered_research.run()
                print('LAYERED_RESEARCH_COMPLETE',flush=True)
            write_json(status,dict(state='complete',end=str(args.end),backup=str(backup),completed=done))
            print('ALL_COMPLETE',flush=True)
        except Exception as exc:
            previous=json.loads(status.read_text()) if status.exists() else {}
            write_json(status,{**previous,'state':'failed','error':str(exc)})
            raise


if __name__=='__main__':main()
