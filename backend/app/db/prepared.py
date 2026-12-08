"""PostgreSQL接続単位のPREPARE管理。トランザクション境界を変えず計画時間を省く。"""
import re
import threading
import weakref

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

_PREPARED_BY_CONN: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_PREPARED_LOCK = threading.Lock()
_EXEC_SQL_CACHE: dict[tuple[str, tuple[str, ...]], object] = {}


def _driver_connection(db):
    fairy = db.connection().connection
    return getattr(fairy, 'driver_connection', None) or getattr(fairy, 'connection', None)


def _to_pg_sql(sa_sql, param_order):
    pg_sql = sa_sql.text
    for idx, pname in enumerate(param_order, 1):
        pg_sql = re.sub(rf':{re.escape(pname)}\b', f'${idx}', pg_sql)
    return pg_sql


def _exec_sql(name, param_order):
    key = (name, tuple(param_order))
    cached = _EXEC_SQL_CACHE.get(key)
    if cached is None:
        args = ', '.join(':' + p for p in param_order)
        cached = text(f'EXECUTE {name} ({args})')
        _EXEC_SQL_CACHE[key] = cached
    return cached


def ensure_prepared(db, specs):
    """未PREPAREのPostgreSQL接続に対してのみautocommit=Trueで一括PREPAREする。

    specsは (name, param_types, sa_sql, param_order) の反復可能オブジェクト。
    """
    if db.get_bind().dialect.name != 'postgresql':
        return
    driver = _driver_connection(db)
    if driver is None:
        return
    with _PREPARED_LOCK:
        prepared = _PREPARED_BY_CONN.get(driver)
        if prepared is None:
            prepared = set()
            _PREPARED_BY_CONN[driver] = prepared
        missing = [item for item in specs if item[0] not in prepared]
    if not missing:
        return
    # editor_gateの接続直後(実クエリ未実行)だけを呼び出し元とする。
    # 空の暗黙BEGINを閉じてからautocommit=TrueでPREPAREし、ROLLBACK後も文を残す。
    db.rollback()
    old_autocommit = getattr(driver, 'autocommit', False)
    tx_status = getattr(getattr(driver, 'info', None), 'transaction_status', 0)
    if not old_autocommit and tx_status != 0:
        return
    newly_prepared = []
    try:
        driver.autocommit = True
        cur = driver.cursor()
        try:
            for name, param_types, sa_sql, param_order in missing:
                try:
                    cur.execute(f'PREPARE {name} ({param_types}) AS {_to_pg_sql(sa_sql, param_order)}')
                    newly_prepared.append(name)
                except Exception as exc:
                    if getattr(exc, 'pgcode', None) == '42P05':
                        newly_prepared.append(name)
        finally:
            cur.close()
    except Exception:
        pass
    finally:
        try:
            driver.autocommit = old_autocommit
        except Exception:
            pass
    if newly_prepared:
        with _PREPARED_LOCK:
            prepared = _PREPARED_BY_CONN.get(driver)
            if prepared is None:
                prepared = set()
                _PREPARED_BY_CONN[driver] = prepared
            prepared.update(newly_prepared)


def execute_prepared(db, name, sa_sql, params, param_order, *, fallback_on_missing=False):
    """接続でPREPARE済みならEXECUTEを使い、未準備やSQLiteでは通常SQLを実行する。"""
    if db.get_bind().dialect.name == 'postgresql':
        driver = _driver_connection(db)
        if driver is not None:
            with _PREPARED_LOCK:
                prepared = _PREPARED_BY_CONN.get(driver)
                is_prepared = prepared is not None and name in prepared
            if is_prepared:
                try:
                    return db.execute(_exec_sql(name, param_order), params)
                except SQLAlchemyError as exc:
                    if getattr(getattr(exc, 'orig', None), 'pgcode', None) == '26000':
                        with _PREPARED_LOCK:
                            current = _PREPARED_BY_CONN.get(driver)
                            if current is not None:
                                current.discard(name)
                        if fallback_on_missing:
                            db.rollback()
                            return db.execute(sa_sql, params)
                    raise
    return db.execute(sa_sql, params)
