"""Single Paper database location; UI lookups never create files."""
import json
from pathlib import Path
import store


def database_path():
    marker = store.HOME / 'paper-db-location.json'
    if not marker.exists():
        return store.HOME / 'paper.sqlite3'
    path = Path(json.loads(marker.read_text())['path'])
    if not path.is_absolute() or path.name != 'paper.sqlite3':
        raise ValueError('Paper数据库位置配置无效。')
    if not path.is_file():
        raise FileNotFoundError('已配置的Paper数据库不存在；拒绝创建空账本。')
    return path
