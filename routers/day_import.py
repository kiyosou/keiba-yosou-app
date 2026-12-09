"""「1日分まとめて取り込み」の入口(出走表 / 結果を選ぶ画面)と、取り込みの進み具合の画面。

出走表の取り込み → routers/import_entries.py
結果の取り込み   → routers/import_results.py
共通の部分        → import_common.py
"""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, HTMLResponse

from templates import templates
from import_common import JOBS

router = APIRouter()

KIND_LABELS = {"entries": "出走表", "results": "結果"}


@router.get("/day-import")
def day_import_menu(request: Request):
    return templates.TemplateResponse("day_import.html", {"request": request})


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
