"""Deterministic funded-account replay. No IBKR imports, orders, or network."""
from datetime import date, datetime
import math

import pandas as pd

import engine
import daily_limits
import replay_parameters as parameters
from option_pricing import european_call, YEAR_SECONDS
from paper_logic import exit_reason
from replay_data import NY, SYMBOLS, session_dates, completed_session

INITIAL_CASH = 3000.0
FLOOR = 2000.0
FEE = 2.0  # round trip per contract, reserved/debited at entry exactly once


class Cancelled(Exception):
    pass


def validate(config):
    dates = config.get('dates', [])
    if not dates or len(dates) > 260 or dates != sorted(set(dates)):
        raise ValueError('请选择1至260个不重复、按时间排序的历史交易日。')
    for d in dates:
        parsed = date.fromisoformat(d)
        if not completed_session(parsed):
            raise ValueError('仅支持已经结束的交易日。')
        if parsed < date(2025, 10, 23):
            raise ValueError('回放起点暂为2025-10-23；更早日期尚未核验完整数据与指标预热。')
    symbols = config.get('symbols', [])
    if not symbols or len(symbols) != len(set(symbols)) or not set(symbols) <= set(SYMBOLS):
        raise ValueError('请选择支持的标的。')
    if config.get('threshold_mode') not in ('percent', 'dollars'):
        raise ValueError('止盈止损单位无效。')
    for key in ('take_profit', 'stop_loss'):
        value = config.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value <= 0):
            raise ValueError('止盈止损须为正数，或关闭。')
    if not isinstance(config.get('strategy_exit', True), bool) or not isinstance(config.get('allow_download', False), bool):
        raise ValueError('Invalid replay flags')
    exempt = config.get('stop_loss_exempt_fixed_minutes', [])
    if (not isinstance(exempt, list) or any(type(n) is not int or n not in (3, 5, 10, 15, 30) for n in exempt)
            or len(exempt) != len(set(exempt))):
        raise ValueError('止损豁免须选择固定持有3、5、10、15或30分钟，不可重复。')
    caps = config.get('symbol_quantity_caps', {})
    if (not isinstance(caps, dict) or not set(caps) <= set(SYMBOLS)
            or any(type(n) is not int or n < 1 for n in caps.values())):
        raise ValueError('标的张数上限须为正整数；不限制的标的不填入上限配置。')
    parameters.validate(config)
    if config.get('paper_rules_version') is not None and (type(config['paper_rules_version']) is not int or config['paper_rules_version']!=1):
        raise ValueError('Paper同步回放版本无效。')
    if type(config.get('allow_spx_multiple_entries',False)) is not bool:
        raise ValueError('SPX多笔持仓开关无效。')
    if config.get('paper_rules_version') or 'option_price_caps' in config:
        parameters.option_price_caps(config)
    if 'spx_strike_step' in config and (not parameters.positive(config['spx_strike_step']) or config['spx_strike_step']>100):
        raise ValueError('SPX模型行权价间隔须大于0且不超过100点。')
    return config


def rank(combo):
    return -combo['mean_return'], -combo['win_rate'], combo['id']


def window_allows(symbol, stamp, close):
    if stamp >= close-pd.Timedelta(minutes=1):
        return False
    return stamp.hour >= 14 if symbol == 'SPX' else (stamp.hour, stamp.minute) < (14, 0)


def stop_loss_exempt(config, rule):
    return bool(config.get('strategy_exit', True) and rule and rule.get('type') == 'fixed'
                and rule.get('minutes') in config.get('stop_loss_exempt_fixed_minutes', []))


def protection(config, entry, value, count, rule=None):
    def metric(mode):
        return (value-entry)/entry*100 if mode == 'percent' else (value-entry-FEE)*count
    sl_metric = metric(config.get('stop_loss_mode', config['threshold_mode']))
    tp_metric = metric(config.get('take_profit_mode', config['threshold_mode']))
    if not stop_loss_exempt(config, rule) and config.get('stop_loss') is not None and sl_metric <= -config['stop_loss'] + 1e-10:
        return 'stop_loss', sl_metric
    if config.get('take_profit') is not None and tp_metric >= config['take_profit'] - 1e-10:
        return 'take_profit', tp_metric
    return None, metric(config['threshold_mode'])


