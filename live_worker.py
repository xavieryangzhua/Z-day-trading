"""Live adapter reuses Paper execution; account and repository remain isolated."""
import asyncio
import json
import math
import sys
from datetime import datetime, timezone

# ib_insync needs a loop when launched outside Streamlit's main thread.
if __name__=='__main__':asyncio.set_event_loop(asyncio.new_event_loop())
from ib_insync import IB
import live_profile as profile
from paper_profile_worker import ProfileWorker


from broker_funding import available_funds_usd

def usd_cash(rows, account):
    """Verified USD currency-ledger cash only; never use base-currency buying power."""
    balances=[]
    for row in rows:
        if row.account!=account or row.currency!='USD' or row.tag.removeprefix('$LEDGER-') not in ('CashBalance','TotalCashBalance'):
            continue
        try:value=float(row.value)
        except (TypeError,ValueError):continue
        if math.isfinite(value) and abs(value)<sys.float_info.max:balances.append(value)
    return min(balances) if balances else None


class LiveWorker(ProfileWorker):
    book = profile.repository()
    environment_label = 'LIVE 实盘'

    def execution_snapshot(self):
        return profile.code_snapshot()

    def connect_broker(self):
        profile.validate(self.config)
        self.ib.connect(self.config['host'],self.config['port'],clientId=profile.CLIENT_ID,readonly=False,timeout=15)

    def resolve_account(self):
        return profile.account_identity(self.ib.managedAccounts(),self.config['account'])

    def guard(self,contract):
        profile.endpoint(self.config.get('port'),self.config.get('account'))
        if (self.config.get('environment')!='live' or self.config.get('live_confirmation')!='LIVE '+self.config['account'] or
            self.ib.client.host!='127.0.0.1' or self.ib.client.port!=self.config['port'] or self.ib.client.clientId!=profile.CLIENT_ID):
            raise RuntimeError('Live订单连接身份改变，禁止提交。')
        if contract.currency!='USD':raise ValueError('Live仅支持美元报价的标准Call。')
        super().guard(contract)

    def broker_cash_balances(self):
        cash=usd_cash(self.ib.accountValues(),self.account)
        return [] if cash is None else [cash]

    def ledger(self):
        if self.config.get('funding_mode') not in profile.FUNDING_MODES:raise ValueError('Live资金口径无效。')
        result=super().ledger()
        # In margin mode super().ledger already caps the strategy budget by
        # actual AvailableFunds. Cash mode retains the additional USD cash cap.
        if self.config['funding_mode']=='usd_cash':
            result['available_cash']=min(result['available_cash'],max(0.,self.account_funds_usd()-result['reserved']))
        return result

    def account_funds_usd(self):
        funds,self.funding_quote=available_funds_usd(self.ib,self.account,getattr(self,'funding_quote',None))
        return funds


def probe(port,account,funding_mode='usd_cash'):
    profile.endpoint(port,account)
    if funding_mode not in profile.FUNDING_MODES:raise ValueError('Live资金口径无效。')
    ib=IB();ib.RequestTimeout=10
    try:
        ib.connect('127.0.0.1',port,clientId=profile.CLIENT_ID+1,readonly=True,timeout=8)
        profile.account_identity(ib.managedAccounts(),account)
        ib.reqAllOpenOrders();ib.reqPositions()
        flat=not any(p.account==account and p.position for p in ib.positions()) and not any(
            t.order.account==account and not t.isDone() for t in ib.openTrades())
        cash=usd_cash(ib.accountValues(),account)
        funds=available_funds_usd(ib,account)[0] if funding_mode=='account_funds' else None
        return dict(connected=True,readonly=True,account=account,port=port,time=datetime.now(timezone.utc).isoformat(),
                    flat=flat,usd_cash=cash,
                    funding_mode=funding_mode,available_funds_usd=funds,
                    message='Live账户身份已验证；本次只读检查未下单。行情、选约和资金在启动时重新核验。')
    except Exception as exc:return dict(connected=False,readonly=True,message=str(exc))
    finally:ib.disconnect()


if __name__=='__main__':
    if len(sys.argv) in (4,5) and sys.argv[1]=='--probe':
        print(json.dumps(probe(int(sys.argv[2]),sys.argv[3],sys.argv[4] if len(sys.argv)==5 else 'usd_cash'),ensure_ascii=False))
    elif len(sys.argv)==2:
        from paper_worker import run_session
        run_session(sys.argv[1],LiveWorker.book,LiveWorker,profile.runtime_dir()/'live-worker.lock')
    else:raise SystemExit('需要Live会话ID或--probe PORT ACCOUNT')
