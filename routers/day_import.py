import threading
import time
import uuid
from datetime import datetime

from fastapi import APIRouter, Request, Form, UploadFile, File
from fastapi.responses import JSONResponse, RedirectResponse, HTMLResponse
from sqlmodel import Session, select

from database import engine
from models import Race, Horse, StandardTime, ActualResult
from rating_models import RaceInfo, HorseEntry, PastRun, RatingManual, HorseLive, PastRunNote
from templates import templates
from parsing import age_category_from_sex_age, infer_class
from day_data import parse_day_text, guess_running_style, scorable_past_races

router = APIRouter()

# 取り込みの進み具合をメモリに置いておく(アプリを再起動すると消える)
JOBS: dict[str, dict] = {}


def _render(request: Request, **context):
    base = {"request": request, "raw_text": "", "error": "", "errors": [], "groups": None}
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


def _run_import(job_id: str, days: list[dict], overwrite: bool):
    job = JOBS[job_id]
    try:
        job["message"] = "基準タイムを読み込んでいます"
        with Session(engine) as session:
            standard_table = _load_standard_times(session)
            for day in days:
                group = {"day_label": f"{day['date']} {day['venue']}", "results": []}
                job["groups"].append(group)
                if day["races"]:
                    _import_day(session, job, group, day, overwrite, standard_table)
                if day["odds"]:
                    _update_odds(session, job, group, day)
                if day["finishes"]:
                    _save_finishes(session, job, group, day)

        job["message"] = "完了しました"
        job["state"] = "done"
    except Exception as e:  # 途中で失敗しても画面に理由を出す
        job["state"] = "error"
        job["message"] = f"途中でエラーになりました: {e}"
    finally:
        job["finished_at"] = time.time()


def _update_odds(session, job: dict, group: dict, day: dict):
    """O行のオッズ・人気・馬体重を、登録済みの馬(日付・競馬場・レース番号・馬番が同じ)に入れる。"""
    job["message"] = f"{day['venue']} のオッズを更新しています"
    races = {r.race_number: r for r in session.exec(
        select(Race).where(Race.date == day["date"], Race.venue == day["venue"])).all()}
    horses = {}
    for race in races.values():
        for h in session.exec(select(Horse).where(Horse.race_id == race.id)).all():
            if h.umaban:
                horses[(race.race_number, h.umaban)] = h
    now = datetime.now().strftime("%m/%d %H:%M")
    updated, missing = 0, []
    for o in day["odds"]:
        h = horses.get((o["race"], o["umaban"]))
        job["done_horses"] += 1
        if not h:
            missing.append(f"{o['race']}R {o['umaban']}番")
            continue
        if o["odds"] is not None:
            h.odds = o["odds"]
            session.add(h)
        live = session.get(HorseLive, h.id) or HorseLive(horse_id=h.id)
        if o["popularity"] is not None:
            live.popularity = o["popularity"]
        if o["body_weight"] is not None:
            live.body_weight = o["body_weight"]
            live.body_weight_diff = o["body_weight_diff"]
        live.updated_at = now
        session.add(live)
        updated += 1
    session.commit()
    status = f"{updated}頭のオッズ・人気を更新しました"
    if missing:
        status += f"(見つからなかった馬 {len(missing)}頭: {'、'.join(missing[:10])}{' など' if len(missing) > 10 else ''}。先に出走表を取り込んでください)"
    group["results"].append({"race_id": None, "label": "オッズ・人気・馬体重", "status": status, "horses": []})


def _save_finishes(session, job: dict, group: dict, day: dict):
    """F行のレース結果を保存する(レースごとに入れ直す)。学習とレーティング画面の着順に使う。"""
    job["message"] = f"{day['venue']} の結果を保存しています"
    races = {r.race_number: r for r in session.exec(
        select(Race).where(Race.date == day["date"], Race.venue == day["venue"])).all()}
    horses = {}
    for race in races.values():
        for h in session.exec(select(Horse).where(Horse.race_id == race.id)).all():
            if h.umaban:
                horses[(race.race_number, h.umaban)] = h
    by_race: dict[int, list] = {}
    for f in day["finishes"]:
        by_race.setdefault(f["race"], []).append(f)
    saved, missing = 0, 0
    for race_no, items in by_race.items():
        race = races.get(race_no)
        if not race:
            missing += len(items)
            job["done_horses"] += len(items)
            continue
        for old in session.exec(select(ActualResult).where(ActualResult.race_id == race.id)).all():
            session.delete(old)
        for f in items:
            job["done_horses"] += 1
            h = horses.get((race_no, f["umaban"]))
            if not h:
                missing += 1
                continue
            finish = int(f["finish"]) if str(f["finish"]).isdigit() else 99   # 中止・除外などは99
            bw = ""
            if f["body_weight"] is not None:
                bw = f"{f['body_weight']}({f['body_weight_diff']:+d})" if f["body_weight_diff"] is not None else str(f["body_weight"])
            session.add(ActualResult(race_id=race.id, horse_name=h.name, finish_position=finish,
                                     time=f["time"], corner_positions=f["corners"],
                                     final_3f=f["final_3f"], weight=bw))
            live = session.get(HorseLive, h.id) or HorseLive(horse_id=h.id)
            if f["popularity"] is not None:
                live.popularity = f["popularity"]
            if f["body_weight"] is not None:
                live.body_weight = f["body_weight"]
                live.body_weight_diff = f["body_weight_diff"]
            session.add(live)
            saved += 1
    session.commit()
    status = f"{len(by_race)}レース・{saved}頭の結果を保存しました"
    if missing:
        status += f"(見つからなかった馬 {missing}頭)"
    group["results"].append({"race_id": None, "label": "レース結果", "status": status, "horses": []})