class Replay:
    def __init__(self, config, combos, emit=lambda event: None, save_trade=lambda trade: None,
                 save_day=lambda day: None, cancelled=lambda: False):
        self.config = validate(config)
        self.combos = sorted(combos, key=rank)
        self.emit = emit; self.save_trade = save_trade; self.save_day = save_day
        self.cancelled = cancelled
        self.cash = INITIAL_CASH; self.positions = {}; self.marks = {}
        self.peak = INITIAL_CASH; self.drawdown = 0.; self.drawdown_pct = 0.
        self.trade_number = 0; self.completed = []; self.daily = []
        self.day_trades = []; self.day_fees = 0.; self.day_entries = 0; self.day_skips = 0

    def log(self, stamp, kind, **fields):
        self.emit(dict(time=pd.Timestamp(stamp).isoformat(), kind=kind, **fields))

    def equity(self):
        return self.cash + sum(self.marks[s]*p['quantity'] for s, p in self.positions.items())

    def multiple_entries(self,symbol):
        return symbol=='SPX' and self.config.get('allow_spx_multiple_entries',False)

    def entry_contract(self,symbol,spot,years,volatility):
        """Model prices only; the grid is an explicit assumption, not listed contracts."""
        strike=spot
        if symbol=='SPX' and self.config.get('paper_rules_version'):
            step=self.config.get('spx_strike_step',5.)
            low=math.floor(spot/step)*step
            strike=min((k for k in (low,low+step) if k>0),key=lambda k:(abs(k-spot),k))
        unit=european_call(spot,strike,years,volatility)
        capped=self.config.get('paper_rules_version') or 'option_price_caps' in self.config
        if not capped or parameters.premium_allowed(self.config,symbol,unit):
            return strike,unit*100,'model_atm'
        if symbol=='SPX' or self.config.get('budget_otm_all_symbols',False):
            step=self.config.get('spx_strike_step',5.) if symbol=='SPX' else 1.
            first=math.floor(spot/step)+1
            for n in range(first,first+24):
                strike=n*step;unit=european_call(spot,strike,years,volatility)
                if parameters.premium_allowed(self.config,symbol,unit):
                    return strike,unit*100,'model_budget_otm'
        return None

    def observe(self):
        value = self.equity()
        self.peak = max(self.peak, value)
        self.drawdown = max(self.drawdown, self.peak-value)
        self.drawdown_pct = max(self.drawdown_pct, (self.peak-value)/self.peak)
        self.day_peak = max(self.day_peak, value)
        self.day_drawdown = max(self.day_drawdown, self.day_peak-value)
        self.day_drawdown_pct = max(self.day_drawdown_pct, (self.day_peak-value)/self.day_peak)
        return value

    def value(self, position, spot, stamp):
        years = max(0., (position['expiry']-stamp).total_seconds()/YEAR_SECONDS)
        return european_call(spot, position['strike'], years, position['volatility'])*100

    def close(self, key, stamp, spot, reason, observed_metric=None):
        p = self.positions.pop(key); value = self.marks.pop(key);symbol=p['symbol']
        profit = (value-p['entry_value']-FEE)*p['quantity']
        self.cash += value*p['quantity']
        combo = p['combo']
        trade = dict(trade_id=p['trade_id'], day=str(stamp.date()), symbol=symbol,
            combo_id=combo['id'], buy_name=combo['buy']['name'], sell_name=combo['sell']['name'],
            entry_time=p['entry_time'].isoformat(), exit_time=stamp.isoformat(), quantity=p['quantity'],
            entry_underlying=p['entry_underlying'], exit_underlying=spot, strike=p['strike'], expiry=p['expiry'].isoformat(),
            volatility=p['volatility'], volatility_source=p['volatility_source'],
            entry_value=p['entry_value'], exit_value=value, fee=FEE*p['quantity'],
            net_profit=profit, net_return=profit/(p['entry_value']*p['quantity']), exit_reason=reason,
            observed_threshold_metric=observed_metric, cash_after=self.cash,
            stop_loss_exempt=p['stop_loss_exempt'], effective_stop_loss=p['effective_stop_loss'],
            quantity_cap=p['quantity_cap'], uncapped_quantity=p['uncapped_quantity'])
        trade['execution_settings'] = p['execution_settings']
        trade.update(selection=p['selection'],option_price_cap=p['option_price_cap'],
                     pricing='HV20 synthetic model',spx_strike_step=p.get('spx_strike_step'))
        self.completed.append(trade); self.day_trades.append(trade); self.save_trade(trade)
        self.update_daily_limit(stamp)
        self.observe()
        self.log(stamp, 'exit', **trade)

    def update_daily_limit(self, stamp):
        previous=self.daily_reason
        realized=sum(t['net_profit'] for t in self.day_trades)
        self.daily_reason=daily_limits.trigger(daily_limits.policy(self.config),realized,previous)
        if self.daily_reason and not previous:
            self.log(stamp,'daily_limit',reason=self.daily_reason,realized=realized)

    def mark_all(self, day_frames, index, stamp, price_field, phase):
        for key, p in self.positions.items():
            self.marks[key] = self.value(p, float(day_frames[p['symbol']].iloc[index][price_field]), stamp)
        equity = self.observe()
        self.log(stamp, 'valuation', phase=phase, cash=self.cash, equity=equity,
            below_equity_floor=equity < FLOOR, positions=[dict(symbol=p['symbol'], trade_id=p['trade_id'], quantity=p['quantity'],
                strike=p['strike'],underlying=float(day_frames[p['symbol']].iloc[index][price_field]), value_per_contract=self.marks[key]) for key,p in self.positions.items()])

    def run(self, data, volatility):
        by_symbol = {s: [c for c in self.combos if c['symbol'] == s] for s in self.config['symbols']}
        for d in self.config['dates']:
            if self.cancelled():
                raise Cancelled('用户取消了历史回放，未提交任何券商订单。')
            frames = {s: data[s][d] for s in self.config['symbols']}
            timeline = next(iter(frames.values())).index
            if any(not f.index.equals(timeline) for f in frames.values()):
                raise ValueError(f'{d}: 标的交易分钟不同，不能同步资金回放。')
            close = timeline[-1]+pd.Timedelta(minutes=1)
            signals = {}
            for symbol, frame in frames.items():
                rules = {c['buy']['id']: c['buy']['implementation'] for c in by_symbol[symbol]}
                signals[symbol] = {key: engine.entry_signals(frame, rule) for key, rule in rules.items()}
                if pd.Timestamp(volatility[symbol][d]['through_date']).date() >= date.fromisoformat(d):
                    raise ValueError('HV只能使用回放日之前的完整日线。')
            opening = self.cash
            self.day_peak = opening; self.day_drawdown = 0.; self.day_drawdown_pct = 0.
            self.daily_reason=None
            self.day_trades = []; self.day_fees = 0.; self.day_entries = 0; self.day_skips = 0
            self.log(timeline[0], 'day_start', cash=opening, close=close.isoformat(),
                evaluated_buy_rules={s: len(v) for s,v in signals.items()},
                no_combinations=[s for s, c in by_symbol.items() if not c])
            for i, stamp in enumerate(timeline):
                if self.cancelled():
                    self.log(stamp, 'cancelled', cash=self.cash, equity=self.equity(),
                             open_trade_ids=[p['trade_id'] for p in self.positions.values()])
                    raise Cancelled('回放已取消；部分日志保留，未完成日期不当作完整结果。')
                self.mark_all(frames, i, stamp, 'open', 'open')
                just_closed = set()
                for key, p in list(self.positions.items()):
                    symbol=p['symbol']
                    reason, metric = protection(p['execution_settings'], p['entry_value'], self.marks[key], p['quantity'], p['combo']['sell']['implementation'])
                    if reason:
                        self.close(key, stamp, float(frames[symbol].open.iloc[i]), reason, metric)
                        just_closed.add(symbol)
                winners = []
                for symbol in frames:
                    matches = [c for c in by_symbol[symbol] if signals[symbol][c['buy']['id']][i]]
                    if not matches:
                        continue
                    rules=daily_limits.policy(self.config)
                    eligible=[c for c in matches if daily_limits.allowed(rules,self.daily_reason,c)]
                    if not eligible:
                        self.day_skips+=1
                        self.log(stamp,'skip',symbol=symbol,reason='daily_limit')
                        continue
                    chosen = min(eligible, key=rank)
                    self.log(stamp, 'signals', symbol=symbol, combo_id=chosen['id'],
                        matching_combo_ids=[c['id'] for c in matches],
                        lower_priority_combo_ids=[c['id'] for c in matches if c['id'] != chosen['id']],
                        signal_bar_close=stamp.isoformat())
                    winners.append(chosen)
                for combo in sorted(winners, key=rank):
                    symbol = combo['symbol']; why = None
                    if not self.multiple_entries(symbol) and any(p['symbol']==symbol for p in self.positions.values()):
                        why = 'same_symbol_position'
                    elif symbol in just_closed and not self.multiple_entries(symbol):
                        why = 'no_same_minute_reentry'
                    elif not window_allows(symbol, stamp, close):
                        why = 'outside_entry_window'
                    elif self.equity() < FLOOR:
                        why = 'equity_below_2000'
                    if why:
                        self.day_skips += 1
                        self.log(stamp, 'skip', symbol=symbol, combo_id=combo['id'], reason=why, cash=self.cash, equity=self.equity())
                        continue
                    spot = float(frames[symbol].open.iloc[i]); hv = volatility[symbol][d]
                    from option_expiry import model_expiry
                    expiry=model_expiry(self.config,stamp.date()) if 'option_expiry' in self.config else close
                    if expiry is None:
                        self.day_skips+=1
                        self.log(stamp,'skip',symbol=symbol,combo_id=combo['id'],reason='no_model_expiry')
                        continue
                    selected=self.entry_contract(symbol,spot,(expiry-stamp).total_seconds()/YEAR_SECONDS,hv['volatility'])
                    if selected is None:
                        self.day_skips+=1
                        self.log(stamp,'skip',symbol=symbol,combo_id=combo['id'],reason='option_price_cap',
                                 underlying=spot,option_price_cap=parameters.option_price_caps(self.config).get(symbol),
                                 pricing='HV20 synthetic model',cash=self.cash,equity=self.equity())
                        continue
                    strike,cost,selection=selected
                    settings = parameters.resolve(self.config, combo)
                    uncapped = parameters.quantity(self.cash, cost, combo['mean_return'], combo['win_rate'], settings['quantity_policy'], FEE) if cost > 0 else 0
                    cap = self.config.get('symbol_quantity_caps', {}).get(symbol)
                    count = min(uncapped, cap) if cap is not None else uncapped
                    if count < 1 or self.equity()-FEE*count < FLOOR:
                        self.day_skips += 1
                        reason = ('quantity_rule_not_met' if count < 1 and cost > 0 and self.cash >= cost+FEE
                                  else 'insufficient_cash' if count < 1 else 'fees_cross_equity_floor')
                        self.log(stamp, 'skip', symbol=symbol, combo_id=combo['id'], reason=reason,
                                 entry_value=cost, proposed_quantity=count, cash=self.cash, equity=self.equity(), execution_settings=settings,
                                 history_mean=combo['mean_return'], history_win_rate=combo['win_rate'])
                        continue
                    self.trade_number += 1; self.day_entries += 1
                    self.cash -= (cost+FEE)*count; self.day_fees += FEE*count
                    p = dict(trade_id=self.trade_number, symbol=symbol,combo=combo, entry_time=stamp,
                        strike=strike,entry_underlying=spot,selection=selection,
                        option_price_cap=parameters.option_price_caps(self.config).get(symbol) if self.config.get('paper_rules_version') or 'option_price_caps' in self.config else None,
                        spx_strike_step=self.config.get('spx_strike_step',5.) if symbol=='SPX' and self.config.get('paper_rules_version') else None,
                        expiry=expiry, volatility=hv['volatility'], volatility_source=hv,
                        quantity=count, entry_value=cost, entry_index=i,
                        execution_settings=settings,
                        quantity_cap=cap, uncapped_quantity=uncapped,
                        stop_loss_exempt=stop_loss_exempt(settings, combo['sell']['implementation']))
                    p['effective_stop_loss'] = None if p['stop_loss_exempt'] else settings.get('stop_loss')
                    key=self.trade_number if self.multiple_entries(symbol) else symbol
                    self.positions[key] = p; self.marks[key] = cost; self.observe()
                    self.log(stamp, 'entry', trade_id=self.trade_number, symbol=symbol, combo_id=combo['id'],
                        buy_name=combo['buy']['name'], sell_name=combo['sell']['name'], quantity=count, underlying=spot,
                        strike=strike,selection=selection,option_price_cap=p['option_price_cap'],spx_strike_step=p['spx_strike_step'],
                        entry_value=cost, reserved_round_trip_fee=FEE*count, cash=self.cash, equity=self.equity(),
                        history_mean=combo['mean_return'], history_win_rate=combo['win_rate'],
                        quantity_cap=cap, uncapped_quantity=uncapped,
                        stop_loss_exempt=p['stop_loss_exempt'], effective_stop_loss=p['effective_stop_loss'], execution_settings=settings)
                end = stamp+pd.Timedelta(minutes=1)
                self.mark_all(frames, i, end, 'close', 'close')
                for key, p in list(self.positions.items()):
                    symbol=p['symbol']
                    reason, metric = protection(p['execution_settings'], p['entry_value'], self.marks[key], p['quantity'], p['combo']['sell']['implementation'])
                    if not reason and self.config.get('strategy_exit', True):
                        reason = exit_reason(frames[symbol].iloc[p['entry_index']:i+1], p['entry_time'],
                                             p['combo']['sell']['implementation'], self.marks[key]/p['entry_value']-1)
                    if not reason and end >= close-pd.Timedelta(minutes=1):
                        reason = 'session_end_before_close'
                    if reason:
                        self.close(key, end, float(frames[symbol].close.iloc[i]), reason, metric)
                if i % 30 == 0:
                    self.log(end, 'progress', day=d, minute=i+1, minutes=len(timeline))
            if self.positions:
                raise RuntimeError('日终仍有持仓，拒绝提交完整日结果。')
            profits = [t['net_profit'] for t in self.day_trades]
            daily = dict(day=d, opening_equity=opening, closing_equity=self.cash, net_profit=self.cash-opening,
                return_pct=(self.cash/opening-1)*100, wins=sum(p>0 for p in profits), losses=sum(p<0 for p in profits),
                flat=sum(p==0 for p in profits), profit_total=sum(p for p in profits if p>0),
                loss_total=sum(p for p in profits if p<0), trades=len(profits), contracts=sum(t['quantity'] for t in self.day_trades),
                fees=self.day_fees, skipped_signals=self.day_skips, max_drawdown=self.day_drawdown,
                max_drawdown_pct=self.day_drawdown_pct*100, used_combinations=sorted({t['combo_id'] for t in self.day_trades}))
            self.daily.append(daily); self.log(close, 'day_end', **daily); self.save_day(daily)
        result = dict(initial_cash=INITIAL_CASH, final_equity=self.cash, net_profit=self.cash-INITIAL_CASH,
            return_pct=(self.cash/INITIAL_CASH-1)*100, days=len(self.daily), trades=len(self.completed),
            wins=sum(t['net_profit']>0 for t in self.completed), fees=sum(t['fee'] for t in self.completed),
            max_drawdown=self.drawdown, max_drawdown_pct=self.drawdown_pct*100)
        return result
