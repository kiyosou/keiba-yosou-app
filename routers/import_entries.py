"""出走表の取り込み(R/H/P 行)と、オッズの更新(O 行)。

画面: /day-import/entries
・レースと出走馬を登録し、過去走(人気つき)をレーティング用に保存する
・O行があれば、登録済みの馬のオッズ・人気・馬体重を更新する
・F行(結果)は読まない(結果は /day-import/results で取り込む)
"""
from datetime import datetime

from fastapi import APIRouter, Request, Form, UploadFile, File
from fastapi.responses import RedirectResponse
from sqlmodel import select, delete

from models import Race, Horse
from rating_models import RaceInfo, HorseEntry, PastRun, RatingManual, HorseLive, PastRunNote, RaceCourse, HorseStable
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


def _run_signature(past_races: list[dict]) -> list[tuple]:
    """過去走が変わったかどうかを比べるための「指紋」(日付・場・着順・時計・人気・クラス)。"""
    return [(p["date"], p["venue"], str(p["finish"]), p["time"] if "time" in p else p.get("time_str", ""),
             p.get("popularity"), p["race_class_text"] if "race_class_text" in p else p.get("class_text", ""))
            for p in past_races]


def _db_signature(runs: list, pops: dict) -> list[tuple]:
    return [(r.date, r.venue, str(r.finish), r.time_str, pops.get(r.run_index), r.class_text) for r in runs]


def _save_past_runs(session, horse_id: int, h: dict):
    """出走馬の当日の情報(性齢・斤量・騎手)と過去走を保存する。"""
    entry = session.get(HorseEntry, horse_id) or HorseEntry(horse_id=horse_id)
    entry.sex_age = h["sex_age"]
    entry.weight = h.get("weight_value")
    entry.jockey = h["jockey"]
    session.add(entry)
    _save_stable(session, horse_id, h)
    for idx, pr in enumerate(h["past_races"]):
        session.add(PastRun(
            horse_id=horse_id, run_index=idx, date=pr["date"], venue=pr["venue"],
            class_text=pr["race_class_text"], finish=pr["finish"],
            field_size=pr["field_size"], surface=pr["surface"] or "",
            distance=pr["distance"], going=pr["going"], time_str=pr["time"],
            time_seconds=pr["time_seconds"], corners=pr["corners"],
            final_3f=pr["final_3f"], jockey=pr.get("jockey", ""), weight=pr.get("weight"),
        ))
        if pr.get("popularity"):
            session.add(PastRunNote(horse_id=horse_id, run_index=idx, popularity=pr["popularity"]))


def _save_stable(session, horse_id: int, h: dict):
    if h.get("stable"):
        row = session.get(HorseStable, horse_id) or HorseStable(horse_id=horse_id)
        row.stable = h["stable"]
        session.add(row)


def _delete_horse_data(session, horse_ids: list[int], whole: bool):
    """過去走(と whole なら馬そのものと当日の情報)をまとめて消す。1頭ずつ消すより速い。"""
    if not horse_ids:
        return
    session.exec(delete(PastRun).where(PastRun.horse_id.in_(horse_ids)))
    session.exec(delete(PastRunNote).where(PastRunNote.horse_id.in_(horse_ids)))
    if whole:
        for model in (HorseEntry, RatingManual, HorseLive, HorseStable):
            session.exec(delete(model).where(model.horse_id.in_(horse_ids)))
        session.exec(delete(Horse).where(Horse.id.in_(horse_ids)))


