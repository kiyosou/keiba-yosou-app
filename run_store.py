"""馬の台帳(HorseMaster)と走りの記録(RunRecord)の読み書き。

・同じ馬がまた出走しても、馬の台帳は1行のまま
・過去走は「馬名 + 日付」で1行。出走表を取り込むときは、まだ無い走りだけ追加する
・結果を取り込むと、そのレースの走りも記録に足す(次に出走したとき、前走として使われる)
・レーティングでは「そのレースより前の日付の走り」を新しい順に使う
"""
from datetime import datetime

from sqlmodel import select

from rating_models import HorseMaster, RunRecord, PastRun, PastRunNote
from models import Horse


def existing_runs(session, names: list[str]) -> dict:
    """{(馬名, 日付): RunRecord} を、まとめて1回で読む。"""
    names = [n for n in set(names) if n]
    if not names:
        return {}
    return {(r.horse_name, r.date): r
            for r in session.exec(select(RunRecord).where(RunRecord.horse_name.in_(names))).all()}


def style_from_corners(corners: str) -> str:
    """通過順(例 "3-3-2-1")の最後のコーナーの位置から、その走りの脚質。分からなければ空。"""
    import re
    from parsing import infer_running_style
    nums = re.findall(r"\d+", corners or "")
    return infer_running_style(int(nums[-1])) if nums else ""


def _fill_missing(rec: RunRecord, values: dict) -> bool:
    """すでにある記録で、空の項目だけ埋める(人気や通過順が後から分かったとき用)。"""
    changed = False
    for key, value in values.items():
        if value in (None, "", 0, 0.0):
            continue
        if getattr(rec, key) in (None, "", 0, 0.0):
            setattr(rec, key, value)
            changed = True
    return changed


def upsert_runs(session, name: str, past_races: list[dict], known: dict) -> int:
    """出走表の過去走(day_data の past_races)を記録に入れる。新しく足した数を返す。
    known は existing_runs() の結果(足した分もここに追加していく)。"""
    added = 0
    for pr in past_races:
        if not pr.get("date"):
            continue
        values = {
            "venue": pr.get("venue", ""), "class_text": pr.get("race_class_text", ""),
            "finish": str(pr.get("finish", "")), "field_size": str(pr.get("field_size", "")),
            "surface": pr.get("surface") or "", "distance": pr.get("distance"),
            "going": pr.get("going", ""), "time_str": pr.get("time", ""),
            "time_seconds": pr.get("time_seconds") or 0.0, "corners": pr.get("corners", ""),
            "final_3f": pr.get("final_3f", ""), "jockey": pr.get("jockey", ""),
            "weight": pr.get("weight"), "popularity": pr.get("popularity"),
        }
        values["style"] = style_from_corners(values["corners"])
        rec = known.get((name, pr["date"]))
        if rec:
            if _fill_missing(rec, values):
                session.add(rec)
            continue
        rec = RunRecord(horse_name=name, date=pr["date"], source="出走表", **values)
        session.add(rec)
        known[(name, pr["date"])] = rec
        added += 1
    return added


def load_masters(session, names: list[str]) -> dict:
    """{馬名: HorseMaster} を、まとめて1回で読む。"""
    names = [n for n in set(names) if n]
    if not names:
        return {}
    return {m.name: m for m in session.exec(select(HorseMaster).where(HorseMaster.name.in_(names))).all()}


def save_master(session, name: str, stable: str = "", sex_age: str = "", masters: dict | None = None):
    """馬の台帳を保存する。変わったところが無ければ何もしない(書き込みを減らす)。
    masters は load_masters() の結果(渡すと1頭ずつ読みに行かない)。"""
    m = masters.get(name) if masters is not None else session.get(HorseMaster, name)
    if m is None:
        m = HorseMaster(name=name)
        if masters is not None:
            masters[name] = m
    elif (not stable or m.stable == stable) and (not sex_age or m.sex_age == sex_age):
        return
    if stable:
        m.stable = stable
    if sex_age:
        m.sex_age = sex_age
    m.updated_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    session.add(m)


def record_result(session, race, horse_name: str, finish: str, field_size: int, time_str: str,
                  time_seconds: float, corners: str, final_3f: str, popularity, jockey: str,
                  weight, class_text: str, known: dict):
    """取り込んだ結果を、その馬の走りの記録として足す(すでにあれば空の項目だけ埋める)。"""
    surface = "ダート" if (race.surface or "").startswith("ダ") else ("芝" if race.surface else "")
    values = {
        "venue": race.venue, "class_text": class_text, "finish": str(finish),
        "field_size": str(field_size), "surface": surface, "distance": race.distance,
        "going": race.track_condition or "", "time_str": time_str, "time_seconds": time_seconds or 0.0,
        "corners": corners, "final_3f": final_3f, "jockey": jockey, "weight": weight,
        "popularity": popularity,
    }
    values["style"] = style_from_corners(values["corners"])
    rec = known.get((horse_name, race.date))
    if rec:
        if _fill_missing(rec, values):
            session.add(rec)
        return
    rec = RunRecord(horse_name=horse_name, date=race.date, source="結果", **values)
    session.add(rec)
    known[(horse_name, race.date)] = rec


def runs_before(session, names: list[str], before_date: str, limit: int = 8) -> dict:
    """{馬名: [走りの dict(新しい順)]}。before_date より前の走りだけ(その日のレース自体は入れない)。"""
    names = [n for n in set(names) if n]
    result: dict[str, list] = {n: [] for n in names}
    if not names:
        return result
    rows = session.exec(select(RunRecord).where(RunRecord.horse_name.in_(names), RunRecord.date < before_date)
                        .order_by(RunRecord.date.desc())).all()
    for r in rows:
        lst = result[r.horse_name]
        if len(lst) < limit:
            lst.append({"date": r.date, "venue": r.venue, "class_text": r.class_text, "finish": r.finish,
                        "field_size": r.field_size, "surface": r.surface, "distance": r.distance,
                        "going": r.going, "time_str": r.time_str, "time_seconds": r.time_seconds,
                        "corners": r.corners, "final_3f": r.final_3f, "jockey": r.jockey,
                        "weight": r.weight, "popularity": r.popularity})
    return result


def migrate_past_runs(session) -> int:
    """前の仕組み(レースごとに過去走をコピーしていた PastRun)から、台帳に移す。
    台帳がまだ空のときだけ動く。移した走りの数を返す。"""
    if session.exec(select(RunRecord.id).limit(1)).first() is not None:
        return 0
    names = {h.id: h.name for h in session.exec(select(Horse)).all()}
    pops = {(n.horse_id, n.run_index): n.popularity for n in session.exec(select(PastRunNote)).all()}
    seen = {}
    for p in session.exec(select(PastRun)).all():
        name = names.get(p.horse_id)
        if not name or not p.date:
            continue
        values = {"venue": p.venue, "class_text": p.class_text, "finish": p.finish, "field_size": p.field_size,
                  "surface": p.surface, "distance": p.distance, "going": p.going, "time_str": p.time_str,
                  "time_seconds": p.time_seconds, "corners": p.corners, "final_3f": p.final_3f,
                  "jockey": p.jockey, "weight": p.weight, "popularity": pops.get((p.horse_id, p.run_index))}
        values["style"] = style_from_corners(values["corners"])
        rec = seen.get((name, p.date))
        if rec:
            _fill_missing(rec, values)
            continue
        rec = RunRecord(horse_name=name, date=p.date, source="出走表", **values)
        seen[(name, p.date)] = rec
    session.add_all(list(seen.values()))
    session.commit()
    return len(seen)
