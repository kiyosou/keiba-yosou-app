import os
from dotenv import load_dotenv
from sqlmodel import SQLModel, create_engine

load_dotenv()

database_url = os.getenv("DATABASE_URL", "sqlite:///database.db")
# pool_size: 同時に問い合わせを投げる(routers/rating.py の run_parallel)ので、つないでおく本数を多めにする
engine = create_engine(database_url, pool_pre_ping=True, pool_size=10, max_overflow=10) \
    if not database_url.startswith("sqlite") else create_engine(database_url)

def create_db_and_tables() -> bool:
    """足りないテーブルを作る。PCがスリープから起きた直後などで接続できないことがあるので、3回まで試す。"""
    import time
    import rating_models  # noqa: F401  レーティング用のテーブルも作るために読み込んでおく
    for i in range(3):
        try:
            SQLModel.metadata.create_all(engine)
            _add_indexes()
            _add_columns()
            return True
        except Exception as e:
            if i < 2:
                print(f"[待機] データベースに接続できなかったので、5秒後にもう一度試します({i + 1}/3)")
                time.sleep(5)
            else:
                print(f"[警告] 起動時にデータベースへ接続できませんでした。ネットワークを確認して、アプリを起動し直してください: {e}")
    return False


# よく絞り込みに使う列の索引(インデックス)。あとから作ったテーブルには最初から付いているが、
# 前からあるテーブルには付いていないので、無ければ作る(何度動かしても大丈夫)。
INDEXES = [
    ("ix_race_date_venue", "race", "date, venue"),
    ("ix_horse_race_id", "horse", "race_id"),
    ("ix_horse_name", "horse", "name"),
    ("ix_actualresult_race_id", "actualresult", "race_id"),
    ("ix_raceresult_race_id", "raceresult", "race_id"),
]


def _add_indexes():
    from sqlalchemy import text
    try:
        with engine.begin() as conn:
            for name, table, cols in INDEXES:
                conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({cols})"))
    except Exception as e:      # 索引が作れなくても動きはするので、止めない
        print(f"[注意] 索引を作れませんでした: {e}")


# あとから足した列。前からあるテーブルには無いので、無ければ足す(何度動かしても大丈夫)。
# 走りの脚質(runrecord.style)は、4角の位置から決める(1〜2番手 逃げ / 3〜6 先行 / 7〜11 差し / 12〜 追込。
# parsing.infer_running_style と同じ)。空のものだけ埋めるので、2回目からはほぼ何もしない。
FILL_STYLE_SQL = """
UPDATE runrecord SET style = CASE
    WHEN substring(corners from '(\\d+)\\D*$')::int <= 2 THEN '逃げ'
    WHEN substring(corners from '(\\d+)\\D*$')::int <= 6 THEN '先行'
    WHEN substring(corners from '(\\d+)\\D*$')::int <= 11 THEN '差し'
    ELSE '追込' END
WHERE style = '' AND corners ~ '\\d'
"""


def _add_columns():
    from sqlalchemy import text
    if database_url.startswith("sqlite"):
        return
    try:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE runrecord ADD COLUMN IF NOT EXISTS style VARCHAR NOT NULL DEFAULT ''"))
            n = conn.execute(text(FILL_STYLE_SQL)).rowcount
            if n:
                print(f"[脚質] 走りの記録 {n} 件に、実際に走った脚質を入れました")
    except Exception as e:
        print(f"[注意] 走りの脚質の列を用意できませんでした: {e}")
