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


# ---- 過去の開催をまとめて入れる(ダウンロードのフォルダ経由) ---------------------------------
# Claude がJRAの「過去のレース結果」で1か月分を集めて、ブラウザのダウンロードとして
# 「JRA過去_YYYYMM.txt」を1つ保存する(tools/jra_past.js)。中身は「##FILE 出走表 / 結果 / 払戻 / オッズ」で区切った4つ。
# ここはそれを、今年の分と同じ月ごとの4つのファイルにして「データ」フォルダへ置き、出走表 → 結果 の順に取り込む。
MONTH_FILES = {"出走表": ("出走表", "出走表_{ym}.txt"), "結果": ("結果つき過去レース", "結果_{ym}.txt"),
               "払戻": ("結果つき過去レース", "払戻_{ym}.txt"), "オッズ": ("オッズ", "オッズ_{ym}.txt")}


def _downloads_dir():
    from pathlib import Path
    return Path.home() / "Downloads"


def _inbox_months() -> list[str]:
    """ダウンロードのフォルダにある「JRA過去_YYYYMM.txt」の月(YYYYMM)を古い順に。"""
    import re
    d = _downloads_dir()
    if not d.exists():
        return []
    return sorted(m.group(1) for f in d.glob("JRA過去_*.txt") if (m := re.fullmatch(r"JRA過去_(\d{6})\.txt", f.name)))


def _split_bundle(text: str) -> dict:
    """「##FILE 名前」で区切られた中身を {名前: テキスト} に分ける。"""
    parts, name, buf = {}, None, []
    for line in text.splitlines():
        if line.startswith("##FILE "):
            if name:
                parts[name] = "\n".join(buf).strip("\n") + "\n"
            name, buf = line[7:].strip(), []
        elif name:
            buf.append(line)
    if name:
        parts[name] = "\n".join(buf).strip("\n") + "\n"
    return parts


@router.post("/day-import/jra-inbox")
def day_import_jra_inbox():
    """ダウンロードのフォルダに来た月を1か月だけ取り込み始める。job_id と月を返す。無ければ waiting だけ返す。
    ほかの取り込みが動いているあいだは始めない(同時に動かすと重いので)。"""
    import jra_fetch
    if any(j["state"] == "running" for j in JOBS.values()):
        return {"busy": True}
    months = _inbox_months()
    if not months:
        return {"waiting": 0}
    ym = months[0]
    src = _downloads_dir() / f"JRA過去_{ym}.txt"
    parts = _split_bundle(src.read_text(encoding="utf-8"))
    if not all(k in parts for k in MONTH_FILES):
        src.rename(src.with_name(f"JRA過去_{ym}_読めない.txt"))
        return {"error": f"JRA過去_{ym}.txt の中身が足りません", "waiting": len(months) - 1}
    paths = {}
    for key, (folder, fname) in MONTH_FILES.items():
        dest = jra_fetch.data_dir() / folder / fname.format(ym=ym)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(parts[key], encoding="utf-8")
        paths[key] = dest
    src.unlink()      # 「データ」フォルダに置けたので、ダウンロードのほうは消す
    job_id = start_job("results", [], [], 0, 0, jra_fetch.run_jra_month, ym, paths)
    return {"job_id": job_id, "month": ym, "waiting": len(months) - 1}


@router.get("/day-import/jra-job/{job_id}")
def day_import_jra_job(job_id: str):
    """jra-inbox で始めた取り込みの進み具合。"""
    job = JOBS.get(job_id)
    if not job:
        return JSONResponse({"state": "missing"}, status_code=404)
    return {"state": job["state"], "message": job["message"], "races": job["total_races"], "errors": job["errors"][:5]}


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


@router.post("/day-import/backfill-runs")
def backfill_runs():
    """結果はあるのに走りの記録に入っていない走りを足す(何度動かしても大丈夫)。"""
    from fastapi.responses import JSONResponse
    from sqlmodel import Session
    from database import engine
    import run_store
    import app_cache
    from database import refresh_styles
    with Session(engine) as session:
        n = run_store.backfill_from_results(session)
    restyled = refresh_styles()       # 脚質の決め方を変えたときのため、違うものだけ入れ直す
    if n or restyled:
        app_cache.clear("style_idx", "course_style", "rr_rows", "level_index")
    return JSONResponse({"added": n, "restyled": restyled})
