from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import OperationalError

import app_cache
import site_mode

from database import create_db_and_tables
from templates import templates
from routers import races, horses, results, favorites, standard_times, analysis, day_import, rating
from routers import import_entries, import_results, course, tokka

# 見るだけモード(公開用)では、全部の操作を試せる /docs などを出さない
app = FastAPI(**({"docs_url": None, "redoc_url": None, "openapi_url": None} if site_mode.READ_ONLY else {}))
app.mount("/static", StaticFiles(directory="static"), name="static")

@app.on_event("startup")
async def limit_threads():
    """見るだけ(Render・メモリ512MB)のときは、同時に動かす画面の処理を少なくする。
    重い画面がいくつも同時に動くと、そのぶんメモリを同時に使ってあふれるため。"""
    import site_mode
    if site_mode.READ_ONLY:
        import anyio.to_thread
        anyio.to_thread.current_default_thread_limiter().total_tokens = 4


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
async def read_only_guard(request: Request, call_next):
    """見るだけモードでは、データを変える操作と、管理用の画面を止める。"""
    if site_mode.blocked(request.method, request.url.path, request.url.query):
        if request.method in ("GET", "HEAD"):
            return RedirectResponse("/?ro=1", status_code=303)
        return HTMLResponse("見るだけモードなので、この操作はできません。", status_code=403)
    return await call_next(request)


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception):
    """思わぬエラー: 作者にメールで知らせて、分かりやすい画面を出す。"""
    import traceback
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    print(tb)
    sent = site_mode.notify(
        f"エラー: {type(exc).__name__} ({request.url.path})",
        f"URL: {request.url}\nメソッド: {request.method}\n時刻: {__import__('time').strftime('%Y-%m-%d %H:%M:%S')}\n\n{tb}",
        key=f"{request.url.path}|{type(exc).__name__}|{str(exc)[:80]}")
    msg = "作者に自動で知らせました。" if sent else ""
    report = '<a class="btn-link" href="/report">不具合を報告する</a>' if site_mode.mail_ready() else ""
    html = f"""<!doctype html><html lang="ja"><head><meta charset="utf-8"><title>エラー</title>
<link rel="stylesheet" href="/static/style.css"></head>
<body style="padding:2rem;font-family:sans-serif;">
<h1>エラーが起きました</h1>
<p>表示中に思わぬエラーが起きました。{msg}</p>
<p style="display:flex;gap:0.6rem;"><a class="btn-link" href="javascript:history.back()">戻る</a>
<a class="btn-link" href="/">ホームへ</a>{report}</p>
</body></html>"""
    return HTMLResponse(html, status_code=500)


@app.get("/report")
def report_form(request: Request, sent: int = 0, page: str = ""):
    if not site_mode.mail_ready():               # メールの設定がまだなら、報告の画面は出さない
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse("report.html", {"request": request, "sent": sent, "page": page,
                                                      "mail_ready": site_mode.mail_ready()})


@app.post("/report")
async def report_send(request: Request):
    form = await request.form()
    if form.get("website"):                      # 機械の書き込みよけ(人には見えない欄)
        return RedirectResponse("/report?sent=1", status_code=303)
    text = (form.get("message") or "").strip()[:3000]
    if not text:
        return RedirectResponse("/report", status_code=303)
    ip = request.client.host if request.client else "?"
    if not site_mode.report_allowed(ip):
        return RedirectResponse("/report?sent=2", status_code=303)
    name = (form.get("name") or "").strip()[:50] or "(名前なし)"
    page = (form.get("page") or "").strip()[:300]
    site_mode.notify(f"不具合の報告: {name}", f"名前: {name}\nページ: {page}\n\n{text}")
    return RedirectResponse("/report?sent=1", status_code=303)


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
    """ホーム: 今日(無ければ次の開催日)のダッシュボード。"""
    import home_data
    from sqlmodel import Session as _S
    from database import engine
    with _S(engine) as session:
        d = home_data.build(session)
    return templates.TemplateResponse("home.html", {"request": request, "d": d})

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
app.include_router(tokka.router)


