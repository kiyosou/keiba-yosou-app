import threading
import time
import uuid

from fastapi import APIRouter, Request, Form, UploadFile, File
from fastapi.responses import JSONResponse, RedirectResponse, HTMLResponse
from sqlmodel import Session, select

from database import engine
from models import Race, Horse, StandardTime
from rating_models import RaceInfo, HorseEntry, PastRun, RatingManual
from templates import templates
from parsing import age_category_from_sex_age, infer_class
from day_data import parse_day_text, guess_running_style, scorable_past_races

router = APIRouter()

# 取り込みの進み具合をメモリに置いておく(アプリを再起動すると消える)
JOBS: dict[str, dict] = {}


def _render(request: Request, **context):
    base = {"request": request, "raw_text": "", "error": "", "errors": [], "results": None}
    base.update(context)
    return templates.TemplateResponse("day_import.html", base)


def _load_standard_times(session) -> dict:
    """基準タイムを1回でまとめて読み込み、条件 → 勝ちタイム(秒) の辞書にする。"""
    table = {}
    for st in session.exec(select(StandardTime)).all():
        if st.winner_time_seconds:
            key = (st.venue, st.surface, st.distance, st.age, st.race_class)
            table.setdefault(key, st.winner_time_seconds)
    return table


def _score_past_races(standard_table: dict, past_races: list[dict], age_category: str) -> dict:
    """scoring.calculate_score_from_past_races と同じ計算を、読み込み済みの基準タイムで行う。"""
    diffs = []
    for pr in past_races:
        key = (pr["venue"], pr["surface"], pr["distance"], age_category,
               infer_class(pr["race_class_text"]))
        standard = standard_table.get(key)
        if standard:
            diffs.append(standard - pr["time_seconds"])
    if not diffs:
        return {"available": False, "score": 5.0, "sample_count": 0}
    avg_diff = sum(diffs) / len(diffs)
    score = max(0.0, min(10.0, round(5.0 + avg_diff * 4.0, 1)))
    return {"available": True, "score": score, "sample_count": len(diffs)}


def _run_import(job_id: str, day: dict, overwrite: bool):
    job = JOBS[job_id]
    try:
        job["message"] = "基準タイムを読み込んでいます"
        with Session(engine) as session:
            standard_table = _load_standard_times(session)

            for r in day["races"]:
                if r["number"] is None or r["distance"] is None:
                    job["done_horses"] += len(r["horses"])
                    continue
                label = f"{r['number']}R {r['name']}"
                job["message"] = f"{label} を登録しています"

                existing = session.exec(
                    select(Race).where(
                        Race.date == day["date"],
                        Race.venue == day["venue"],
                        Race.race_number == r["number"],
                    )
                ).first()

                if existing and not overwrite:
                    job["results"].append({"race_id": existing.id, "label": label,
                                           "status": "登録済みのため飛ばしました", "horses": []})
                    job["done_horses"] += len(r["horses"])
                    job["done_races"] += 1
                    continue

                if existing:
                    race = existing
                    for old in session.exec(select(Horse).where(Horse.race_id == race.id)).all():
                        # レーティング用に保存していた当日情報・過去走・手動の加減点も消す
                        for pr in session.exec(select(PastRun).where(PastRun.horse_id == old.id)).all():
                            session.delete(pr)
                        for model in (HorseEntry, RatingManual):
                            extra = session.get(model, old.id)
                            if extra:
                                session.delete(extra)
                        session.delete(old)
                    race.race_name = r["name"]
                    race.surface = r["surface"]
                    race.distance = r["distance"]
                    status = "上書きしました"
                else:
                    race = Race(
                        race_name=r["name"],
                        date=day["date"],
                        venue=day["venue"],
                        race_number=r["number"],
                        surface=r["surface"],
                        course_type="",
                        distance=r["distance"],
                        weather="",
                        track_condition="",
                    )
                    status = "新しく登録しました"
                session.add(race)
                session.commit()
                session.refresh(race)

                info = session.get(RaceInfo, race.id) or RaceInfo(race_id=race.id)
                info.condition = r["condition"]
                session.add(info)

                horse_rows = []
                for h in r["horses"]:
                    age_category = age_category_from_sex_age(h["sex_age"])
                    usable = scorable_past_races(h["past_races"])
                    score_info = _score_past_races(standard_table, usable, age_category)
                    running_style = guess_running_style(h["past_races"])

                    memo_parts = [p for p in (h["sex_age"], h["jockey"],
                                              f"{h['weight']}kg" if h["weight"] else "") if p]
                    horse = Horse(
                        race_id=race.id,
                        name=h["name"],
                        waku=h["waku"],
                        umaban=h["umaban"],
                        running_style=running_style,
                        memo_tag=" ".join(memo_parts),
                        past_performance_score=score_info["score"],
                        course_aptitude_score=5.0,
                        pace_score=5.0,
                    )
                    session.add(horse)
                    session.flush()   # horse.id を確定させる

                    # レーティング用: 当日の情報と過去走を保存する
                    session.add(HorseEntry(horse_id=horse.id, sex_age=h["sex_age"],
                                           weight=h.get("weight_value"), jockey=h["jockey"]))
                    for idx, pr in enumerate(h["past_races"]):
                        session.add(PastRun(
                            horse_id=horse.id, run_index=idx, date=pr["date"], venue=pr["venue"],
                            class_text=pr["race_class_text"], finish=pr["finish"],
                            field_size=pr["field_size"], surface=pr["surface"] or "",
                            distance=pr["distance"], going=pr["going"], time_str=pr["time"],
                            time_seconds=pr["time_seconds"], corners=pr["corners"],
                            final_3f=pr["final_3f"], jockey=pr.get("jockey", ""), weight=pr.get("weight"),
                        ))
                    horse_rows.append({
                        "umaban": h["umaban"],
                        "name": h["name"],
                        "running_style": running_style,
                        "score": score_info["score"],
                        "sample_count": score_info["sample_count"],
                        "past_count": len(h["past_races"]),
                    })
                    job["done_horses"] += 1

                job["message"] = f"{label} を保存しています"
                session.commit()
                job["done_races"] += 1
                job["results"].append({"race_id": race.id, "label": label,
                                       "status": status, "horses": horse_rows})

        job["message"] = "完了しました"
        job["state"] = "done"
    except Exception as e:  # 途中で失敗しても画面に理由を出す
        job["state"] = "error"
        job["message"] = f"途中でエラーになりました: {e}"
    finally:
        job["finished_at"] = time.time()


