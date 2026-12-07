"""Offline hypothetical scenarios with real historical underlying inputs; NOT a strategy backtest."""
import json
import math
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pandas as pd
import engine
import equities
import store
from option_pricing import CallContract,historical_volatility,implied_volatility,YEAR_SECONDS


def main():
    symbols=('SPX','SPY','QQQ',*equities.SYMBOLS)
    frames={s:engine.load_data() if s=='SPY' else equities.load_stock(s) for s in symbols}
    date=min(b.index[-1].date() for b,_ in frames.values())
    asof=pd.Timestamp(f'{date} 13:00',tz='America/New_York')
    expiry=pd.Timestamp(f'{date} 16:00',tz='America/New_York')
    if str(date) in equities.EARLY_CLOSES:
        raise ValueError('Choose a normal full session for the 13:00–16:00 illustration')
    rows=[]
    for symbol,(bars,source) in frames.items():
        # Entry open is known at this time; HV excludes every close on the current date.
        spot=float(bars.loc[asof,'open'])
        closes=bars.close.resample('D').last().dropna()
        vol=historical_volatility(closes,asof)
        style='european' if symbol=='SPX' else 'american'
        contract=CallContract(symbol,spot,expiry.to_pydatetime(),style,synthetic=True)
        entry=contract.mark(spot,asof.to_pydatetime(),vol['volatility'])
        cost=entry['contract_value']
        scenarios=[]
        for minutes in (5,30,60):
            for move in (-.002,-.001,0,.001,.002):
                mark=contract.mark(spot*(1+move),(asof+pd.Timedelta(minutes=minutes)).to_pydatetime(),vol['volatility'])
                profit=mark['contract_value']-cost-2
                scenarios.append(dict(minutes=minutes,underlying_change_percent=move*100,
                                      contract_value=mark['contract_value'],net_profit=profit,
                                      net_return_percent=profit/cost*100))
        old_cost=200. if symbol in ('SPY','QQQ') else 400.
        try:
            forced_iv=implied_volatility(old_cost/100,spot,spot,(expiry-asof).total_seconds()/YEAR_SECONDS,exercise=style)
        except ValueError:
            forced_iv=None
        row=dict(symbol=symbol,entry=entry,volatility_source=vol,source=source,
                 max_contracts_with_3000=math.floor(3000/(cost+2)),
                 old_forced_cost=old_cost,iv_implied_by_old_forced_cost=forced_iv,
                 scenarios=scenarios)
        row['volatility_sensitivity']=[]
        for scale in (1.,1.5,2.):
            sigma=vol['volatility']*scale
            entry_value=contract.mark(spot,asof.to_pydatetime(),sigma)['contract_value']
            for iv_change in (.8,1.,1.2):
                exit_value=contract.mark(spot*1.001,(asof+pd.Timedelta(minutes=5)).to_pydatetime(),sigma*iv_change)['contract_value']
                row['volatility_sensitivity'].append(dict(HV_scale=scale,exit_IV_scale=iv_change,
                    entry_contract_value=entry_value,exit_contract_value=exit_value,
                    net_return_percent=(exit_value-entry_value-2)/entry_value*100,
                    label='assumption sensitivity, NOT observed IV'))
        rows.append(row)
        flat=next(x for x in scenarios if x['minutes']==5 and x['underlying_change_percent']==0)
        up=next(x for x in scenarios if x['minutes']==5 and x['underlying_change_percent']==.1)
        print(f"{symbol}: spot={spot:.2f}, HV={vol['volatility']:.2%}, synthetic ATM=${cost:.2f}/contract, "
              f"5m flat={flat['net_return_percent']:.2f}%, 5m +0.1%={up['net_return_percent']:.2f}%",flush=True)
    result=dict(created=store.now(),status='offline_hypothetical_scenarios_not_backtest',asof=str(asof),
                assumptions=['Synthetic ATM strike equals entry spot; not verified listed contracts or expiries',
                             'Prior 20-session HV is a proxy, NOT observed option IV; frozen within each scenario',
                             'Rate and continuous dividend yield assumed zero, NOT fetched actual market inputs',
                             'No dividend/early-exercise premium in these zero-yield examples; American path uses equivalent BSM',
                             '100 multiplier assumed for standard contracts; actual contract must be verified',
                             '$2 roundtrip fee only; no bid/ask spread or slippage; hypothetical spot changes',
                             'No account/ranking changes, no broker connection, no orders'],rows=rows)
    path=store.HOME/'pricing-comparison.json'
    path.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(path)


if __name__=='__main__':main()
