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
from rating_models import RaceInfo, HorseEntry, PastRun, RatingManual, HorseLive, PastRunNote, RaceCourse, HorseStable, RaceTime
from run_store import existing_runs, upsert_runs, save_master, load_masters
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
    # 出走表(R/H行)を先に全部入れてから、オッズ(O行)を入れる。
    # 出走表とオッズのファイルを一緒に選んだとき、選んだ順番に関係なく「馬が見つからない」にならないようにするため。
    groups = {}
    def group_of(day):
        key = (day["date"], day["venue"])
        if key not in groups:
            groups[key] = {"day_label": f"{day['date']} {day['venue']}", "results": []}
            job["groups"].append(groups[key])
        return groups[key]
    for day in days:
        if job.get("cancel"):
            return
        if day["races"]:
            _import_day(session, job, group_of(day), day, overwrite, standard_table)
    for day in days:
        if job.get("cancel"):
            return
        if day["odds"]:
            _update_odds(session, job, group_of(day), day)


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
    """O行のオッズ・人気・馬体重を、登録済みの馬(日付・競馬場・レース番号・馬番が同じ)に入れる。
    1頭ずつ書き込むとデータベースとのやり取りが何百回にもなって遅いので、1日分をまとめて1回で書き込む。"""
    from sqlalchemy import text
    job["message"] = f"{day['date']} {day['venue']} のオッズを更新しています"
    races = {r.race_number: r for r in session.exec(
        select(Race).where(Race.date == day["date"], Race.venue == day["venue"])).all()}
    by_id = {r.id: r for r in races.values()}
    horses = {}
    for h in session.exec(select(Horse).where(Horse.race_id.in_(list(by_id) or [-1]))).all():
        if h.umaban:
            horses[(by_id[h.race_id].race_number, h.umaban)] = h
    lives = {l.horse_id: l for l in session.exec(
        select(HorseLive).where(HorseLive.horse_id.in_([h.id for h in horses.values()] or [-1]))).all()}
    now = datetime.now().strftime("%m/%d %H:%M")
    updated, missing = 0, []
    odds_rows, live_rows, new_lives = [], [], []
    for o in day["odds"]:
        h = horses.get((o["race"], o["umaban"]))
        job["done_horses"] += 1
        if not h:
            missing.append(f"{o['race']}R {o['umaban']}番")
            continue
        if o["odds"] is not None:
            odds_rows.append((h.id, float(o["odds"])))
        if h.id in lives:
            live_rows.append((h.id, o["popularity"], o["body_weight"], o["body_weight_diff"]))
        else:
            live = HorseLive(horse_id=h.id, popularity=o["popularity"], body_weight=o["body_weight"],
                             body_weight_diff=o["body_weight_diff"] if o["body_weight"] is not None else None,
                             updated_at=now)
            lives[h.id] = live
            new_lives.append(live)
        updated += 1

    def num(v):        # SQLに入れる数(数字だけなので安全)。空は NULL
        return "NULL" if v is None else str(int(v)) if isinstance(v, int) else repr(float(v))

    if session.get_bind().dialect.name == "postgresql":
        # まとめて1回で書き込む(UPDATE ... FROM (VALUES ...))
        if odds_rows:
            values = ",".join(f"({hid},{num(od)})" for hid, od in odds_rows)
            session.execute(text(f"UPDATE horse SET odds = v.odds FROM (VALUES {values}) AS v(id, odds) "
                              f"WHERE horse.id = v.id"))
        if live_rows:
            values = ",".join(f"({hid},{num(p)}::integer,{num(bw)}::integer,{num(bd)}::integer)" for hid, p, bw, bd in live_rows)
            session.execute(text(
                "UPDATE horselive SET popularity = COALESCE(v.pop, horselive.popularity), "
                "body_weight = COALESCE(v.bw, horselive.body_weight), "
                "body_weight_diff = CASE WHEN v.bw IS NULL THEN horselive.body_weight_diff ELSE v.bd END, "
                f"updated_at = :now FROM (VALUES {values}) AS v(id, pop, bw, bd) WHERE horselive.horse_id = v.id"),
                params={"now": now})
    else:
        # SQLite など(手元で試すとき)は1件ずつ
        hs = {h.id: h for h in horses.values()}
        for hid, od in odds_rows:
            hs[hid].odds = od
            session.add(hs[hid])
        for hid, p, bw, bd in live_rows:
            live = lives[hid]
            if p is not None:
                live.popularity = p
            if bw is not None:
                live.body_weight, live.body_weight_diff = bw, bd
            live.updated_at = now
            session.add(live)
    session.add_all(new_lives)       # 新しい行はまとめて INSERT される
    session.commit()
    status = f"{updated}頭のオッズ・人気を更新しました"
    if missing:
        status += f"(見つからなかった馬 {len(missing)}頭: {'、'.join(missing[:10])}{' など' if len(missing) > 10 else ''}。先に出走表を取り込んでください)"
    group["results"].append({"race_id": None, "label": "オッズ・人気・馬体重", "status": status, "horses": []})


