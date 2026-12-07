import sys,json,sqlite3,shutil,argparse
from pathlib import Path
from collections import Counter
from datetime import datetime, timezone
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store
parser=argparse.ArgumentParser()
parser.add_argument('--ledger-only',action='store_true',help='Back up exclusions and ideas only; all immutable research runs remain in the original database.')
args=parser.parse_args()
folder=store.HOME/'backups'/datetime.now(timezone.utc).strftime('before-prune-%Y%m%dT%H%M%S%fZ');folder.mkdir(parents=True,exist_ok=False)
with store.locked():
 active={x['id'] for x in store._read() if x['kind']=='buy'}
 if not args.ledger_only:
  with store.connect() as src,sqlite3.connect(folder/'research.sqlite3') as dst:src.backup(dst)
 shutil.copy2(store.HOME/'ideas.json',folder/'ideas.json')
 with store.connect() as db:
  db.execute('''CREATE TABLE IF NOT EXISTS excluded_combinations(symbol TEXT, buy_id TEXT, sell_id TEXT, created TEXT, reason TEXT, evidence TEXT, PRIMARY KEY(symbol,buy_id,sell_id))''')
  (folder/'exclusions-before.json').write_text(json.dumps([dict(r) for r in db.execute('SELECT * FROM excluded_combinations')],ensure_ascii=False,indent=2))
  spy=db.execute('SELECT idea_id,id,summary FROM runs WHERE id IN (SELECT max(id) FROM runs GROUP BY idea_id)').fetchall()
  other=db.execute('SELECT symbol,idea_id,id,summary FROM stock_runs WHERE id IN (SELECT max(id) FROM stock_runs GROUP BY symbol,idea_id)').fetchall()
  records=[]
  for symbol,r in [('SPY',r) for r in spy]+[(r['symbol'],r) for r in other]:
   if r['idea_id'] not in active:continue
   for v in json.loads(r['summary']):
    if not v['trades']:continue
    if v['mean_return']<0 or v['win_rate']<.45:
     reason='平均净收益率<0或胜率<45%'
     evidence={'run_id':r['id'],'summary':v}
     inserted=db.execute('INSERT OR IGNORE INTO excluded_combinations VALUES(?,?,?,?,?,?)',(symbol,r['idea_id'],v['sell_id'],store.now(),reason,json.dumps(evidence,ensure_ascii=False)))
     if inserted.rowcount:
      records.append({'symbol':symbol,'buy_id':r['idea_id'],**evidence})
  (folder/'removed-combinations.json').write_text(json.dumps(records,ensure_ascii=False,indent=2))
  print('Excluded',len(records),dict(Counter(r['symbol'] for r in records)),'backup',folder)
