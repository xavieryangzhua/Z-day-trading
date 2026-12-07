import json
from datetime import date

import pandas as pd
import pytest

import equities
import replay_data as data
import store
from scripts import update_market_data as update


def setup_sources(monkeypatch,tmp_path):
    root=tmp_path/'project';base=root/'data'/'base';extra=root/'data'/'replay';home=root/'storage'
    base.mkdir(parents=True);extra.mkdir();home.mkdir()
    monkeypatch.setattr(store,'ROOT',root);monkeypatch.setattr(store,'HOME',home)
    monkeypatch.setattr(equities,'DATA_DIR',base)
    def csv(path,day):
        idx=pd.date_range(day+' 09:30',periods=390,freq='min',tz=data.NY)
        pd.DataFrame(dict(timestamp=idx.tz_convert('UTC').astype(str),open=100.,high=101.,low=99.,close=100.,volume=100.)).to_csv(path,index=False)
    sources=[];supplements={}
    for symbol in update.SYMBOLS:
        path=base/f'{symbol}_1min.csv';csv(path,'2026-11-23')
        sources.append(dict(symbol=symbol,file=path.name,sha256=data.digest_file(path),rows_by_day={'2026-11-23':390}))
        path=extra/f'{symbol}_2026-11-24.csv';csv(path,'2026-11-24')
        supplements[symbol]={'2026-11-24':dict(file=path.name,sha256=data.digest_file(path),rows=390)}
    (base/'sources.json').write_text(json.dumps(sources))
    (extra/'sources.json').write_text(json.dumps(supplements))
    (root/'data'/'source.json').write_text(json.dumps(sources[0]))
    (home/'ideas.json').write_text('[]')
    backup=home/'backup';backup.mkdir()
    return base,extra,backup


def test_promote_preserves_raw_backup_and_no_duplicate_replay_days(monkeypatch,tmp_path):
    base,extra,backup=setup_sources(monkeypatch,tmp_path)
    old=(base/'SPY_1min.csv').read_bytes()
    update.promote(date(2026,11,24),backup)
    assert (backup/'SPY_1min.csv').read_bytes()==old
    sources,supplements=data.manifests()
    for symbol in update.SYMBOLS:
        entry=sources[symbol]
        assert entry['rows']==780 and entry['days']==2
        assert data.digest_file(base/entry['file'])==entry['sha256']
        assert supplements[symbol]=={}
        assert (extra/f'{symbol}_2026-11-24.csv').exists()
    spy=json.loads((store.ROOT/'data/source.json').read_text())
    assert data.digest_file(store.ROOT/'data'/spy['file'])==spy['sha256']


def test_incomplete_symbol_never_replaces_active_sources(monkeypatch,tmp_path):
    base,extra,backup=setup_sources(monkeypatch,tmp_path)
    original={p.name:p.read_bytes() for p in base.iterdir()}
    sources=json.loads((extra/'sources.json').read_text());sources['SPX']={}
    (extra/'sources.json').write_text(json.dumps(sources))
    with pytest.raises(ValueError,match='SPX missing'):update.promote(date(2026,11,24),backup)
    assert {p.name:p.read_bytes() for p in base.iterdir()}==original