def _save_entry(session, horse_id: int, h: dict, cache: dict):
    """出走馬の当日の情報(性齢・斤量・騎手・所属)を保存する。過去走は台帳(RunRecord)に入れる。
    cache は _preload_day() で読んだもの。変わっていなければ書き込まない。"""
    entry = cache["entries"].get(horse_id)
    new = (h["sex_age"], h.get("weight_value"), h["jockey"])
    if entry is None or (entry.sex_age, entry.weight, entry.jockey) != new:
        entry = entry or HorseEntry(horse_id=horse_id)
        entry.sex_age, entry.weight, entry.jockey = new
        session.add(entry)
        cache["entries"][horse_id] = entry
    _save_stable(session, horse_id, h, cache)


def _save_stable(session, horse_id: int, h: dict, cache: dict):
    if h.get("stable"):
        row = cache["stables"].get(horse_id)
        if row is not None and row.stable == h["stable"]:
            return
        row = row or HorseStable(horse_id=horse_id)
        row.stable = h["stable"]
        session.add(row)
        cache["stables"][horse_id] = row


def _preload_day(session, day: dict) -> dict:
    """1日・1競馬場ぶんで使うデータを、テーブルごとに1回でまとめて読む。
    (データベースが遠いので、1頭ずつ・1レースずつ読むと、その回数ぶん待たされる)"""
    races = {r.race_number: r for r in session.exec(
        select(Race).where(Race.date == day["date"], Race.venue == day["venue"])).all()}
    ids = [r.id for r in races.values()] or [-1]
    horses: dict[int, list] = {}
    for h in session.exec(select(Horse).where(Horse.race_id.in_(ids))).all():
        horses.setdefault(h.race_id, []).append(h)
    hids = [h.id for lst in horses.values() for h in lst] or [-1]
    names = [h["name"] for r in day["races"] for h in r["horses"]]
    return {
        "races": races,
        "horses": horses,
        "infos": {i.race_id: i for i in session.exec(select(RaceInfo).where(RaceInfo.race_id.in_(ids))).all()},
        "courses": {c.race_id: c for c in session.exec(select(RaceCourse).where(RaceCourse.race_id.in_(ids))).all()},
        "times": {t.race_id: t for t in session.exec(select(RaceTime).where(RaceTime.race_id.in_(ids))).all()},
        "entries": {e.horse_id: e for e in session.exec(select(HorseEntry).where(HorseEntry.horse_id.in_(hids))).all()},
        "stables": {x.horse_id: x for x in session.exec(select(HorseStable).where(HorseStable.horse_id.in_(hids))).all()},
        "masters": load_masters(session, names),
        "known": existing_runs(session, names),
    }


