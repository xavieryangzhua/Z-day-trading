"""Read broker funding without importing strategy workers or changing event loops."""
import math
from datetime import datetime, timezone, timedelta
from ib_insync import Forex
from paper_logic import quote


def available_funds_usd(ib,account,ticker=None):
    """Broker AvailableFunds, converted with a fresh EUR/USD bid when necessary."""
    rows=[v for v in ib.accountSummary(account) if v.account==account and v.tag=='AvailableFunds']
    currency=next((c for c in ('USD','EUR') if any(v.currency==c for v in rows)),None)
    if currency is None:raise ValueError('未收到 USD/EUR 账户可用资金，禁止使用假定购买力。')
    values=[float(v.value) for v in rows if v.currency==currency]
    if not all(math.isfinite(v) for v in values):raise ValueError('账户可用资金无效。')
    funds=min(values)
    if currency=='USD':return max(0.,funds),ticker
    if ticker is None:
        contract=Forex('EURUSD')
        if not ib.qualifyContracts(contract):raise ValueError('无法核验 EUR/USD 合约。')
        ticker=ib.reqMktData(contract)
        deadline=datetime.now(timezone.utc)+timedelta(seconds=4)
        while quote(ticker,datetime.now(timezone.utc)) is None and datetime.now(timezone.utc)<deadline:
            ib.sleep(.1)
    prices=quote(ticker,datetime.now(timezone.utc))
    if prices is None:raise ValueError('EUR/USD 实时汇率不可用，暂停新增；不使用假定汇率。')
    return max(0.,funds*prices[0]),ticker
