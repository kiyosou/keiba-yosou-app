"""取り込み(出走表・結果)で共通に使う部分。

・ファイル/貼り付けたテキストを読んで、1日・1競馬場ごとのデータに分ける
・取り込みを裏で動かし、進み具合を JOBS に記録する(進み具合の画面が0.7秒ごとに見に来る)
"""
import threading
import time
import uuid

from fastapi import UploadFile
from sqlmodel import Session, select

from database import engine
from models import StandardTime
from day_data import parse_day_text

# 取り込みの進み具合をメモリに置いておく(アプリを再起動すると消える)
JOBS: dict[str, dict] = {}


def load_standard_times(session) -> dict:
    """基準タイムを1回でまとめて読み込み、条件 → 勝ちタイム(秒) の辞書にする。"""
    table = {}
    for st in session.exec(select(StandardTime)).all():
        if st.winner_time_seconds:
            key = (st.venue, st.surface, st.distance, st.age, st.race_class)
            table.setdefault(key, st.winner_time_seconds)
    return table


def split_days(text: str) -> list[str]:
    """1つのテキストに「D|…」の行が2つ以上あれば、そこで分ける(複数の競馬場をつなげて貼ったとき用)。"""
    chunks, current = [], []
    for line in text.splitlines():
        if line.strip().startswith("D|") and any(l.strip().startswith("D|") for l in current):
            chunks.append("\n".join(current))
            current = []
        current.append(line)
    if current:
        chunks.append("\n".join(current))
    return chunks


async def read_sources(uploads: list[UploadFile] | None, raw_text: str) -> list[tuple[str, str]]:
    """選んだファイル(いくつでも)と、貼り付けたテキストを (名前, 中身) の一覧にする。"""
    sources = []
    for up in uploads or []:
        if up is not None and up.filename:
            content = await up.read()
            sources.append((up.filename, content.decode("utf-8-sig", errors="replace")))
    if raw_text.strip():
        sources.append(("貼り付けたテキスト", raw_text))
    return sources


def parse_sources(sources: list[tuple[str, str]]) -> tuple[list[dict], list[str]]:
    """テキストを読んで、1日・1競馬場ごとのデータ(day)の一覧と、読めなかった行の一覧を返す。"""
    days, errors = [], []
    for name, text in sources:
        for chunk in split_days(text):
            if not chunk.strip():
                continue
            day = parse_day_text(chunk)
            day["source"] = name
            errors += [f"{name}: {e}" for e in day["errors"]]
            if not day["date"] or not day["venue"]:
                errors.append(f"{name}: 「D|日付|競馬場」の行が無いので飛ばしました")
                continue
            days.append(day)
    return days, errors


def start_job(kind: str, days: list[dict], errors: list[str], total_horses: int, total_races: int,
              worker, *args) -> str:
    """取り込みを裏で始めて、job_id を返す。worker(job, session, days, *args) が実際の取り込み。"""
    now = time.time()
    for old_id in [k for k, v in JOBS.items() if v.get("finished_at") and now - v["finished_at"] > 3600]:
        JOBS.pop(old_id, None)   # 1時間以上前に終わった取り込みの記録は消す

    job_id = uuid.uuid4().hex
    JOBS[job_id] = {
        "kind": kind,                      # entries(出走表) / results(結果)
        "state": "running",
        "message": "準備しています",
        "total_horses": total_horses,
        "done_horses": 0,
        "total_races": total_races,
        "done_races": 0,
        "groups": [],
        "errors": errors,
        "day_label": "、".join(f"{d['date']} {d['venue']}" for d in days),
        "finished_at": None,
        "cancel": False,                   # 「中止する」を押すと True。1日分ずつ区切りのいいところで止める
    }

    def run():
        job = JOBS[job_id]
        try:
            # expire_on_commit=False: 保存のたびに読み込んだデータを捨てない(捨てると1件ずつ読み直して遅くなる)
            with Session(engine, expire_on_commit=False) as session:
                with session.no_autoflush:      # 1件ずつ勝手に書き込まず、まとめて書く
                    worker(job, session, days, *args)
            if job.get("cancel"):
                job["message"] = "中止しました(中止する前に取り込んだ日の分は保存されています)"
                job["state"] = "cancelled"
            else:
                job["message"] = "完了しました"
                job["state"] = "done"
        except Exception as e:  # 途中で失敗しても画面に理由を出す
            job["state"] = "error"
            job["message"] = f"途中でエラーになりました: {e}"
        finally:
            job["finished_at"] = time.time()
            import app_cache
            app_cache.clear()       # 新しいレースが入ったので、キャッシュを読み直させる

    threading.Thread(target=run, daemon=True).start()
    return job_id