def _import_day(session, job: dict, group: dict, day: dict, overwrite: bool, standard_table: dict):
    """1日・1競馬場ぶんを登録する。
    すでに登録してあるレースは、overwrite のときだけ「変わった馬だけ」更新する
    (オッズ・人気・馬体重・手動の加減点・結果はそのまま残る)。"""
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

        old_horses = {}
        if existing:
            race = existing
            race.race_name = r["name"]
            race.surface = r["surface"]
            race.distance = r["distance"]
            if r.get("going") and not race.track_condition:
                race.track_condition = r["going"]
            old_horses = {h.name: h for h in session.exec(select(Horse).where(Horse.race_id == race.id)).all()}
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
        session.add(race)
        session.commit()
        session.refresh(race)

        info = session.get(RaceInfo, race.id) or RaceInfo(race_id=race.id)
        info.condition = r["condition"]
        session.add(info)
        if r.get("inout"):
            rc = session.get(RaceCourse, race.id) or RaceCourse(race_id=race.id)
            rc.inout = r["inout"]
            session.add(rc)

        # 登録済みの馬の過去走を、まとめて1回で読んでおく(1頭ずつ読むと遅い)
        old_runs: dict[int, list] = {}
        old_pops: dict[int, dict] = {}
        if old_horses:
            ids = [h.id for h in old_horses.values()]
            for pr in session.exec(select(PastRun).where(PastRun.horse_id.in_(ids)).order_by(PastRun.run_index)).all():
                old_runs.setdefault(pr.horse_id, []).append(pr)
            for n in session.exec(select(PastRunNote).where(PastRunNote.horse_id.in_(ids))).all():
                old_pops.setdefault(n.horse_id, {})[n.run_index] = n.popularity

        counts = {"same": 0, "changed": 0, "added": 0, "removed": 0}
        changed_ids = []
        horse_rows = []
        seen = set()
        for h in r["horses"]:
            age_category = age_category_from_sex_age(h["sex_age"])
            usable = scorable_past_races(h["past_races"])
            score_info = _score_past_races(standard_table, usable, age_category)
            running_style = guess_running_style(h["past_races"])
            memo_parts = [p for p in (h["sex_age"], h["jockey"],
                                      f"{h['weight']}kg" if h["weight"] else "") if p]
            memo = " ".join(memo_parts)
            seen.add(h["name"])

            horse = old_horses.get(h["name"])
            if horse:
                same_runs = _db_signature(old_runs.get(horse.id, []), old_pops.get(horse.id, {})) == _run_signature(h["past_races"])
                same_info = (horse.waku == h["waku"] and horse.umaban == h["umaban"] and horse.memo_tag == memo)
                if same_runs and same_info:
                    _save_stable(session, horse.id, h)
                    counts["same"] += 1
                    job["done_horses"] += 1
                    continue
                horse.waku, horse.umaban, horse.memo_tag = h["waku"], h["umaban"], memo
                horse.running_style = running_style
                horse.past_performance_score = score_info["score"]
                session.add(horse)
                if not same_runs:
                    changed_ids.append(horse.id)
                    pending = (horse.id, h)
                else:
                    pending = None
                    entry = session.get(HorseEntry, horse.id) or HorseEntry(horse_id=horse.id)
                    entry.sex_age, entry.weight, entry.jockey = h["sex_age"], h.get("weight_value"), h["jockey"]
                    session.add(entry)
                    _save_stable(session, horse.id, h)
                counts["changed"] += 1
            else:
                horse = Horse(
                    race_id=race.id,
                    name=h["name"],
                    waku=h["waku"],
                    umaban=h["umaban"],
                    running_style=running_style,
                    memo_tag=memo,
                    past_performance_score=score_info["score"],
                    course_aptitude_score=5.0,
                    pace_score=5.0,
                )
                session.add(horse)
                session.flush()   # horse.id を確定させる
                pending = (horse.id, h)
                counts["added"] += 1

            if pending:
                h["_horse_id"] = pending[0]
            horse_rows.append({
                "umaban": h["umaban"],
                "name": h["name"],
                "running_style": running_style,
                "score": score_info["score"],
                "sample_count": score_info["sample_count"],
                "past_count": len(h["past_races"]),
            })
            job["done_horses"] += 1

        # 過去走が変わった馬は、古い過去走をまとめて消してから入れ直す
        _delete_horse_data(session, changed_ids, whole=False)
        for h in r["horses"]:
            if h.get("_horse_id"):
                _save_past_runs(session, h["_horse_id"], h)

        # 出走表から消えた馬(取消・除外など)は消す
        gone = [old.id for name, old in old_horses.items() if name not in seen]
        _delete_horse_data(session, gone, whole=True)
        counts["removed"] = len(gone)

        job["message"] = f"{day['venue']} {label} を保存しています"
        session.commit()
        job["done_races"] += 1
        if existing:
            parts = [f"変更なし {counts['same']}頭"]
            if counts["changed"]:
                parts.append(f"更新 {counts['changed']}頭")
            if counts["added"]:
                parts.append(f"追加 {counts['added']}頭")
            if counts["removed"]:
                parts.append(f"削除 {counts['removed']}頭")
            status = "変わったところだけ更新しました(" + "・".join(parts) + ")"
        else:
            status = "新しく登録しました"
        group["results"].append({"race_id": race.id, "label": label,
                                 "status": status, "horses": horse_rows})