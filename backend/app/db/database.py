import os

from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

def get_database_url():
    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        return database_url

    required = ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise RuntimeError("Missing database environment variables: " + ", ".join(missing))

    # URL.create handles passwords containing @, :, / and other URL characters.
    return URL.create(
        "postgresql+psycopg2",
        username=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
        host=os.environ.get("POSTGRES_HOST", "db"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        database=os.environ["POSTGRES_DB"],
    )


SQLALCHEMY_DATABASE_URL = get_database_url()


def _create_app_engine(url):
    """PostgreSQL接続時の同時認可バーストによるプール枯渇を防ぐ設定でエンジンを作成する。"""
    driver = getattr(url, "drivername", None)
    is_sqlite = (driver.startswith("sqlite") if isinstance(driver, str)
                 else str(url).startswith("sqlite"))
    if is_sqlite:
        return create_engine(url)
    pool_size = max(5, min(64, int(os.environ.get("DB_POOL_SIZE", "20"))))
    max_overflow = max(0, min(64, int(os.environ.get("DB_MAX_OVERFLOW", "20"))))
    return create_engine(
        url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_recycle=1800,
    )


engine = _create_app_engine(SQLALCHEMY_DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def warm_postgres_pool(bind=None, count=None):
    """ワーカー起動時にPostgreSQL接続を事前確立し、初回認可バーストでの接続遅延を防ぐ。"""
    target = engine if bind is None else bind
    if target.dialect.name != "postgresql":
        return 0
    desired = max(1, min(16, int(os.environ.get("DB_WARM_CONNECTIONS", "4")) if count is None else int(count)))
    opened = []
    try:
        for _ in range(desired):
            opened.append(target.connect())
        return len(opened)
    except Exception:
        return len(opened)
    finally:
        for conn in opened:
            try:
                conn.close()
            except Exception:
                pass

Base = declarative_base()


def create_startup_tables(bind):
    """従来の初期テーブルだけを作り、明示的な移行が必要な追加テーブルは作らない。

    uvicorn --reloadでモデルが再読込されても、レビュー判定の移行を実DBへ
    暗黙に適用しないための境界。判定テーブルは003 SQLで運用者が作成する。
    テストは専用エンジンでmetadata.create_allを明示して全テーブルを用意できる。
    """
    startup_tables = [table for table in Base.metadata.sorted_tables
                      if not table.info.get("requires_explicit_migration", False)]
    Base.metadata.create_all(bind=bind, tables=startup_tables)

# 各 API リクエストで DB セッションを扱い、処理後に自動で閉じる依存関数
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