def _delete_horse_data(session, horse_ids: list[int], whole: bool):
    """前の仕組みの過去走のコピー(と whole なら馬そのものと当日の情報)をまとめて消す。
    走りの記録(RunRecord)は馬名で持っているので消さない。"""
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
    cache = _preload_day(session, day)
    for r in day["races"]:
        if r["number"] is None or r["distance"] is None:
            job["done_horses"] += len(r["horses"])
            continue
        label = f"{r['number']}R {r['name']}"
        job["message"] = f"{day['venue']} {label} を登録しています"

        existing = cache["races"].get(r["number"])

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
            old_horses = {h.name: h for h in cache["horses"].get(race.id, [])}
        else:
            # その日の同じ馬場(芝/ダート)のレースに馬場状態が入っていれば、それを引き継ぐ
            is_dirt = (r["surface"] or "").startswith("ダ")
            inherited = ""
            for other in cache["races"].values():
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
        if race.id is None:
            session.flush()       # 新しいレースの id を決める
            cache["races"][r["number"]] = race

        info = cache["infos"].get(race.id)
        if info is None or info.condition != r["condition"]:
            info = info or RaceInfo(race_id=race.id)
            info.condition = r["condition"]
            session.add(info)
        if r.get("inout"):
            rc = cache["courses"].get(race.id)
            if rc is None or rc.inout != r["inout"]:
                rc = rc or RaceCourse(race_id=race.id)
                rc.inout = r["inout"]
                session.add(rc)

        if r.get("post_time"):
            rt = cache["times"].get(race.id)
            if rt is None or rt.post_time != r["post_time"]:
                rt = rt or RaceTime(race_id=race.id)
                rt.post_time = r["post_time"]
                session.add(rt)
                cache["times"][race.id] = rt

        known = cache["known"]      # 走りの記録(この日の馬の分をまとめて読んである)

        counts = {"same": 0, "changed": 0, "added": 0, "removed": 0, "new_runs": 0}
        horse_rows = []
        pending = []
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

            # 馬の台帳と走りの記録(まだ無い走りだけ足す)
            save_master(session, h["name"], h.get("stable", ""), h["sex_age"], cache["masters"])
            new_runs = upsert_runs(session, h["name"], h["past_races"], known)
            counts["new_runs"] += new_runs

            horse = old_horses.get(h["name"])
            if horse:
                same_info = (horse.waku == h["waku"] and horse.umaban == h["umaban"] and horse.memo_tag == memo)
                if same_info and new_runs == 0:
                    _save_entry(session, horse.id, h, cache)
                    counts["same"] += 1
                    job["done_horses"] += 1
                    continue
                horse.waku, horse.umaban, horse.memo_tag = h["waku"], h["umaban"], memo
                horse.running_style = running_style
                horse.past_performance_score = score_info["score"]
                session.add(horse)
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
                counts["added"] += 1
            if horse.id is None:
                pending.append((horse, h))      # id はあとでまとめて決める
            else:
                _save_entry(session, horse.id, h, cache)

            horse_rows.append({
                "umaban": h["umaban"],
                "name": h["name"],
                "running_style": running_style,
                "score": score_info["score"],
                "sample_count": score_info["sample_count"],
                "past_count": len(h["past_races"]),
            })
            job["done_horses"] += 1

        if pending:
            session.flush()                     # 新しい馬をまとめて書き込んで id を決める
            for horse, h in pending:
                _save_entry(session, horse.id, h, cache)

        # 出走表から消えた馬(取消・除外など)は消す
        gone = [old.id for name, old in old_horses.items() if name not in seen]
        _delete_horse_data(session, gone, whole=True)
        counts["removed"] = len(gone)

        job["message"] = f"{day['venue']} {label} を保存しています"
        session.commit()
        job["done_races"] += 1
        if existing:
            parts = [f"変更なし {counts['same']}頭"]
            if counts["new_runs"]:
                parts.append(f"新しい走り {counts['new_runs']}件")
            if counts["changed"]:
                parts.append(f"更新 {counts['changed']}頭")
            if counts["added"]:
                parts.append(f"追加 {counts['added']}頭")
            if counts["removed"]:
                parts.append(f"削除 {counts['removed']}頭")
            status = "変わったところだけ更新しました(" + "・".join(parts) + ")"
        else:
            status = f"新しく登録しました(走りの記録に新しく {counts['new_runs']}件)"
        group["results"].append({"race_id": race.id, "label": label,
                                 "status": status, "horses": horse_rows})
