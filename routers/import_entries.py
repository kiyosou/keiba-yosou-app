"""出走表の取り込み(R/H/P 行)と、オッズの更新(O 行)。

画面: /day-import/entries
・レースと出走馬を登録し、過去走(人気つき)をレーティング用に保存する
・O行があれば、登録済みの馬のオッズ・人気・馬体重を更新する
・F行(結果)は読まない(結果は /day-import/results で取り込む)
"""
from datetime import datetime

from fastapi import APIRouter, Request, Form, UploadFile, File
from fastapi.responses import RedirectResponse
from sqlmodel import select

from models import Race, Horse
from rating_models import RaceInfo, HorseEntry, PastRun, RatingManual, HorseLive, PastRunNote
from templates import templates
from parsing import age_category_from_sex_age, infer_class
from day_data import guess_running_style, scorable_past_races
from import_common import load_standard_times, read_sources, parse_sources, start_job

router = APIRouter()


def _render(request: Request, **context):
    base = {"request": request, "raw_text": "", "error": "", "errors": [], "groups": None}
    base.update(context)
    return templates.TemplateResponse("import_entries.html", base)


@router.get("/day-import/entries")
def entries_page(request: Request):
    return _render(request)


@router.post("/day-import/entries")
async def entries_import(request: Request, raw_text: str = Form(""), overwrite: str = Form(""),
                         uploads: list[UploadFile] | None = File(None)):
    sources = await read_sources(uploads, raw_text)
    if not sources:
        return _render(request, error="ファイルを選ぶか、テキストを貼り付けてください。")
    days, errors = parse_sources(sources)
    use = []
    for d in days:
        if d["finishes"]:
            errors.append(f"{d['source']}: 結果(F行)は読み飛ばしました。結果は「結果の取り込み」で入れてください")
        if d["races"] or d["odds"]:
            use.append(d)
        elif not d["finishes"]:
            errors.append(f"{d['source']}: R行(レース)もO行(オッズ)も無いので飛ばしました")
    if not use:
        return _render(request, raw_text=raw_text, errors=errors, error="取り込める出走表・オッズがありませんでした。")
    total_horses = sum(len(r["horses"]) for d in use for r in d["races"]) + sum(len(d["odds"]) for d in use)
    total_races = sum(len(d["races"]) for d in use)
    job_id = start_job("entries", use, errors, total_horses, total_races, run_entries, bool(overwrite))
    return RedirectResponse(f"/day-import/progress/{job_id}", status_code=303)


def run_entries(job: dict, session, days: list[dict], overwrite: bool):
    job["message"] = "基準タイムを読み込んでいます"
    standard_table = load_standard_times(session)
    for day in days:
        group = {"day_label": f"{day['date']} {day['venue']}", "results": []}
        job["groups"].append(group)
        if day["races"]:
            _import_day(session, job, group, day, overwrite, standard_table)
        if day["odds"]:
            _update_odds(session, job, group, day)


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