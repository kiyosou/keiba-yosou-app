"""「1日分まとめて取り込み」の入口(出走表 / 結果を選ぶ画面)と、取り込みの進み具合の画面。

出走表の取り込み → routers/import_entries.py
結果の取り込み   → routers/import_results.py
共通の部分        → import_common.py
"""
from datetime import date as _date, timedelta

from fastapi import APIRouter, Request, Form
from fastapi.responses import JSONResponse, HTMLResponse, RedirectResponse

from templates import templates
from import_common import JOBS, start_job

router = APIRouter()

KIND_LABELS = {"entries": "出走表", "results": "結果"}


@router.get("/day-import")
def day_import_menu(request: Request, error: str = ""):
    tomorrow = (_date.today() + timedelta(days=1)).isoformat()
    return templates.TemplateResponse("day_import.html", {"request": request, "tomorrow": tomorrow,
                                                          "today": _date.today().isoformat(), "error": error})


@router.post("/day-import/jra-entries")
def day_import_jra(date: str = Form("")):
    """保存してあるJRAの出馬表(データ/出走表/出走表_YYYYMMDD_JRA.txt)を、上書きで取り込む。"""
    import jra_fetch
    try:
        _date.fromisoformat(date)
    except ValueError:
        return RedirectResponse("/day-import?error=日付を選んでください", status_code=303)
    job_id = start_job("entries", [], [], 0, 0, jra_fetch.run_jra_entries, date)
    return RedirectResponse(f"/day-import/progress/{job_id}", status_code=303)


@router.post("/day-import/jra-results")
def day_import_jra_results(date: str = Form("")):
    """保存してあるJRAの結果(データ/結果つき過去レース/結果_YYYYMMDD_JRA.txt)を取り込む。"""
    import jra_fetch
    try:
        _date.fromisoformat(date)
    except ValueError:
        return RedirectResponse("/day-import?error=日付を選んでください", status_code=303)
    job_id = start_job("results", [], [], 0, 0, jra_fetch.run_jra_results, date)
    return RedirectResponse(f"/day-import/progress/{job_id}", status_code=303)


@router.get("/day-import/progress/{job_id}")
def day_import_progress_page(request: Request, job_id: str):
    job = JOBS.get(job_id)
    if not job:
        return HTMLResponse("この取り込みの記録が見つかりません(アプリを再起動すると消えます)", status_code=404)
    return templates.TemplateResponse("day_import_progress.html", {
        "request": request, "job_id": job_id, "day_label": job["day_label"],
        "kind_label": KIND_LABELS.get(job["kind"], ""),
    })


@router.get("/day-import/status/{job_id}")
def day_import_status(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        return JSONResponse({"state": "missing"}, status_code=404)
    total = job["total_horses"] or 1
    return {
        "state": job["state"],
        "message": job["message"],
        "done_horses": job["done_horses"],
        "total_horses": job["total_horses"],
        "done_races": job["done_races"],
        "total_races": job["total_races"],
        "percent": round(job["done_horses"] / total * 100),
    }


@router.post("/day-import/cancel/{job_id}")
def day_import_cancel(job_id: str):
    """取り込みを中止する。今やっている日の分が終わったところで止まる。"""
    job = JOBS.get(job_id)
    if not job:
        return JSONResponse({"state": "missing"}, status_code=404)
    if job["state"] == "running":
        job["cancel"] = True
        job["message"] = "中止しています(今の日の分が終わったら止まります)"
    return {"state": job["state"]}


@router.get("/day-import/result/{job_id}")
def day_import_result(request: Request, job_id: str):
    job = JOBS.get(job_id)
    if not job:
        return HTMLResponse("この取り込みの記録が見つかりません(アプリを再起動すると消えます)", status_code=404)
    error = job["message"] if job["state"] == "error" else ""
    page = "import_entries.html" if job["kind"] == "entries" else "import_results.html"
    return templates.TemplateResponse(page, {
        "request": request, "groups": job["groups"], "errors": job["errors"],
        "error": error, "raw_text": "",
    })
