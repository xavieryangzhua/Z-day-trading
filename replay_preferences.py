"""Explicitly saved local UI defaults; browsing never creates a preferences file."""
import copy
import json
from datetime import datetime, timezone

import store
import shared_parameters

FIELDS = ('date_mode', 'symbols', 'threshold_mode', 'take_profit', 'stop_loss', 'strategy_exit',
          'allow_download', 'stop_loss_exempt_fixed_minutes', 'symbol_quantity_caps',
          'quantity_policy', 'use_specific_exits', 'execution_overrides', 'daily_limits', 'return_risk', 'option_expiry',
          'budget_otm_all_symbols','paper_rules_version','allow_spx_multiple_entries','option_price_caps','spx_strike_step')
DATE_MODES = ('最近完整交易周','单日','选择某周','日期范围','选择多个交易日')


def path():
    return store.HOME / 'replay-defaults.json'


def load():
    if not path().exists():
        return shared_parameters.overlay({})
    record = json.loads(path().read_text())
    if record.get('version') != 1 or not isinstance(record.get('config'),dict):
        raise ValueError('历史回放默认参数文件格式无效。')
    return shared_parameters.overlay(record['config'])


def from_paper(existing):
    """Read saved Paper execution settings only; retain local historical dates."""
    if shared_parameters.read() is not None:
        return {**shared_parameters.overlay(existing),'paper_rules_version':1}
    source=store.HOME/'paper-defaults.json'
    if not source.exists():return copy.deepcopy(existing)
    import replay_parameters as parameters
    paper=json.loads(source.read_text())
    if not isinstance(paper,dict):raise ValueError('Paper默认参数须为对象。')
    parameters.validate(paper)
    result=copy.deepcopy(existing)
    local={'date_mode','allow_download','dates','paper_rules_version','spx_strike_step'}
    # Missing Paper fields mean legacy/default behavior, not retention of a
    # previous local override (especially return-risk bands or symbol caps).
    for key in FIELDS:
        if key not in local:result.pop(key,None)
    result.update({key:copy.deepcopy(paper[key]) for key in FIELDS if key not in local and key in paper})
    result.update(paper_rules_version=1,allow_spx_multiple_entries=paper.get('allow_spx_multiple_entries',True),
                  option_price_caps=parameters.option_price_caps(paper))
    return result


def save(config, date_mode='最近完整交易周', expected_revision=None):
    from replay_engine import validate
    validate(config)
    if date_mode not in DATE_MODES:
        raise ValueError('默认日期模式无效。')
    values = {key:copy.deepcopy(config[key]) for key in FIELDS if key in config}
    values['date_mode'] = date_mode
    # Retain explicit date selections for non-relative modes; labels are never reused.
    if date_mode != '最近完整交易周':
        values['dates'] = list(config['dates'])
    if shared_parameters.read() is not None:
        shared_parameters.save(values,'本地script',expected_revision)
    record = dict(version=1, saved_at=datetime.now(timezone.utc).isoformat(), config=values)
    store.HOME.mkdir(parents=True, exist_ok=True)
    temporary = path().with_suffix('.tmp')
    temporary.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
    temporary.replace(path())
    return path()
