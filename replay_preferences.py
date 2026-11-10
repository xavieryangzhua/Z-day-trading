"""Explicitly saved local UI defaults; browsing never creates a preferences file."""
import copy
import json
from datetime import datetime, timezone

import store
import shared_parameters

FIELDS = ('date_mode', 'symbols', 'threshold_mode', 'take_profit', 'stop_loss', 'strategy_exit',
          'allow_download', 'stop_loss_exempt_fixed_minutes', 'symbol_quantity_caps',
          'quantity_policy', 'use_specific_exits', 'execution_overrides', 'option_expiry', 'budget_otm_all_symbols', 'allow_spx_multiple_entries', 'option_price_caps')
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
