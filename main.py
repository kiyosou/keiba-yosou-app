from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import OperationalError

import app_cache

from database import create_db_and_tables
from templates import templates
from routers import races, horses, results, favorites, standard_times, analysis, day_import, rating
from routers import import_entries, import_results, course

app = FastAPI()
app.mount("/static", StaticFiles(directory="static"), name="static")

@app.on_event("startup")
def on_startup():
    if create_db_and_tables():
        # 前の仕組み(レースごとに過去走をコピー)から、馬の台帳に1回だけ移す
        try:
            from sqlmodel import Session
            from database import engine
            from run_store import migrate_past_runs
            with Session(engine) as session:
                n = migrate_past_runs(session)
            if n:
                print(f"[台帳] 過去走 {n} 件を馬の台帳に移しました")
        except Exception as e:
            print(f"[警告] 馬の台帳への移し替えに失敗しました: {e}")

@app.middleware("http")
async def clear_cache_after_write(request: Request, call_next):
    """保存・取り込みなど(GET以外)のあとは、キャッシュしていたデータを捨てて読み直させる。"""
    response = await call_next(request)
    # 自分の買い目の登録・削除は、キャッシュしているデータに関係ないので捨てない(捨てると次の表示が遅くなる)
    # 取り込んだデータだけで決まる重い集計(展開の指数・相手関係など)は残す(取り込みのときは取り込みの側で全部捨てる)
    if request.method != "GET" and not request.url.path.startswith("/mybets"):
        app_cache.clear_light()
    return response


@app.exception_handler(OperationalError)
def db_unreachable(request: Request, exc: OperationalError):
    """データベース(Neon)につながらないとき、長いエラーの代わりに分かりやすい画面を出す。
    PCのネットがつながっていない・スリープ明けなどで起きる。"""
    print(f"[接続エラー] データベースにつながりませんでした: {request.url.path}")
    html = """<!doctype html><html lang="ja"><head><meta charset="utf-8"><title>接続エラー</title>
<link rel="stylesheet" href="/static/style.css"></head>
<body style="padding:2rem;font-family:sans-serif;">
<h1>データベースにつながりませんでした</h1>
<p>インターネットの接続が切れているか、スリープから戻った直後の可能性があります。</p>
<p>ネットがつながっているか確認して、少し待ってから「もう一度読み込む」を押してください。</p>
<p style="display:flex;gap:0.6rem;">
<a class="btn-link" href="javascript:location.reload()">もう一度読み込む</a>
<a class="btn-link" href="/">ホームへ</a></p>
</body></html>"""
    return HTMLResponse(html, status_code=503)


@app.get("/")
def home(request: Request):
    return templates.TemplateResponse("home.html", {"request": request})

app.include_router(races.router)
app.include_router(horses.router)
app.include_router(results.router)
app.include_router(favorites.router)
app.include_router(standard_times.router)
app.include_router(analysis.router)
app.include_router(day_import.router)
app.include_router(rating.router)
app.include_router(import_entries.router)
app.include_router(import_results.router)
app.include_router(course.router)