def _import_day(session, job: dict, group: dict, day: dict, overwrite: bool, standard_table: dict):
    """1日・1競馬場ぶんを登録する。"""
    for r in day["races"]:
        if r["number"] is None or r["distance"] is None:
            job["done_horses"] += len(r["horses"])
            continue
        label = f"{r['number']}R {r['name']}"
        job["message"] = f"{day['venue']} {label} を登録しています"

        existing = session.exec(
            select(Race).where(
                Race.date == day["date"],
                Race.venue == day["venue"],
                Race.race_number == r["number"],
            )
        ).first()

        if existing and not overwrite:
            group["results"].append({"race_id": existing.id, "label": label,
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
                for note in session.exec(select(PastRunNote).where(PastRunNote.horse_id == old.id)).all():
                    session.delete(note)
                for model in (HorseEntry, RatingManual, HorseLive):
                    extra = session.get(model, old.id)
                    if extra:
                        session.delete(extra)
                session.delete(old)
            race.race_name = r["name"]
            race.surface = r["surface"]
            race.distance = r["distance"]
            if r.get("going"):
                race.track_condition = r["going"]
            status = "上書きしました"
        else:
            # その日の同じ馬場(芝/ダート)のレースに馬場状態が入っていれば、それを引き継ぐ
            is_dirt = (r["surface"] or "").startswith("ダ")
            inherited = ""
            for other in session.exec(select(Race).where(Race.date == day["date"],
                                                         Race.venue == day["venue"])).all():
                if other.track_condition and (other.surface or "").startswith("ダ") == is_dirt:
                    inherited = other.track_condition
                    break
            race = Race(
                race_name=r["name"],
                date=day["date"],
                venue=day["venue"],
                race_number=r["number"],
                surface=r["surface"],
                course_type="",
                distance=r["distance"],
                weather="",
                track_condition=r.get("going") or inherited,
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
                if pr.get("popularity"):
                    session.add(PastRunNote(horse_id=horse.id, run_index=idx, popularity=pr["popularity"]))
            horse_rows.append({
                "umaban": h["umaban"],
                "name": h["name"],
                "running_style": running_style,
                "score": score_info["score"],
                "sample_count": score_info["sample_count"],
                "past_count": len(h["past_races"]),
            })
            job["done_horses"] += 1

        job["message"] = f"{day['venue']} {label} を保存しています"
        session.commit()
        job["done_races"] += 1
        group["results"].append({"race_id": race.id, "label": label,
                                 "status": status, "horses": horse_rows})


@router.get("/day-import")
def day_import_page(request: Request):
    return _render(request)


@router.post("/day-import")
async def day_import(
    request: Request,
    raw_text: str = Form(""),
    overwrite: str = Form(""),
    uploads: list[UploadFile] | None = File(None),
):
    # 選んだファイル(いくつでも)と、貼り付けたテキストを全部まとめて読む
    sources = []
    for up in uploads or []:
        if up is not None and up.filename:
            content = await up.read()
            sources.append((up.filename, content.decode("utf-8-sig", errors="replace")))
    if raw_text.strip():
        sources.append(("貼り付けたテキスト", raw_text))

    if not sources:
        return _render(request, error="ファイルを選ぶか、テキストを貼り付けてください。")

    days, errors = [], []
    for name, text in sources:
        for chunk in split_days(text):
            if not chunk.strip():
                continue
            day = parse_day_text(chunk)
            errors += [f"{name}: {e}" for e in day["errors"]]
            if not day["date"] or not day["venue"]:
                errors.append(f"{name}: 「D|日付|競馬場」の行が無いので飛ばしました")
                continue
            if not day["races"] and not day["odds"] and not day["finishes"]:
                errors.append(f"{name}: R行(レース)・O行(オッズ)・F行(結果)のどれも無いので飛ばしました")
                continue
            days.append(day)

    if not days:
        return _render(request, raw_text=raw_text, errors=errors,
                       error="取り込めるデータがありませんでした。")

    # 1時間以上前に終わった取り込みの記録は消す
    now = time.time()
    for old_id in [k for k, v in JOBS.items() if v.get("finished_at") and now - v["finished_at"] > 3600]:
        JOBS.pop(old_id, None)

    job_id = uuid.uuid4().hex
    JOBS[job_id] = {
        "state": "running",
        "message": "準備しています",
        "total_horses": (sum(len(r["horses"]) for d in days for r in d["races"])
                         + sum(len(d["odds"]) + len(d["finishes"]) for d in days)),
        "done_horses": 0,
        "total_races": sum(len(d["races"]) for d in days),
        "done_races": 0,
        "groups": [],
        "errors": errors,
        "day_label": "、".join(f"{d['date']} {d['venue']}" for d in days),
        "finished_at": None,
    }
    threading.Thread(target=_run_import, args=(job_id, days, bool(overwrite)), daemon=True).start()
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
    return _render(request, groups=job["groups"], errors=job["errors"],
                   day_label=job["day_label"], error=error)