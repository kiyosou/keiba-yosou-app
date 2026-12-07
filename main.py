from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from database import create_db_and_tables
from templates import templates
from routers import races, horses, results, favorites, dev, standard_times, analysis, day_import, rating
from routers import import_entries, import_results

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

@app.get("/")
def home(request: Request):
    return templates.TemplateResponse("home.html", {"request": request})

app.include_router(races.router)
app.include_router(horses.router)
app.include_router(results.router)
app.include_router(favorites.router)
app.include_router(dev.router)
app.include_router(standard_times.router)
app.include_router(analysis.router)
app.include_router(day_import.router)
app.include_router(rating.router)
app.include_router(import_entries.router)
app.include_router(import_results.router)
