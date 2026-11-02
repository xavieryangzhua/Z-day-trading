"""Paper execution profile sharing local-script settings, with a funded strategy budget."""
import copy
import json
import math
from decimal import Decimal
from datetime import datetime

import replay_parameters as parameters
import replay_preferences
import store
from replay_data import NY, SYMBOLS
from replay_engine import stop_loss_exempt, window_allows

PROFILE = 'local_script_v1'


def code_snapshot():
    names=('paper_profile.py','paper_profile_worker.py','paper_worker.py','paper_store.py','paper_control.py',
           'replay_parameters.py','paper_logic.py','engine.py')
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
    if settings:settings['option_price_caps']=price_caps(settings)
    return settings


def price_caps(settings):
    caps=settings.get('option_price_caps',{})
    if not isinstance(caps,dict) or not set(caps)<=set(SYMBOLS):raise ValueError('期权价格上限标的无效。')
    if any(not parameters.positive(v) for v in caps.values()):raise ValueError('期权价格上限须为正数；不限请移除该标的设置。')
    result={'SPX':400.,**caps}
    if result['SPX']>400:raise ValueError('SPX每张权利金必须严格小于400美元，上限不可超过400。')
    return result


def premium_allowed(config,symbol,unit_price):
    if not parameters.positive(unit_price):return False
    cap=price_caps(config.get('execution_settings',{})).get(symbol)
    return cap is None or Decimal(str(unit_price))*100<Decimal(str(cap))


def check_premium(config,symbol,unit_price):
    if not parameters.positive(unit_price):raise ValueError(f'{symbol} 期权买入报价无效。')
    if not premium_allowed(config,symbol,unit_price):
        cap=price_caps(config.get('execution_settings',{})).get(symbol)
        raise ValueError(f'{symbol} 买入权利金${unit_price*100:.2f}/张未满足严格小于${cap:g}/张（不含手续费）。')


def save_defaults(settings):
    parameters.validate(settings)
    payload = {key:copy.deepcopy(settings[key]) for key in replay_preferences.FIELDS
               if key in settings and key not in ('date_mode','allow_download')}
    if settings.get('funding_mode') not in (None,'usd_cash','account_funds'):raise ValueError('资金口径无效。')
    payload['funding_mode']=settings.get('funding_mode','usd_cash')
    payload['option_price_caps']=price_caps(settings)
    store.HOME.mkdir(parents=True,exist_ok=True)
    path=store.HOME/'paper-defaults.json';tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(payload,ensure_ascii=False,indent=2)+'\n');tmp.replace(path)


def build(settings, combos, auto_trade=True, funding_mode=None):
    settings=copy.deepcopy(settings)
    settings['option_price_caps']=price_caps(settings)
    selected_funding=settings.pop('funding_mode','usd_cash')
    funding_mode=funding_mode or selected_funding
    for key in ('dates','date_mode','label','allow_download'):settings.pop(key,None)
    return dict(execution_profile=PROFILE,execution_settings=settings,funding_mode=funding_mode,
        trade_date=datetime.now(NY).date().isoformat(),initial_cash=3000.,equity_floor=2000.,
        fee_estimate_per_side=1.,quantity=1,port=4002,expiry='0DTE',strike='ATM',
        symbols=list(settings['symbols']),auto_trade=auto_trade,entry_type='LMT',exit_type='MKT',
        entry_offset=0.,exit_offset=0.,tif='DAY',
        take_profit=settings.get('take_profit')/100 if settings.get('take_profit') is not None and settings['threshold_mode']=='percent' else None,
        stop_loss=settings.get('stop_loss')/100 if settings.get('stop_loss') is not None and settings['threshold_mode']=='percent' else None,
        stop_loss_mode='fixed',combos=copy.deepcopy(combos))


def validate(config):
    settings=config.get('execution_settings',{})
    parameters.validate(settings)
    price_caps(settings)
    if config.get('funding_mode','usd_cash') not in ('usd_cash','account_funds'):raise ValueError('资金口径无效。')
    if config.get('trade_date')!=datetime.now(NY).date().isoformat():raise ValueError('Paper配置仅限当前纽约交易日，请重新启动新会话。')
    if config.get('initial_cash')!=3000. or config.get('equity_floor')!=2000.:raise ValueError('策略额度须为3000美元，禁开仓权益线2000美元。')
    if config.get('fee_estimate_per_side')!=1.:raise ValueError('Paper资金预留每边每张1美元估算费；结算使用实际佣金。')
    if config.get('strike')!='ATM' or config.get('entry_type')!='LMT':raise ValueError('同步方案仅支持当日平值优先、SPX超预算转价外Call及限价买入。')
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
