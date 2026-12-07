import os
from dotenv import load_dotenv
from sqlmodel import SQLModel, create_engine

load_dotenv()

database_url = os.getenv("DATABASE_URL", "sqlite:///database.db")
engine = create_engine(database_url, pool_pre_ping=True)

def create_db_and_tables() -> bool:
    """足りないテーブルを作る。PCがスリープから起きた直後などで接続できないことがあるので、3回まで試す。"""
    import time
    import rating_models  # noqa: F401  レーティング用のテーブルも作るために読み込んでおく
    for i in range(3):
        try:
            SQLModel.metadata.create_all(engine)
            return True
        except Exception as e:
            if i < 2:
                print(f"[待機] データベースに接続できなかったので、5秒後にもう一度試します({i + 1}/3)")
                time.sleep(5)
            else:
                print(f"[警告] 起動時にデータベースへ接続できませんでした。ネットワークを確認して、アプリを起動し直してください: {e}")
    return False
