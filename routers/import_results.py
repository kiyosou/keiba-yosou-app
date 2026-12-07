"""レース結果の取り込み(F 行)。

画面: /day-import/results
・登録済みのレース(日付・競馬場・レース番号が同じ)の各馬に、着順・タイム・人気・馬体重を入れる
・W 行があれば払戻金も入れる(結果一覧の回収率に使う)
・学習とレーティング画面の「着順」に使う
・R/H/P/O 行は読まない(出走表は /day-import/entries で先に取り込んでおく)
"""
from fastapi import APIRouter, Request, Form, UploadFile, File
from fastapi.responses import RedirectResponse
from sqlmodel import select

import re

from models import Race, Horse, ActualResult
from rating_models import HorseLive, RaceInfo, HorseEntry, Payout
from run_store import existing_runs, record_result

from templates import templates
from import_common import read_sources, parse_sources, start_job

router = APIRouter()

def _time_seconds(text: str) -> float:
    m = re.match(r"(?:(\d+):)?(\d+)\.(\d)", text or "")
    if not m:
        return 0.0
    return int(m.group(1) or 0) * 60 + int(m.group(2)) + int(m.group(3)) / 10


def _render(request: Request, **context):
    base = {"request": request, "raw_text": "", "error": "", "errors": [], "groups": None}
    base.update(context)
    return templates.TemplateResponse("import_results.html", base)


@router.get("/day-import/results")
def results_page(request: Request):
    return _render(request)


@router.post("/day-import/results")
async def results_import(request: Request, raw_text: str = Form(""),
                         uploads: list[UploadFile] | None = File(None)):
    sources = await read_sources(uploads, raw_text)
    if not sources:
        return _render(request, error="ファイルを選ぶか、テキストを貼り付けてください。")
    days, errors = parse_sources(sources)
    use = [d for d in days if d["finishes"] or d["payouts"]]
    for d in days:
        if not d["finishes"] and not d["payouts"]:
            errors.append(f"{d['source']}({d['date']} {d['venue']}): 結果(F行)も払戻金(W行)も無いので飛ばしました")
    if not use:
        return _render(request, raw_text=raw_text, errors=errors, error="取り込める結果がありませんでした。")
    total_horses = sum(len(d["finishes"]) for d in use)
    total_races = len({(d["date"], d["venue"], f["race"]) for d in use for f in d["finishes"]}) \
        or len({(d["date"], d["venue"], w["race"]) for d in use for w in d["payouts"]})
    job_id = start_job("results", use, errors, total_horses, total_races, run_results)
    return RedirectResponse(f"/day-import/progress/{job_id}", status_code=303)


def run_results(job: dict, session, days: list[dict]):
    for day in days:
        group = {"day_label": f"{day['date']} {day['venue']}", "results": []}
        job["groups"].append(group)
        if day["finishes"]:
            _save_finishes(session, job, group, day)
        if day["payouts"]:
            _save_payouts(session, group, day)


def _save_payouts(session, group: dict, day: dict):
    """W行の払戻金を保存する(レースごとに入れ直す)。"""
    races = {r.race_number: r for r in session.exec(
        select(Race).where(Race.date == day["date"], Race.venue == day["venue"])).all()}
    by_race: dict[int, list] = {}
    for w in day["payouts"]:
        by_race.setdefault(w["race"], []).append(w)
    saved, missing = 0, 0
    for race_no, items in by_race.items():
        race = races.get(race_no)
        if not race:
            missing += 1
            continue
        for old in session.exec(select(Payout).where(Payout.race_id == race.id)).all():
            session.delete(old)
        for w in items:
            session.add(Payout(race_id=race.id, kind=w["kind"], combo=w["combo"],
                               amount=w["amount"], popularity=w["popularity"]))
        saved += 1
    session.commit()
    status = f"{saved}レースの払戻金を保存しました"
    if missing:
        status += f"(登録されていないレース {missing}つは飛ばしました)"
    group["results"].append({"race_id": None, "label": "払戻金", "status": status, "horses": []})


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
    # 走りの記録(台帳)に足すための情報を、まとめて読んでおく
    infos = {i.race_id: i.condition for i in session.exec(
        select(RaceInfo).where(RaceInfo.race_id.in_([r.id for r in races.values()] or [-1]))).all()}
    entries = {e.horse_id: e for e in session.exec(
        select(HorseEntry).where(HorseEntry.horse_id.in_([h.id for h in horses.values()] or [-1]))).all()}
    known = existing_runs(session, [h.name for h in horses.values()])
    by_race: dict[int, list] = {}
    for f in day["finishes"]:
        by_race.setdefault(f["race"], []).append(f)
    saved, missing, found = 0, 0, 0
    for race_no, items in by_race.items():
        job["done_races"] += 1
        race = races.get(race_no)
        if not race:
            missing += len(items)
            job["done_horses"] += len(items)
            continue
        found += 1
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
            e = entries.get(h.id)
            record_result(session, race, h.name, f["finish"], len(items), f["time"], _time_seconds(f["time"]),
                          f["corners"], f["final_3f"], f["popularity"], e.jockey if e else "",
                          e.weight if e else None, infos.get(race.id) or race.race_name, known)
            saved += 1
    session.commit()
    status = f"{found}レース・{saved}頭の結果を保存しました"
    if missing:
        status += f"(見つからなかった馬 {missing}頭。そのレースの出走表を先に「出走表の取り込み」で入れてください)"
    group["results"].append({"race_id": None, "label": "レース結果", "status": status, "horses": []})
