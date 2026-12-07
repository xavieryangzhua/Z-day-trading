import json
import pytest
import store
from paper_paths import database_path


def test_legacy_location_and_explicit_missing_database_fail_closed(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'HOME',tmp_path)
    assert database_path()==tmp_path/'paper.sqlite3'
    target=tmp_path/'local'/'paper.sqlite3'
    (tmp_path/'paper-db-location.json').write_text(json.dumps({'path':str(target)}))
    with pytest.raises(FileNotFoundError):database_path()
    assert not target.exists()
    target.parent.mkdir();target.touch()
    assert database_path()==target


def test_reject_relative_location(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'HOME',tmp_path)
    (tmp_path/'paper-db-location.json').write_text(json.dumps({'path':'paper.sqlite3'}))
    with pytest.raises(ValueError):database_path()
