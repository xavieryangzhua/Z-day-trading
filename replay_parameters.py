"""Pure, per-entry execution settings shared by local replay and synced Paper."""
import math
from decimal import Decimal

DEFAULT_QUANTITY = dict(mode='tiered', all_in_return=80., all_in_win=80., all_in_operator='any',
    tier_return=50., tier_win=60., tier_operator='any', tier_quantity=3, base_quantity=1,
    base_filter=False, base_return=40., base_win=None, base_operator='any')
MODES = ('tiered', 'fixed', 'all_in', 'cash_percent')
SCOPES = ('symbols', 'buys', 'combinations')


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def option_price_caps(settings):
    from replay_data import SYMBOLS
    caps=settings.get('option_price_caps',{})
    if not isinstance(caps,dict) or not set(caps)<=set(SYMBOLS):raise ValueError('期权价格上限标的无效。')
    if any(not positive(v) for v in caps.values()):raise ValueError('期权价格上限须为正数；不限请移除该标的设置。')
    result={'SPX':400.,**caps}
    if result['SPX']>400:raise ValueError('SPX每张权利金必须严格小于400美元，上限不可超过400。')
    return result


def premium_allowed(settings,symbol,unit_price):
    if not positive(unit_price):return False
    cap=option_price_caps(settings).get(symbol)
    return cap is None or Decimal(str(unit_price))*100<Decimal(str(cap))


def validate_quantity(policy):
    if not isinstance(policy, dict) or policy.get('mode') not in MODES:
        raise ValueError('买入数量模式无效。')
    mode = policy['mode']
    allowed = {'mode'}
    if mode == 'tiered':
        allowed |= set(DEFAULT_QUANTITY)
        for key in ('all_in_return', 'all_in_win', 'tier_return', 'tier_win'):
            value = policy.get(key)
            if type(value) not in (int,float) or not math.isfinite(value) or value < 0 or ('win' in key and value > 100):
                raise ValueError('分档收益率须为非负数，胜率须在0至100之间。')
        if any(policy.get(k) not in ('any', 'all') for k in ('all_in_operator', 'tier_operator')):
            raise ValueError('分档条件须选择任一满足或同时满足。')
        if any(type(policy.get(k)) is not int or policy[k] < 1 for k in ('tier_quantity', 'base_quantity')):
            raise ValueError('分档买入张数须为正整数。')
        if type(policy.get('base_filter', False)) is not bool:
            raise ValueError('其余档门槛开关无效。')
        if policy.get('base_operator', 'any') not in ('any','all'):
            raise ValueError('其余档条件须选择任一满足或同时满足。')
        for key in ('base_return','base_win'):
            value = policy.get(key)
            if value is not None and (type(value) not in (int,float) or not math.isfinite(value)
                                      or value < 0 or (key == 'base_win' and value > 100)):
                raise ValueError('其余档收益率须为非负数，胜率须在0至100之间。')
        if policy.get('base_filter', False) and all(policy.get(k) is None for k in ('base_return','base_win')):
            raise ValueError('启用其余档门槛时，至少选择收益率或胜率条件。')
    if mode == 'fixed':
        allowed.add('quantity')
        if type(policy.get('quantity')) is not int or policy['quantity'] < 1:
            raise ValueError('固定买入张数须为正整数。')
    if mode == 'cash_percent':
        allowed.add('cash_percent')
        if not positive(policy.get('cash_percent')) or policy['cash_percent'] > 100:
            raise ValueError('现金使用比例须大于0且不超过100%。')
    if not set(policy) <= allowed:
        raise ValueError('买入数量包含未知参数。')


