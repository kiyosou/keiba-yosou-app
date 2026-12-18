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


def style_from_corners(corners: str, field_size=None) -> str:
    """その走りで実際に走った脚質。1角(最初のコーナー)で先頭 = 逃げ。
    ほかは4角の位置 ÷ 頭数で、1/3 まで 先行 / 2/3 まで 差し / その後ろ 追込(頭数が分からなければ 6・11番手で分ける)。"""
    import re
    nums = [int(x) for x in re.findall(r"\d+", corners or "")]
    if not nums:
        return ""
    if nums[0] == 1:
        return "逃げ"
    m = re.match(r"\s*(\d+)", str(field_size or ""))
    n = int(m.group(1)) if m else 0
    last = nums[-1]
    if n:
        x = last / n
        return "先行" if x <= 1 / 3 else "差し" if x <= 2 / 3 else "追込"
    return "先行" if last <= 6 else "差し" if last <= 11 else "追込"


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
        values["style"] = style_from_corners(values["corners"], values.get("field_size"))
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
    values["style"] = style_from_corners(values["corners"], values.get("field_size"))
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
        values["style"] = style_from_corners(values["corners"], values.get("field_size"))
        rec = seen.get((name, p.date))
        if rec:
            _fill_missing(rec, values)
            continue
        rec = RunRecord(horse_name=name, date=p.date, source="出走表", **values)
        seen[(name, p.date)] = rec
    session.add_all(list(seen.values()))
    session.commit()
    return len(seen)


def backfill_from_results(session) -> int:
    """結果(ActualResult)はあるのに、走りの記録(RunRecord)が無い走りを足す。足した数を返す。
    走りの記録ができる前に取り込んだ結果は、記録に入っていない(新馬戦だけ走った馬などは過去走なしに見える)。"""
    import re
    from collections import Counter
    from models import ActualResult, Race
    from rating_models import RaceInfo, HorseEntry, HorseLive

    have = set(session.exec(select(RunRecord.horse_name, RunRecord.date)).all())
    rows = session.exec(select(ActualResult.race_id, ActualResult.horse_name, ActualResult.finish_position,
                               ActualResult.time, ActualResult.corner_positions, ActualResult.final_3f)).all()
    field = Counter(r[0] for r in rows)
    race_ids = list(field)
    races = {r.id: r for r in session.exec(select(Race).where(Race.id.in_(race_ids))).all()} if race_ids else {}
    todo = [r for r in rows if r[0] in races and (r[1], races[r[0]].date) not in have and r[2] and r[2] < 90]
    if not todo:
        return 0
    ids = list({r[0] for r in todo})
    horse_id = {(h.race_id, h.name): h.id for h in session.exec(select(Horse).where(Horse.race_id.in_(ids))).all()}
    hids = list(horse_id.values()) or [-1]
    entries = {e.horse_id: e for e in session.exec(select(HorseEntry).where(HorseEntry.horse_id.in_(hids))).all()}
    pops = {l.horse_id: l.popularity for l in session.exec(select(HorseLive).where(HorseLive.horse_id.in_(hids))).all()}
    infos = {i.race_id: i.condition for i in session.exec(select(RaceInfo).where(RaceInfo.race_id.in_(ids))).all()}

    def secs(text):
        m = re.match(r"(?:(\d+):)?(\d+)\.(\d)", text or "")
        return int(m.group(1) or 0) * 60 + int(m.group(2)) + int(m.group(3)) / 10 if m else 0.0

    added = 0
    for rid, name, finish, time_str, corners, f3 in todo:
        race = races[rid]
        if (name, race.date) in have:
            continue
        hid = horse_id.get((rid, name))
        e = entries.get(hid)
        surface = "ダート" if (race.surface or "").startswith("ダ") else ("芝" if race.surface else "")
        session.add(RunRecord(
            horse_name=name, date=race.date, venue=race.venue, class_text=infos.get(rid) or race.race_name,
            finish=str(finish), field_size=str(field[rid]), surface=surface, distance=race.distance,
            going=race.track_condition or "", time_str=time_str or "", time_seconds=secs(time_str),
            corners=corners or "", final_3f=f3 or "", jockey=e.jockey if e else "", weight=e.weight if e else None,
            popularity=pops.get(hid), source="結果", style=style_from_corners(corners, field[rid])))
        have.add((name, race.date))
        added += 1
        if added % 500 == 0:
            session.commit()
    session.commit()
    return added
