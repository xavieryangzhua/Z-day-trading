"""Paper execution profile sharing local-script settings, with a funded strategy budget."""
import copy
import json
import math
from datetime import datetime

import replay_parameters as parameters
import replay_preferences
import store
import shared_parameters
from paper_capital import principal
from replay_data import NY, SYMBOLS
from replay_engine import stop_loss_exempt, window_allows

PROFILE = 'local_script_v1'


def code_snapshot():
    names=('paper_profile.py','paper_profile_worker.py','paper_worker.py','paper_store.py','paper_control.py',
           'daily_limits.py','replay_parameters.py','return_risk.py','paper_logic.py','engine.py','paper_capital.py','paper_calendar.py','option_expiry.py','paper_paths.py','shared_parameters.py','replay_engine.py','replay_data.py')
    return {name:(store.ROOT/name).read_text() for name in names}


def is_profile(config):
    return config.get('execution_profile') == PROFILE


def pack(config):
    """Store shared idea documents once, rather than once per combination."""
    if not is_profile(config):return config
    result={**config,'buy_catalog':{},'sell_catalog':{},'combos':[]}
    for c in config['combos']:
        result['buy_catalog'][c['buy']['id']]=c['buy']
        result['sell_catalog'][c['sell']['id']]=c['sell']
        result['combos'].append({**{k:v for k,v in c.items() if k not in ('buy','sell')},'buy_id':c['buy']['id'],'sell_id':c['sell']['id']})
    return result


def unpack(config):
    if not is_profile(config) or 'buy_catalog' not in config:return config
    buys=config['buy_catalog'];sells=config['sell_catalog']
    result={k:v for k,v in config.items() if k not in ('buy_catalog','sell_catalog')}
    result['combos']=[{**{k:v for k,v in c.items() if k not in ('buy_id','sell_id')},'buy':buys[c['buy_id']],'sell':sells[c['sell_id']]} for c in config['combos']]
    return result


def defaults():
    path = store.HOME/'paper-defaults.json'
    settings=json.loads(path.read_text()) if path.exists() else replay_preferences.load()
    settings=shared_parameters.overlay(settings)
    if settings:settings['option_price_caps']=price_caps(settings)
    return settings


def sync_local_defaults():
    """Explicit sync of shared settings; retain Paper-only capital/funding."""
    local=replay_preferences.load()
    if not local:raise ValueError('尚未保存本地script默认参数。')
    existing=defaults()
    local['initial_cash']=existing.get('initial_cash',3000.)
    local['funding_mode']=existing.get('funding_mode','usd_cash')
    save_defaults(local)
    return defaults()


def price_caps(settings):
    return parameters.option_price_caps(settings)


def premium_allowed(config,symbol,unit_price):
    return parameters.premium_allowed(config.get('execution_settings',{}),symbol,unit_price)


def check_premium(config,symbol,unit_price):
    if not parameters.positive(unit_price):raise ValueError(f'{symbol} 期权买入报价无效。')
    if not premium_allowed(config,symbol,unit_price):
        cap=price_caps(config.get('execution_settings',{})).get(symbol)
        raise ValueError(f'{symbol} 买入权利金${unit_price*100:.2f}/张未满足严格小于${cap:g}/张（不含手续费）。')


def save_defaults(settings, expected_revision=None):
    parameters.validate(settings)
    initial=principal(settings.get('initial_cash',3000.))
    payload = {key:copy.deepcopy(settings[key]) for key in replay_preferences.FIELDS
               if key in settings and key not in ('date_mode','allow_download')}
    if settings.get('funding_mode') not in (None,'usd_cash','account_funds'):raise ValueError('资金口径无效。')
    payload['funding_mode']=settings.get('funding_mode','usd_cash')
    payload['initial_cash']=initial
    payload['option_price_caps']=price_caps(settings)
    if shared_parameters.read() is not None:
        shared_parameters.save(payload,'Paper',expected_revision)
    store.HOME.mkdir(parents=True,exist_ok=True)
    path=store.HOME/'paper-defaults.json';tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(payload,ensure_ascii=False,indent=2)+'\n');tmp.replace(path)


def build(settings, combos, auto_trade=True, funding_mode=None):
    settings=copy.deepcopy(settings)
    initial=principal(settings.get('initial_cash',3000.))
    settings['initial_cash']=initial
    settings['option_price_caps']=price_caps(settings)
    selected_funding=settings.pop('funding_mode','usd_cash')
    funding_mode=funding_mode or selected_funding
    for key in ('dates','date_mode','label','allow_download'):settings.pop(key,None)
    return dict(execution_profile=PROFILE,execution_settings=settings,funding_mode=funding_mode,
        allow_spx_multiple_entries=settings.get('allow_spx_multiple_entries',True),
        spx_prequote=True,
        trade_date=datetime.now(NY).date().isoformat(),initial_cash=initial,equity_floor=2000.,
        fee_estimate_per_side=1.,quantity=1,port=4002,expiry='RANGE' if 'option_expiry' in settings else '0DTE',strike='ATM',
        symbols=list(settings['symbols']),auto_trade=auto_trade,entry_type='LMT',exit_type='MKT',
        entry_offset=0.,exit_offset=0.,tif='DAY',
        take_profit=settings.get('take_profit')/100 if settings.get('take_profit') is not None and settings['threshold_mode']=='percent' else None,
        stop_loss=settings.get('stop_loss')/100 if settings.get('stop_loss') is not None and settings['threshold_mode']=='percent' else None,
        stop_loss_mode='fixed',combos=copy.deepcopy(combos))


