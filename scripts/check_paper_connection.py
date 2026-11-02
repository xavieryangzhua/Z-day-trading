"""Read-only localhost Paper probe for the web UI; never sends orders."""
import asyncio,json,sys,math
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
asyncio.set_event_loop(asyncio.new_event_loop())
from ib_insync import IB
from paper_logic import paper_account
from datetime import datetime,timezone
ib=IB()
try:
    ib.connect('127.0.0.1',4002,clientId=219,readonly=True,timeout=8)
    account=paper_account(ib.managedAccounts())
    portfolio=[dict(symbol=p.contract.symbol,contract=p.contract.localSymbol,quantity=p.position,market_price=p.marketPrice if math.isfinite(p.marketPrice) else None,unrealized_pnl=p.unrealizedPNL if math.isfinite(p.unrealizedPNL) else None) for p in ib.portfolio() if p.account==account and p.position!=0]
    print(json.dumps(dict(portfolio=portfolio,connected=True,account=account[:2]+'***'+account[-3:],time=datetime.now(timezone.utc).isoformat(),message='Paper连接已验证；连接测试不会下单'),ensure_ascii=False))
except Exception as exc:
    print(json.dumps(dict(connected=False,message=str(exc)),ensure_ascii=False))
finally:ib.disconnect()
