import copy
import json

from streamlit.testing.v1 import AppTest

import replay_preferences as prefs
import replay_parameters as params
import store
from test_replay import config


def current_config():
    cfg=config()
    cfg.update(symbols=['QQQ','NVDA','TSLA','AAPL','META','MU','GOOGL','SPX'],take_profit=25.,stop_loss=20.,
        strategy_exit=True,allow_download=False,stop_loss_exempt_fixed_minutes=[10,30],
        symbol_quantity_caps={s:1 for s in ('NVDA','TSLA','AAPL','META','MU','GOOGL')},
        quantity_policy={**params.DEFAULT_QUANTITY,'all_in_return':100.,'all_in_win':80.,'tier_return':80.,
                         'tier_win':70.,'base_filter':True,'base_return':50.,'base_win':60.,'base_operator':'any'},
        use_specific_exits=False,execution_overrides={'symbols':{},'buys':{},'combinations':{}})
    return cfg


def test_defaults_read_only_atomic_save_and_copy(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'HOME',tmp_path)
    assert prefs.load()=={} and not list(tmp_path.iterdir())
    cfg=current_config();cfg['label']='do not reuse'
    before=copy.deepcopy(cfg)
    prefs.save(cfg)
    assert cfg==before
    saved=prefs.load()
    assert saved['quantity_policy']==cfg['quantity_policy']
    assert saved['symbol_quantity_caps']==cfg['symbol_quantity_caps']
    assert 'label' not in saved and 'dates' not in saved
    assert saved['date_mode']=='最近完整交易周'
    saved['quantity_policy']['base_return']=0
    assert prefs.load()['quantity_policy']['base_return']==50
    assert not prefs.path().with_suffix('.tmp').exists()
    prefs.save(cfg,'单日')
    assert prefs.load()['dates']==cfg['dates']


def test_saved_defaults_seed_fresh_ui_without_starting_and_can_update(tmp_path,monkeypatch):
    import replay_control
    monkeypatch.setattr(store,'HOME',tmp_path)
    calls=[]
    monkeypatch.setattr(replay_control,'start',lambda cfg:calls.append(cfg) or 'test')
    cfg=current_config(); prefs.save(cfg)
    before=prefs.path().read_bytes()
    app=AppTest.from_string('import replay_ui\nreplay_ui.render_setup()').run()
    assert not app.exception and not calls
    assert prefs.path().read_bytes()==before
    assert next(w for w in app.number_input if w.key=='replay_global_quantity_all_in_return').value==100.
    assert next(w for w in app.number_input if w.key=='replay_global_quantity_tier_win').value==70.
    assert next(w for w in app.number_input if w.key=='replay_global_quantity_base_win').value==60.
    assert next(w for w in app.checkbox if w.key=='replay_global_quantity_base_filter').value
    assert not next(w for w in app.checkbox if w.key=='replay_use_specific_exits').value
    assert all(next(w for w in app.number_input if w.key=='replay_cap_'+s).value==1 for s in cfg['symbol_quantity_caps'])
    next(w for w in app.number_input if w.key=='replay_global_quantity_base_win').set_value(65.).run()
    next(w for w in app.button if w.label=='保存当前参数为默认值').click().run()
    assert not app.exception and not calls
    assert prefs.load()['quantity_policy']['base_win']==65.
    fresh=AppTest.from_string('import replay_ui\nreplay_ui.render_setup()').run()
    assert not fresh.exception
    assert next(w for w in fresh.number_input if w.key=='replay_global_quantity_base_win').value==65.


def test_broken_preferences_report_without_rewriting(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'HOME',tmp_path)
    prefs.path().write_text('bad JSON')
    app=AppTest.from_string('import replay_ui\nreplay_ui.render_setup()').run()
    assert not app.exception and any('无法读取已保存的默认参数' in w.value for w in app.warning)
    assert prefs.path().read_text()=='bad JSON'