def validate(config):
    settings=config.get('execution_settings',{})
    parameters.validate(settings)
    if type(config.get('allow_spx_multiple_entries',False)) is not bool:
        raise ValueError('SPX多笔持仓开关无效。')
    if type(config.get('spx_prequote',False)) is not bool:
        raise ValueError('SPX选约预热开关无效。')
    price_caps(settings)
    import option_expiry
    option_expiry.policy(settings)
    if config.get('expiry')!=('RANGE' if 'option_expiry' in settings else '0DTE'):raise ValueError('到期模式与执行参数不一致。')
    if config.get('funding_mode','usd_cash') not in ('usd_cash','account_funds'):raise ValueError('资金口径无效。')
    if config.get('trade_date')!=datetime.now(NY).date().isoformat():raise ValueError('Paper配置仅限当前纽约交易日，请重新启动新会话。')
    if config.get('capital_series'):
        if config.get('capital_seed',3000.)!=principal(settings.get('initial_cash',3000.)):
            raise ValueError('连续账户首次本金与保存的执行参数不一致。')
        from paper_capital import validate as validate_capital
        validate_capital(config)
        from paper_calendar import session
        from datetime import date
        span=session(date.fromisoformat(config['trade_date']))
        if not span or config.get('scheduled_close')!=span[1].isoformat():raise ValueError('自动会话收盘时间与交易日历不符。')
    elif config.get('initial_cash')!=principal(settings.get('initial_cash',3000.)):
        raise ValueError('独立会话本金与保存的执行参数不一致。')
    if config.get('equity_floor')!=2000.:raise ValueError('禁开仓权益线须为2000美元。')
    if config.get('fee_estimate_per_side')!=1.:raise ValueError('Paper资金预留每边每张1美元估算费；结算使用实际佣金。')
    if config.get('strike')!='ATM' or config.get('entry_type')!='LMT':raise ValueError('同步方案仅支持指定到期范围平值优先、各标的超预算转价外Call及限价买入。')
    if not config.get('symbols') or not set(config['symbols'])<=set(SYMBOLS) or config['symbols']!=settings.get('symbols'):raise ValueError('Paper标的与同步配置不一致。')
    if settings.get('threshold_mode') not in ('percent','dollars'):raise ValueError('风控单位无效。')
    for key in ('take_profit','stop_loss'):
        if settings.get(key) is not None and not parameters.positive(settings[key]):raise ValueError('总体止盈止损须为正数或关闭。')
    if type(settings.get('strategy_exit',True)) is not bool:raise ValueError('原卖出规则开关无效。')
    exempt=settings.get('stop_loss_exempt_fixed_minutes',[])
    if not isinstance(exempt,list) or any(type(v) is not int or v not in (3,5,10,15,30) for v in exempt):raise ValueError('固定持有豁免无效。')
    caps=settings.get('symbol_quantity_caps',{})
    if not isinstance(caps,dict) or not set(caps)<=set(SYMBOLS) or any(type(v) is not int or v<1 for v in caps.values()):raise ValueError('张数上限须为正整数。')
    if any(c['symbol'] not in config['symbols'] or c['buy']['implementation']['type']=='rsi11_ladder' for c in config.get('combos',[])):raise ValueError('同步方案不包含RSI分批加仓。')


def risk_reason(settings, entry_value, bid_value, quantity, fees, rule, realized_net=0.):
    net=(bid_value-entry_value)*quantity-fees+realized_net
    percent=(bid_value/entry_value-1)*100
    sl=net if settings.get('stop_loss_mode',settings['threshold_mode'])=='dollars' else percent
    tp=net if settings.get('take_profit_mode',settings['threshold_mode'])=='dollars' else percent
    if not stop_loss_exempt(settings,rule) and settings.get('stop_loss') is not None and sl<=-settings['stop_loss']+1e-10:return '软件止损'
    if settings.get('take_profit') is not None and tp>=settings['take_profit']-1e-10:return '止盈'
    return None


def fill_summary(trade, fee_per_side=1.):
    if trade is None:return dict(quantity=0,cash=0.,fees=0.,fees_confirmed=True)
    quantity=0;cash=0.;fees=0.;confirmed=True
    for fill in trade.fills:
        e=fill.execution;r=fill.commissionReport
        quantity+=e.shares;cash+=e.price*e.shares*100
        known=bool(r.execId) and math.isfinite(r.commission) and abs(r.commission)<1e10
        fees+=r.commission if known else e.shares*fee_per_side
        confirmed &= known
    if quantity!=int(quantity):raise RuntimeError('非整数张期权成交，需人工核对。')
    return dict(quantity=int(quantity),cash=cash,fees=fees,fees_confirmed=confirmed)