@router.get("/day-import")
def day_import_page(request: Request):
    return _render(request)


@router.post("/day-import")
async def day_import(
    request: Request,
    raw_text: str = Form(""),
    overwrite: str = Form(""),
    upload: UploadFile | None = File(None),
):
    text = raw_text
    if upload is not None and upload.filename:
        content = await upload.read()
        text = content.decode("utf-8-sig", errors="replace")

    if not text.strip():
        return _render(request, error="テキストを貼り付けるか、ファイルを選んでください。")

    day = parse_day_text(text)
    if not day["date"] or not day["venue"]:
        return _render(request, raw_text=text, errors=day["errors"],
                       error="1行目付近に「D|日付|競馬場」の行が必要です。")
    if not day["races"]:
        return _render(request, raw_text=text, errors=day["errors"],
                       error="R行(レース)が1つも見つかりませんでした。")

    # 1時間以上前に終わった取り込みの記録は消す
    now = time.time()
    for old_id in [k for k, v in JOBS.items() if v.get("finished_at") and now - v["finished_at"] > 3600]:
        JOBS.pop(old_id, None)

    job_id = uuid.uuid4().hex
    JOBS[job_id] = {
        "state": "running",
        "message": "準備しています",
        "total_horses": sum(len(r["horses"]) for r in day["races"]),
        "done_horses": 0,
        "total_races": len(day["races"]),
        "done_races": 0,
        "results": [],
        "errors": day["errors"],
        "day_label": f"{day['date']} {day['venue']}",
        "finished_at": None,
    }
    threading.Thread(target=_run_import, args=(job_id, day, bool(overwrite)), daemon=True).start()
    return RedirectResponse(f"/day-import/progress/{job_id}", status_code=303)


@router.get("/day-import/progress/{job_id}")
def day_import_progress_page(request: Request, job_id: str):
    job = JOBS.get(job_id)
    if not job:
        return HTMLResponse("この取り込みの記録が見つかりません(アプリを再起動すると消えます)", status_code=404)
    return templates.TemplateResponse("day_import_progress.html", {
        "request": request, "job_id": job_id, "day_label": job["day_label"],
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


@router.get("/day-import/result/{job_id}")
def day_import_result(request: Request, job_id: str):
    job = JOBS.get(job_id)
    if not job:
        return HTMLResponse("この取り込みの記録が見つかりません(アプリを再起動すると消えます)", status_code=404)
    error = job["message"] if job["state"] == "error" else ""
    return _render(request, results=job["results"], errors=job["errors"],
                   day_label=job["day_label"], error=error)