def validate(config):
    import daily_limits
    daily_limits.validate(config.get('daily_limits'))
    import option_expiry
    option_expiry.policy(config)
    if type(config.get('budget_otm_all_symbols',False)) is not bool:raise ValueError('预算内价外选约开关无效。')
    import return_risk
    return_risk.validate(config.get('return_risk'))
    if 'quantity_policy' in config:
        validate_quantity(config['quantity_policy'])
    if type(config.get('use_specific_exits', True)) is not bool:
        raise ValueError('专属止盈止损开关无效。')
    overrides = config.get('execution_overrides', {})
    if not isinstance(overrides, dict) or not set(overrides) <= set(SCOPES):
        raise ValueError('专属参数范围无效。')
    from replay_data import SYMBOLS
    for scope, entries in overrides.items():
        if not isinstance(entries, dict) or len(entries) > 1000:
            raise ValueError('每层专属参数最多1000项。')
        for target, values in entries.items():
            if not isinstance(target, str) or not target or (scope == 'symbols' and target not in SYMBOLS):
                raise ValueError('专属参数目标无效。')
            if not isinstance(values, dict) or not set(values) <= {'quantity_policy', 'take_profit', 'stop_loss'}:
                raise ValueError('专属参数字段无效。')
            if 'quantity_policy' in values:
                validate_quantity(values['quantity_policy'])
            for key in ('take_profit', 'stop_loss'):
                if key not in values or values[key] is None:
                    continue
                risk = values[key]
                if (not isinstance(risk, dict) or set(risk) != {'mode','value'} or
                        risk['mode'] not in ('percent','dollars') or not positive(risk['value'])):
                    raise ValueError('专属止盈止损须填写正数及百分比／美元单位，或明确关闭。')


def resolve(config, combo):
    """Missing fields inherit; explicit None disables an exit. Freeze at entry."""
    result = dict(quantity_policy=dict(config.get('quantity_policy', DEFAULT_QUANTITY)),
        take_profit=config.get('take_profit'), stop_loss=config.get('stop_loss'),
        threshold_mode=config['threshold_mode'], take_profit_mode=config['threshold_mode'],
        stop_loss_mode=config['threshold_mode'], strategy_exit=config.get('strategy_exit', True),
        stop_loss_exempt_fixed_minutes=list(config.get('stop_loss_exempt_fixed_minutes', [])),
        sources={key:'global' for key in ('quantity_policy','take_profit','stop_loss')})
    overrides = config.get('execution_overrides', {})
    import return_risk
    band=return_risk.resolve(config.get('return_risk'),combo.get('mean_return'))
    if band:
        for key in ('take_profit','stop_loss'):
            if band[key] is not None:
                result[key]=band[key];result[key+'_mode']='percent'
                result['sources'][key]=f"return_band:({band['lower']:g},{band['upper']:g}]"
    for scope, target in (('symbols',combo['symbol']), ('buys',combo['buy']['id']), ('combinations',combo['id'])):
        values = overrides.get(scope, {}).get(target, {})
        if 'quantity_policy' in values:
            result['quantity_policy'] = dict(values['quantity_policy'])
            result['sources']['quantity_policy'] = f'{scope}:{target}'
        if config.get('use_specific_exits', True):
            for key in ('take_profit','stop_loss'):
                if key in values:
                    risk = values[key]
                    result[key] = risk['value'] if risk is not None else None
                    result[key+'_mode'] = risk['mode'] if risk is not None else config['threshold_mode']
                    result['sources'][key] = f'{scope}:{target}'
    # An explicit per-target stop decision wins over the legacy global fixed-time exemption.
    if result['sources']['stop_loss'] != 'global':
        result['stop_loss_exempt_fixed_minutes'] = []
    return result


def quantity(cash, cost, mean_return, win_rate, policy, fee=2.):
    affordable = max(0, math.floor((cash+1e-8)/(cost+fee)))
    mode = policy['mode']
    if mode == 'all_in':
        return affordable
    if mode == 'cash_percent':
        return min(affordable, max(0, math.floor((cash*policy['cash_percent']/100+1e-8)/(cost+fee))))
    if mode == 'fixed':
        return min(affordable, policy['quantity'])
    def matches(prefix):
        conditions = (mean_return > policy[prefix+'_return']/100, win_rate > policy[prefix+'_win']/100)
        return all(conditions) if policy[prefix+'_operator'] == 'all' else any(conditions)
    if matches('all_in'):
        return affordable
    if matches('tier'):
        return min(affordable, policy['tier_quantity'])
    if policy.get('base_filter', False):
        conditions = [actual > policy[key]/100 for key,actual in
                      (('base_return',mean_return),('base_win',win_rate)) if policy.get(key) is not None]
        passed = all(conditions) if policy.get('base_operator','any') == 'all' else any(conditions)
        if not passed:
            return 0
    return min(affordable, policy['base_quantity'])
