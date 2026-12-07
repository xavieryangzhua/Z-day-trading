"""Verify unchanged fixed-hold results against the preceding independent-exit run."""
import sys,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store


def main():
    items=store.ideas()
    fixed={x['id'] for x in items if x['kind']=='sell' and x['implementation']['type']=='fixed'}
    active={x['id'] for x in items if x['kind']=='buy' and x['implementation']['type']!='rsi11_ladder'}
    checked=0;counts={}
    with store.connect() as db:
        for table in ('runs','stock_runs'):
            group='idea_id' if table=='runs' else 'symbol,idea_id'
            columns='id,idea_id,summary,parameters,source'+('' if table=='runs' else ',symbol')
            latest=db.execute(f'SELECT {columns} FROM {table} WHERE id IN (SELECT max(id) FROM {table} GROUP BY {group})').fetchall()
            for new in latest:
                if new['idea_id'] not in active:continue
                symbol='SPY' if table=='runs' else new['symbol']
                clause='' if table=='runs' else ' AND symbol=?'
                args=(new['idea_id'],new['id']) if table=='runs' else (new['idea_id'],new['id'],symbol)
                old=db.execute(f'SELECT summary,parameters,source FROM {table} WHERE idea_id=? AND id<?{clause} ORDER BY id DESC LIMIT 1',args).fetchone()
                if old is None:continue
                assert json.loads(old['parameters'])['global_take_profit'] is None
                assert json.loads(old['source'])['actual_sha256']==json.loads(new['source'])['actual_sha256']
                before={s['sell_id']:s for s in json.loads(old['summary'])}
                for s in json.loads(new['summary']):
                    if s['sell_id'] not in fixed or s['sell_id'] not in before:continue
                    assert s==before[s['sell_id']],(symbol,new['idea_id'],s['sell_id'])
                    checked+=1;counts[symbol]=counts.get(symbol,0)+1
    assert checked>0
    print(json.dumps(dict(unchanged_fixed_combinations=checked,by_symbol=counts,verified=True),ensure_ascii=False,indent=2))


if __name__=='__main__':main()
