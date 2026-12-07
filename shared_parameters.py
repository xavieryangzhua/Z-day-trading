"""One explicit defaults document for Paper, replay and Live trading rules."""
import copy
import fcntl
import json
import os
import tempfile
from datetime import datetime, timezone

import store

# Dates, model strike spacing, funding and capital remain environment-specific.
FIELDS = ('symbols','threshold_mode','take_profit','stop_loss','strategy_exit',
          'stop_loss_exempt_fixed_minutes','symbol_quantity_caps','quantity_policy',
          'use_specific_exits','execution_overrides','daily_limits','return_risk','option_expiry',
          'budget_otm_all_symbols','allow_spx_multiple_entries','option_price_caps')


def path():
    return store.HOME/'trading-defaults.json'


def read():
    if not path().exists():return None
    data=json.loads(path().read_text())
    if data.get('version')!=1 or not isinstance(data.get('rules'),dict):
        raise ValueError('共享交易参数文件无效。')
    import replay_parameters
    replay_parameters.validate(data['rules'])
    return data


def overlay(values):
    values=copy.deepcopy(values)
    record=read()
    if record is None:return values
    for key in FIELDS:values.pop(key,None)
    values.update({k:copy.deepcopy(v) for k,v in record['rules'].items() if k in FIELDS})
    return values


def revision():
    data=read()
    return store.digest(data['rules']) if data else None


def save(values, source, expected_revision=None):
    import replay_parameters
    rules={k:copy.deepcopy(values[k]) for k in FIELDS if k in values}
    replay_parameters.validate(rules)
    store.HOME.mkdir(parents=True,exist_ok=True)
    with (store.HOME/'trading-defaults.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if expected_revision is not None and expected_revision!=revision():
            raise ValueError('共享参数已在另一页面更新，请重新载入后保存。')
        prior=read() or {'rules':{}}
        rules={**{k:v for k,v in prior['rules'].items() if k not in FIELDS},**rules}
        record=dict(version=1,saved_at=datetime.now(timezone.utc).isoformat(),source=source,rules=rules)
        fd,temp=tempfile.mkstemp(prefix='.trading-defaults-',dir=store.HOME)
        try:
            with os.fdopen(fd,'w') as out:
                json.dump(record,out,ensure_ascii=False,indent=2);out.write('\n');out.flush();os.fsync(out.fileno())
            os.replace(temp,path())
        finally:
            if os.path.exists(temp):os.unlink(temp)
    return record


def initialize_from_paper():
    """Explicit one-time migration requested by the user, never called on page open."""
    if read() is not None:raise ValueError('共享参数已经存在，不覆盖。')
    paper=json.loads((store.HOME/'paper-defaults.json').read_text())
    return save(paper,'Paper首次迁移')


def refresh_widgets(page, prefixes):
    """Invalidate stale Streamlit widget state after another page saves rules."""
    import streamlit as st
    current=revision();key='_shared_revision_'+page
    if key in st.session_state and st.session_state[key]!=current:
        for name in list(st.session_state):
            if any(name.startswith(prefix) for prefix in prefixes):del st.session_state[name]
    st.session_state[key]=current
    return current
