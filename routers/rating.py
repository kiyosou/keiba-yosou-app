import copy
import json
import re
from datetime import datetime

from fastapi import APIRouter, Request, Form
from fastapi.responses import RedirectResponse, HTMLResponse
from sqlmodel import Session, select
from sqlalchemy import or_

from database import engine
from models import Race, Horse, StandardTime, ActualResult, RaceResult
from rating_models import (RaceInfo, HorseEntry, PastRun, RatingSetting, RatingManual, LearnRun, HorseLive,
                           PastRunNote, RunVerdict, RaceCourse, HorseStable, DayBias)
from templates import templates
import rating as R
import learning as L
from run_store import runs_before
import app_cache

router = APIRouter()

GOING_CHOICES = ["", "良", "稍重", "重", "不良"]
SUGGEST_LIMIT = 10   # おすすめの点数の上限(±点)
MIN_RULE_SAMPLES = 10   # 学習データで当てはまった馬がこれより少ないルールは、おすすめを出さない


# ---------------------------------------------------------------------------
# 共通
# ---------------------------------------------------------------------------
# 能力値の計算を「直近5走の重み付き平均+大敗の減点」に変えたときに、時計の換算も一緒に変えた。
# 古い初期値のまま使っている場合だけ、新しい初期値に置き換える(自分で変えた値はそのまま)。
OLD_DEFAULTS = {"time_coef": (15.0, 8.0), "time_clip": (25.0, 15.0)}


def ensure_settings(session) -> dict:
    """設定が無ければ初期値で作り、{キー: 設定} を返す(少しの間キャッシュする)。"""
    return copy.deepcopy(app_cache.get("settings", lambda: _ensure_settings_db(session)))


def _ensure_settings_db(session) -> dict:
    rows = {r.key: r for r in session.exec(select(RatingSetting)).all()}
    added = False
    if rows and "recent_weights" not in rows:
        for key, (old, new) in OLD_DEFAULTS.items():
            row = rows.get(key)
            if row and float(row.value) == old:
                row.value = new
                session.add(row)
                added = True
    for i, (key, label, kind, value, text, note) in enumerate(R.DEFAULT_SETTINGS):
        if key not in rows:
            session.add(RatingSetting(key=key, label=label, kind=kind, value=float(value),
                                      text=text, enabled=True, sort=i, note=note))
            added = True
    if added:
        session.commit()
        rows = {r.key: r for r in session.exec(select(RatingSetting)).all()}
    return R.settings_to_dict(rows.values())


def load_standard_table(session) -> dict:
    return app_cache.get("standard", lambda: _load_standard_table_db(session))


def _load_standard_table_db(session) -> dict:
    table = {}
    for st in session.exec(select(StandardTime)).all():
        if st.winner_time_seconds:
            table.setdefault((st.venue, st.surface, st.distance, st.age, st.race_class), st.winner_time_seconds)
    return table


def run_to_dict(r: PastRun, popularity=None, verdict: str = "") -> dict:
    return {"date": r.date, "venue": r.venue, "class_text": r.class_text, "finish": r.finish,
            "field_size": r.field_size, "surface": r.surface, "distance": r.distance, "going": r.going,
            "time_str": r.time_str, "time_seconds": r.time_seconds, "corners": r.corners,
            "final_3f": r.final_3f, "jockey": r.jockey, "weight": r.weight,
            "popularity": popularity, "verdict": verdict}


def verdict_key(horse_name: str, date: str) -> str:
    return f"{horse_name}|{date}"


def load_verdicts(session) -> dict:
    return app_cache.get("verdicts", lambda: {v.key: v.verdict for v in session.exec(select(RunVerdict)).all()})


def unrated_race_ids(session) -> set:
    """新馬戦・障害戦のレースID。全頭の能力値が同じ(仮)で差が付かないので、
    レーティング一覧・前後のレース移動・大敗の確認・学習では使わない(データは消さない)。"""
    return set(app_cache.get("unrated", lambda: _unrated_race_ids_db(session)))


def _unrated_race_ids_db(session) -> set:
    # 全レースを読まず、名前・条件に「新馬」「障害」「ジャンプ」が入っているものだけ探してもらう
    words = ("新馬", "障害", "ジャンプ")
    ids = set(session.exec(select(Race.id).where(
        or_(*[Race.race_name.contains(w) for w in words]))).all())
    ids |= set(session.exec(select(RaceInfo.race_id).where(
        or_(*[RaceInfo.condition.contains(w) for w in words]))).all())
    return ids


def latest_learn(session):
    return app_cache.get("learn", lambda: session.exec(select(LearnRun).order_by(LearnRun.id.desc())).first())


def run_parallel(statements: dict) -> dict:
    """たがいに関係のない問い合わせを、同時に投げて待ち時間を重ねる。
    データベースが遠く、1回ごとの待ち時間(0.1〜0.2秒)が大半なので、順番に投げるより速い。
    {名前: select文} → {名前: 結果のリスト}"""
    from concurrent.futures import ThreadPoolExecutor

    def one(stmt):
        with Session(engine, expire_on_commit=False) as s:
            return list(s.exec(stmt).all())

    with ThreadPoolExecutor(max_workers=min(8, len(statements) or 1)) as pool:
        futures = {k: pool.submit(one, st) for k, st in statements.items()}
        return {k: f.result() for k, f in futures.items()}


class RaceData:
    """いくつかのレースの計算に必要なデータを、まとめて読んでおく。
    データベース(Neon)はアメリカにあり、1回の問い合わせに時間がかかるので、
    レースごと・馬ごとに何度も問い合わせず、テーブルごとに1回で、しかも同時に読む。"""

    def __init__(self, session, races: list):
        from rating_models import RunRecord, RunMargin
        races = [r for r in races if r]
        self.races = {r.id: r for r in races}
        ids = list(self.races) or [-1]

        # 同じ日・同じ競馬場のレース(トラックバイアスの計算に、前のレースの結果を使う)
        dates = sorted({r.date for r in races}) or [""]
        venues = sorted({r.venue for r in races}) or [""]
        keys = {(r.date, r.venue) for r in races}
        latest = max(dates)
        day_ids = select(Race.id).where(Race.date.in_(dates), Race.venue.in_(venues))   # 下の問い合わせの中で使う
        horse_ids = select(Horse.id).where(Horse.race_id.in_(ids))
        horse_names = select(Horse.name).where(Horse.race_id.in_(ids))
        bias_keys = list({bias_key(r.date, r.venue, sf) for r in races for sf in ("芝", "ダート")}) or [""]

        got = run_parallel({
            "info": select(RaceInfo).where(RaceInfo.race_id.in_(ids)),
            "course": select(RaceCourse).where(RaceCourse.race_id.in_(ids)),
            "day_races": select(Race).where(Race.id.in_(day_ids)).order_by(Race.race_number),
            "horses": select(Horse).where(Horse.race_id.in_(day_ids)),
            "entries": select(HorseEntry).where(HorseEntry.horse_id.in_(horse_ids)),
            "manuals": select(RatingManual).where(RatingManual.horse_id.in_(horse_ids)),
            "lives": select(HorseLive).where(HorseLive.horse_id.in_(horse_ids)),
            "stables": select(HorseStable).where(HorseStable.horse_id.in_(horse_ids)),
            "actual": select(ActualResult).where(ActualResult.race_id.in_(day_ids)),
            "race_results": select(RaceResult).where(RaceResult.race_id.in_(ids)),
            "day_bias": select(DayBias).where(DayBias.key.in_(bias_keys)),
            # 走りの記録(台帳): 出てくる馬の分を全部読んで、レースごとに「その日より前」だけ使う
            "runs": select(RunRecord).where(RunRecord.horse_name.in_(horse_names), RunRecord.date < latest)
                                     .order_by(RunRecord.date.desc()),
            "margins": select(RunMargin).where(RunMargin.horse_name.in_(horse_names), RunMargin.date < latest),
        })
        self.margins = {(m.horse_name, m.date): m.margin for m in got["margins"]}
        self.info = {i.race_id: i for i in got["info"]}
        self.course = {c.race_id: c for c in got["course"]}
        self.day_races = [r for r in got["day_races"] if (r.date, r.venue) in keys]
        day_set = {r.id for r in self.day_races} | set(self.races)
        self.horses: dict[int, list] = {}
        for h in got["horses"]:
            if h.race_id in day_set:
                self.horses.setdefault(h.race_id, []).append(h)
        self.entries = {e.horse_id: e for e in got["entries"]}
        self.manuals = {m.horse_id: m for m in got["manuals"]}
        self.lives = {l.horse_id: l for l in got["lives"]}
        self.stables = {x.horse_id: x.stable for x in got["stables"]}
        self.actual: dict[int, list] = {}
        for a in got["actual"]:
            if a.race_id in day_set:
                self.actual.setdefault(a.race_id, []).append(a)
        self.race_results = {rr.race_id: rr for rr in got["race_results"]}
        self.day_bias_rows = {b.key: b for b in got["day_bias"]}
        self.runs: dict[str, list] = {}
        for r in got["runs"]:
            self.runs.setdefault(r.horse_name, []).append(r)

    def runs_before(self, names: list[str], before_date: str, limit: int = 8) -> dict:
        result = {}
        for n in set(names):
            if not n:
                continue
            lst = []
            for r in self.runs.get(n, []):
                if r.date >= before_date:
                    continue
                lst.append({"date": r.date, "venue": r.venue, "class_text": r.class_text, "finish": r.finish,
                            "field_size": r.field_size, "surface": r.surface, "distance": r.distance,
                            "going": r.going, "time_str": r.time_str, "time_seconds": r.time_seconds,
                            "corners": r.corners, "final_3f": r.final_3f, "jockey": r.jockey,
                            "weight": r.weight, "popularity": r.popularity,
                            "margin": self.margins.get((n, r.date))})
                if len(lst) >= limit:
                    break
            result[n] = lst
        return result

    def finishes(self, race) -> dict:
        result = {a.horse_name: a.finish_position for a in self.actual.get(race.id, [])}
        if result:
            return result
        rr = self.race_results.get(race.id)
        if rr:
            return {rr.first_place: 1, rr.second_place: 2, rr.third_place: 3}
        return {}


def rate_race(session, race: Race, s: dict, standard_table: dict, verdicts: dict | None = None,
              data: "RaceData | None" = None) -> list[dict]:
    """レースの全馬の合計点と内訳を、合計点の高い順に返す。
    たくさんのレースを計算するときは、RaceData でまとめて読んだものを data に渡すと速い。"""
    if data is None or race.id not in data.races:
        data = RaceData(session, [race])
    info = data.info.get(race.id)
    race_d = {"date": race.date, "venue": race.venue, "surface": race.surface, "distance": race.distance,
              "going": race.track_condition, "condition": (info.condition if info and info.condition else race.race_name)}
    rc = data.course.get(race.id)
    race_d["inout"] = rc.inout if rc else ""
    bias = day_bias(session, race, data)
    race_d["bias_front"] = bias["front"]
    race_d["bias_inner"] = bias["inner"]
    horses = data.horses.get(race.id, [])
    entries, manuals, lives, stables = data.entries, data.manuals, data.lives, data.stables
    if verdicts is None:
        verdicts = load_verdicts(session)
    # 走りの記録(台帳)から、このレースより前の走りを新しい順に読む
    by_name = data.runs_before([h.name for h in horses], race.date)
    runs_by_horse: dict[int, list] = {}
    for h in horses:
        runs = by_name.get(h.name, [])
        for run in runs:
            run["verdict"] = verdicts.get(verdict_key(h.name, run["date"]), "")
        runs_by_horse[h.id] = runs
    # 脚質: 出走表で決まっていなければ(過去走の無い出走表など)、走りの記録の前走の通過順から決める
    from day_data import guess_running_style
    style_of = {}
    for h in horses:
        st = h.running_style if h.running_style in ("逃げ", "先行", "差し", "追込") else ""
        style_of[h.id] = st or guess_running_style(runs_by_horse.get(h.id, []))
    styles = [style_of[h.id] for h in horses]

    rows = []
    for h in horses:
        e = entries.get(h.id)
        entry = {"sex_age": e.sex_age if e else "", "weight": e.weight if e else None,
                 "jockey": e.jockey if e else "", "running_style": style_of[h.id],
                 "waku": h.waku, "stable": stables.get(h.id, "")}
        m = manuals.get(h.id)
        result = R.rate_horse(entry, runs_by_horse.get(h.id, []), race_d, styles, standard_table, s,
                              manual=m.points if m else 0.0)
        result.update({"horse": h, "entry": entry, "manual_note": m.note if m else "",
                       "has_data": e is not None, "live": lives.get(h.id)})
        rows.append(result)
    rows.sort(key=lambda r: r["total"], reverse=True)
    for i, r in enumerate(rows, start=1):
        r["rank"] = i
    return rows


def finishes_for_race(session, race: Race, data: "RaceData | None" = None) -> dict:
    """馬名 → 着順。結果(ActualResult)が無ければ、結果入力の1〜3着だけ使う。"""
    if data is not None and race.id in data.races:
        return data.finishes(race)
    result = {a.horse_name: a.finish_position
              for a in session.exec(select(ActualResult).where(ActualResult.race_id == race.id)).all()}
    if result:
        return result
    rr = session.exec(select(RaceResult).where(RaceResult.race_id == race.id)).first()
    if rr:
        return {rr.first_place: 1, rr.second_place: 2, rr.third_place: 3}
    return {}


# ---------------------------------------------------------------------------
# レース一覧
# ---------------------------------------------------------------------------
@router.get("/rating")
def rating_list(request: Request, date: str = "", venue: str = "", all: int = 0):
    """日付 → 競馬場 の順に選んで、その場のレースだけを出す。"""
    with Session(engine, expire_on_commit=False) as session:
        dates = sorted(set(session.exec(select(Race.date).distinct()).all()), reverse=True)
        if date not in dates:
            date = dates[0] if dates else ""
        day_races = session.exec(select(Race).where(Race.date == date)
                                 .order_by(Race.venue, Race.race_number)).all() if date else []
        venues = sorted({r.venue for r in day_races})
        if venue not in venues:
            venue = venues[0] if venues else ""
        races = [r for r in day_races if r.venue == venue]
        hidden = set() if all else (unrated_race_ids(session) & {r.id for r in races})
        n_hidden = len(hidden)
        races = [r for r in races if r.id not in hidden]
        ids = [r.id for r in races]
        races_with_data = set()
        if ids:
            # 出走表のデータ(騎手など)が入っているレース。馬と当日の情報をつなげて1回で調べる
            races_with_data = set(session.exec(
                select(Horse.race_id).join(HorseEntry, HorseEntry.horse_id == Horse.id)
                .where(Horse.race_id.in_(ids)).distinct()).all())
        items = [{"race": r, "has_data": r.id in races_with_data} for r in races]
        goings = (day_goings(session, date, venue, races=[r for r in day_races if r.venue == venue])
                  if venue else {"芝": "", "ダート": ""})
    return templates.TemplateResponse("rating_list.html", {
        "request": request, "dates": dates[:10], "older_dates": dates[10:], "date": date,
        "venues": venues, "venue": venue, "items": items, "goings": goings,
        "going_choices": GOING_CHOICES, "show_all": bool(all), "n_hidden": n_hidden})


# ---------------------------------------------------------------------------
# レースごとのレーティング
# ---------------------------------------------------------------------------
@router.get("/rating/race/{race_id}")
def rating_race(request: Request, race_id: int):
    with Session(engine, expire_on_commit=False) as session:
        race = session.get(Race, race_id)
        if not race:
            return HTMLResponse("レースが見つかりません", status_code=404)
        s = ensure_settings(session)
        data = RaceData(session, [race])
        rows = rate_race(session, race, s, load_standard_table(session), data=data)
        info = data.info.get(race.id)
        learn = latest_learn(session)
        weights = json.loads(learn.weights_json) if learn and learn.weights_json else None
        if weights:
            mean = sum(r["ability"]["value"] for r in rows) / len(rows) if rows else 60
            for r in rows:
                r["prob"] = round(R.model_probability(weights, r["ability"]["value"], r["features"], mean) * 100)
        finishes = finishes_for_race(session, race, data)
        for r in rows:
            r["finish"] = finishes.get(r["horse"].name)
        # 前後のレースへのリンク
        unrated = unrated_race_ids(session)
        hidden = unrated - {race.id}
        # その日の全競馬場のレースを1回で読んで、同じ競馬場・ほかの競馬場に分ける
        all_day = session.exec(select(Race).where(Race.date == race.date)
                               .order_by(Race.venue, Race.race_number)).all()
        same_day = [r for r in all_day if r.venue == race.venue and r.id not in hidden]
        idx = [r.id for r in same_day].index(race.id)
        prev_race = same_day[idx - 1] if idx > 0 else None
        next_race = same_day[idx + 1] if idx + 1 < len(same_day) else None
        # 同じ日・同じレース番号の、ほかの競馬場のレース(なければ近い番号)
        other_venues = []
        others = [o for o in all_day if o.venue != race.venue and o.id not in hidden]
        for v in sorted({o.venue for o in others}):
            cands = [o for o in others if o.venue == v]
            other_venues.append(min(cands, key=lambda o: abs(o.race_number - race.race_number)))
        goings = day_goings(session, race.date, race.venue, upto_race_number=race.race_number,
                            races=[r for r in all_day if r.venue == race.venue])
        bias = day_bias(session, race, data)
        odds_time = max((r["live"].updated_at for r in rows if r["live"] and r["live"].updated_at), default="")
        # 買い目: AI(レーティングの順位で決めた買い方)と自分
        from bets import load_bets, ai_tickets, load_payouts, load_my_bets, my_tickets, settle
        rated_race = race.id not in unrated
        rank_map = {i + 1: {"umaban": r["horse"].umaban, "name": r["horse"].name} for i, r in enumerate(rows)}
        by_umaban = {r["horse"].umaban: r["horse"].name for r in rows if r["horse"].umaban}
        pay = load_payouts(session, [race.id]).get(race.id)
        ai_list = ai_tickets(rank_map, load_bets(session)) if rated_race else []
        my_list = my_tickets(load_my_bets(session, [race.id]).get(race.id, []))
        ai_result = settle(ai_list, pay) if ai_list else None
        my_result = settle(my_list, pay) if my_list else None
    return templates.TemplateResponse("rating_race.html", {
        "request": request, "race": race, "condition": info.condition if info else "",
        "rows": rows, "going_choices": GOING_CHOICES, "has_model": bool(weights),
        "same_day": same_day, "has_finish": bool(finishes), "goings": goings, "odds_time": odds_time,
        "prev_race": prev_race, "next_race": next_race, "other_venues": other_venues,
        "bias": bias, "bias_choices": BIAS_CHOICES,
        "ai_list": ai_list, "my_list": my_list, "ai_result": ai_result, "my_result": my_result,
        "by_umaban": by_umaban, "field_size": len(rows),
    })


def surface_group(surface: str) -> str:
    """馬場状態は「芝」と「ダート」の2つに分けて持つ(障害は芝のレースとして扱う)。"""
    return "ダート" if (surface or "").startswith("ダ") else "芝"


def _corner_last(text: str):
    nums = [int(x) for x in re.findall(r"\d+", text or "")]
    return nums[-1] if nums else None


def bias_key(date: str, venue: str, surface: str) -> str:
    return f"{date}|{venue}|{surface_group(surface)}"


def day_bias(session, race: Race, data: "RaceData | None" = None) -> dict:
    """このレースより前の、同じ日・同じ競馬場・同じ馬場(芝/ダート)のレース結果からトラックバイアスを出す。
    自分で設定していれば、そちらを使う。障害戦は使わない。"""
    if data is None or race.id not in data.races:
        data = RaceData(session, [race])
    group = surface_group(race.surface)
    manual = data.day_bias_rows.get(bias_key(race.date, race.venue, race.surface))
    prior = [r for r in data.day_races
             if r.date == race.date and r.venue == race.venue and r.race_number < race.race_number
             and surface_group(r.surface) == group and "障害" not in (r.race_name or "")]
    races = []
    if prior:
        results = {r.id: data.actual.get(r.id, []) for r in prior}
        wakus = {(h.race_id, h.name): h.waku for r in prior for h in data.horses.get(r.id, [])}
        for r in prior:
            res = results.get(r.id)
            if not res:
                continue
            races.append({"label": f"{r.race_number}R {r.surface}{r.distance}",
                          "results": [{"finish": a.finish_position if a.finish_position < 90 else None,
                                       "corner_last": _corner_last(a.corner_positions),
                                       "waku": wakus.get((r.id, a.horse_name))} for a in res]})
    auto = R.track_bias(races)
    result = dict(auto)
    result["auto_front"], result["auto_inner"] = auto["front"], auto["inner"]
    result["manual_front"] = manual.front if manual else None
    result["manual_inner"] = manual.inner if manual else None
    if manual and manual.front is not None:
        result["front"] = manual.front
    if manual and manual.inner is not None:
        result["inner"] = manual.inner
    result["front_label"] = R.bias_label(result["front"], "front")
    result["inner_label"] = R.bias_label(result["inner"], "inner")
    result["group"] = group
    return result


BIAS_CHOICES = [("", "自動"), ("1", "かなり"), ("0.5", "やや"), ("0", "フラット"), ("-0.5", "逆にやや"), ("-1", "逆にかなり")]


@router.post("/rating/day-bias")
def rating_set_day_bias(date: str = Form(...), venue: str = Form(...), surface: str = Form(...),
                        front: str = Form(""), inner: str = Form(""), back: str = Form("/rating")):
    """トラックバイアスを自分で決める(空なら自動に戻す)。"""
    def num(v):
        try:
            return max(-1.0, min(1.0, float(v)))
        except ValueError:
            return None
    with Session(engine, expire_on_commit=False) as session:
        key = bias_key(date, venue, surface)
        row = session.get(DayBias, key) or DayBias(key=key)
        row.front, row.inner = num(front), num(inner)
        if row.front is None and row.inner is None:
            if session.get(DayBias, key):
                session.delete(row)
        else:
            session.add(row)
        session.commit()
    if not back.startswith("/rating"):
        back = "/rating"
    return RedirectResponse(back, status_code=303)


def day_goings(session, date: str, venue: str, upto_race_number: int | None = None,
               races: list | None = None) -> dict:
    """その日・その競馬場の、芝とダートの今の馬場状態。
    upto_race_number を渡すと、そのレースまでで最後に入力された値を返す(途中で馬場が変わった日用)。
    そのレースまでに入力が無ければ、その日に入力された最初の値を返す。
    races(その日・その競馬場のレース)を渡すと、データベースに読みに行かない。"""
    if races is None:
        races = session.exec(select(Race).where(Race.date == date, Race.venue == venue)
                             .order_by(Race.race_number)).all()
    races = sorted(races, key=lambda r: r.race_number)
    result = {"芝": "", "ダート": ""}
    first = {"芝": "", "ダート": ""}
    for r in races:
        g = surface_group(r.surface)
        if r.track_condition:
            if not first[g]:
                first[g] = r.track_condition
            if upto_race_number is None or r.race_number <= upto_race_number:
                result[g] = r.track_condition
    for g in result:
        if not result[g]:
            result[g] = first[g]
    return result


@router.post("/rating/day-going")
def rating_set_day_going(date: str = Form(...), venue: str = Form(...),
                         going_turf: str = Form(""), going_dirt: str = Form(""),
                         from_race: str = Form(""), back: str = Form("/rating")):
    """芝とダートの馬場状態を、その日のレースにまとめて入れる。
    from_race にレース番号が入っていれば、そのレース以降だけ変える(途中から雨が降ったときなど)。"""
    start = int(from_race) if from_race.isdigit() else 0
    new = {"芝": going_turf if going_turf in GOING_CHOICES else "",
           "ダート": going_dirt if going_dirt in GOING_CHOICES else ""}
    with Session(engine, expire_on_commit=False) as session:
        for r in session.exec(select(Race).where(Race.date == date, Race.venue == venue)).all():
            if r.race_number >= start:
                r.track_condition = new[surface_group(r.surface)]
                session.add(r)
        session.commit()
    if not back.startswith("/rating"):
        back = "/rating"
    return RedirectResponse(back, status_code=303)


@router.post("/rating/horse/{horse_id}/manual")
def rating_set_manual(horse_id: int, points: str = Form("0"), note: str = Form("")):
    try:
        value = float(points or 0)
    except ValueError:
        value = 0.0
    with Session(engine, expire_on_commit=False) as session:
        horse = session.get(Horse, horse_id)
        if not horse:
            return HTMLResponse("馬が見つかりません", status_code=404)
        m = session.get(RatingManual, horse_id) or RatingManual(horse_id=horse_id)
        m.points = value
        m.note = note.strip()
        session.add(m)
        session.commit()
        race_id = horse.race_id
    return RedirectResponse(f"/rating/race/{race_id}#horse-{horse_id}", status_code=303)


# ---------------------------------------------------------------------------
# 人気馬の大敗の判定(不利 / 力負け)
# ---------------------------------------------------------------------------
VERDICTS = ["不利", "力負け"]


@router.post("/rating/verdict")
def rating_set_verdict(horse_name: str = Form(...), date: str = Form(...), verdict: str = Form(""),
                       note: str = Form(""), back: str = Form("/rating/check")):
    """過去走の判定を保存する。verdict が空なら判定を消す。"""
    key = verdict_key(horse_name.strip(), date.strip())
    with Session(engine, expire_on_commit=False) as session:
        row = session.get(RunVerdict, key)
        if verdict in VERDICTS:
            row = row or RunVerdict(key=key)
            row.verdict = verdict
            row.note = note.strip()
            session.add(row)
        elif row:
            session.delete(row)
        session.commit()
    if not back.startswith("/rating"):
        back = "/rating/check"
    return RedirectResponse(back, status_code=303)


@router.get("/rating/check")
def rating_check(request: Request, date: str = ""):
    """その日のレースに出る馬の「人気馬の大敗(要確認)」と、判定済みの走りの一覧。"""
    with Session(engine, expire_on_commit=False) as session:
        dates = sorted({r.date for r in session.exec(select(Race)).all()}, reverse=True)
        if not date and dates:
            date = dates[0]
        s = ensure_settings(session)
        standard_table = load_standard_table(session)
        verdicts = load_verdicts(session)
        items = []
        skip = unrated_race_ids(session)
        day = [r for r in session.exec(select(Race).where(Race.date == date)
                                       .order_by(Race.venue, Race.race_number)).all() if r.id not in skip]
        data = RaceData(session, day)      # その日のレースの分をまとめて読む
        for race in day:
            for row in rate_race(session, race, s, standard_table, verdicts, data=data):
                for p in row["ability"]["perfs"]:
                    if p["loss"] in ("check", "furi", "chikara"):
                        run = p["run"]
                        items.append({"race": race, "horse": row["horse"], "rank": row["rank"], "perf": p,
                                      "run": run, "verdict": run.get("verdict", "")})
    return templates.TemplateResponse("rating_check.html", {
        "request": request, "date": date, "dates": dates, "items": items,
        "n_check": sum(1 for i in items if i["perf"]["loss"] == "check"),
    })


# ---------------------------------------------------------------------------
# 加減点ルールの設定
# ---------------------------------------------------------------------------
@router.get("/rating/settings")
def rating_settings(request: Request, saved: int = 0):
    with Session(engine, expire_on_commit=False) as session:
        s = ensure_settings(session)
    groups = {"base": [], "param": [], "rule": []}
    for key, label, kind, value, text, note in R.DEFAULT_SETTINGS:
        item = dict(s[key])
        item["key"] = key
        item["default"] = value
        groups[kind].append(item)
    return templates.TemplateResponse("rating_settings.html", {"request": request, "groups": groups, "saved": saved})


@router.post("/rating/settings")
async def rating_settings_save(request: Request):
    form = await request.form()
    with Session(engine, expire_on_commit=False) as session:
        ensure_settings(session)
        for row in session.exec(select(RatingSetting)).all():
            raw = form.get(f"value_{row.key}")
            if raw is not None:
                try:
                    row.value = float(raw)
                except ValueError:
                    pass
            if row.kind == "rule":
                row.enabled = form.get(f"enabled_{row.key}") == "1"
            text = form.get(f"text_{row.key}")
            if text is not None:
                row.text = text.strip()
            session.add(row)
        session.commit()
    return RedirectResponse("/rating/settings?saved=1", status_code=303)


@router.post("/rating/settings/reset")
def rating_settings_reset():
    with Session(engine, expire_on_commit=False) as session:
        for row in session.exec(select(RatingSetting)).all():
            if row.kind != "bet":      # 結果一覧の買い方はそのまま残す
                session.delete(row)
        session.commit()
        ensure_settings(session)
    return RedirectResponse("/rating/settings?saved=1", status_code=303)


# ---------------------------------------------------------------------------
# 学習
# ---------------------------------------------------------------------------
def build_dataset(session, s: dict) -> list[dict]:
    """結果のあるレースごとに、各馬の入力 x と教師信号 t を作る。"""
    standard_table = load_standard_table(session)
    data = []
    entry_ids = {e.horse_id for e in session.exec(select(HorseEntry)).all()}
    verdicts = load_verdicts(session)
    skip = unrated_race_ids(session)
    races = [r for r in session.exec(select(Race).order_by(Race.date, Race.race_number)).all() if r.id not in skip]
    rd = RaceData(session, races)      # 全レースの分をまとめて読む
    for race in races:
        finishes = rd.finishes(race)
        if not finishes:
            continue
        rows = [r for r in rate_race(session, race, s, standard_table, verdicts, data=rd) if r["horse"].id in entry_ids]
        if len(rows) < 4:
            continue
        race_mean = sum(r["ability"]["value"] for r in rows) / len(rows)
        samples = []
        for r in rows:
            f = finishes.get(r["horse"].name)
            t = 1 if f is not None and f <= 3 else 0
            # 能力値は「そのレースの平均との差」で入れる。
            # 絶対値だとGⅠの馬(90点台)も未勝利の馬(40点台)も同じように3頭が3着以内に来るので、
            # 能力値がほとんど効かない(重みが小さすぎる)と学習されてしまう。
            x = [1.0, (r["ability"]["value"] - race_mean) / 10] + [r["features"][k] for k in R.RULE_KEYS]
            samples.append({"x": x, "t": t, "total": r["total"]})
        if sum(sm["t"] for sm in samples) == 0:
            continue
        data.append({"race": race, "samples": samples})
    return data


@router.get("/rating/learn")
def rating_learn_page(request: Request, error: str = ""):
    with Session(engine, expire_on_commit=False) as session:
        s = ensure_settings(session)
        # 画面を開くだけなら全レースの計算はしない(重い)。結果のあるレースの数と頭数だけ数える
        skip = unrated_race_ids(session)
        from sqlalchemy import func
        counts = {rid: n for rid, n in session.exec(
            select(ActualResult.race_id, func.count()).group_by(ActualResult.race_id)).all() if rid not in skip}
        learn = latest_learn(session)
        view = None
        if learn:
            view = {
                "run": learn,
                "weights": json.loads(learn.weights_json),
                "suggested": json.loads(learn.suggested_json),
                "metrics": json.loads(learn.metrics_json),
                "params": json.loads(learn.params_json or "{}"),
            }
    rules = [{"key": k, "label": s[k]["label"], "current": s[k]["value"]} for k in R.RULE_KEYS]
    return templates.TemplateResponse("rating_learn.html", {
        "request": request, "n_races": len(counts), "n_samples": sum(counts.values()),
        "view": view, "rules": rules, "error": error,
    })


@router.post("/rating/learn")
def rating_learn_run(lam: str = Form("0.01"), alpha: str = Form("0.05"), epochs: str = Form("400"),
                     test_ratio: str = Form("0.3")):
    try:
        lam_v, alpha_v = float(lam), float(alpha)
        epochs_v = max(10, min(3000, int(epochs)))
        ratio = min(0.5, max(0.1, float(test_ratio)))
    except ValueError:
        return RedirectResponse("/rating/learn?error=数字で入力してください", status_code=303)

    with Session(engine, expire_on_commit=False) as session:
        s = ensure_settings(session)
        data = build_dataset(session, s)
        if len(data) < 5:
            return RedirectResponse(
                f"/rating/learn?error=結果のあるレースが{len(data)}レースしかありません(5レース以上必要。おすすめは100レース以上)",
                status_code=303)

        # 日付の古いレースで学習し、新しいレースでテストする
        n_test = max(1, round(len(data) * ratio))
        train, test = data[:-n_test], data[-n_test:]
        X = [sm["x"] for d in train for sm in d["samples"]]
        T = [sm["t"] for d in train for sm in d["samples"]]
        result = L.train_logistic(X, T, lam=lam_v, alpha=alpha_v, epochs=epochs_v)
        w = result["w"]

        keys = ["bias", "ability"] + R.RULE_KEYS
        weights = {k: round(v, 4) for k, v in zip(keys, w)}
        weights["ability_relative"] = 1     # 能力値は「レースの平均との差」で学習した印

        # 重みを「能力値何点ぶんか」に直す: 能力値10点あたりの重みが w_ability なので、点 = wᵢ ÷ w_ability × 10
        # 当てはまった馬が少ないルールは、重みがあてにならないので「おすすめ」を出さない(反映もしない)
        counts = {k: sum(1 for x in X if x[i + 2] != 0) for i, k in enumerate(R.RULE_KEYS)}
        suggested = {}
        if w[1] > 1e-6:
            for k, wi in zip(R.RULE_KEYS, w[2:]):
                if counts[k] < MIN_RULE_SAMPLES:
                    continue
                pts = round(wi / w[1] * 10, 1) or 0.0          # 0.1点刻み(-0 は 0 にする)
                suggested[k] = max(-SUGGEST_LIMIT, min(SUGGEST_LIMIT, pts))  # データが少ないと極端な値になるので上限を設ける

        # テスト: 学習した確率 と 今の点数の合計点 を、同じ混同行列で比べる
        model_races = [[(L.predict(w, sm["x"]), sm["t"]) for sm in d["samples"]] for d in test]
        current_races = [[(sm["total"], sm["t"]) for sm in d["samples"]] for d in test]
        train_races = [[(L.predict(w, sm["x"]), sm["t"]) for sm in d["samples"]] for d in train]
        metrics = {
            "model_test": L.confusion_top3(model_races),
            "current_test": L.confusion_top3(current_races),
            "model_train": L.confusion_top3(train_races),
            "loss_history": result["history"],
            "final_loss": round(result["loss"], 4),
            "test_period": f"{test[0]['race'].date} 〜 {test[-1]['race'].date}",
            "train_period": f"{train[0]['race'].date} 〜 {train[-1]['race'].date}" if train else "",
            "rule_counts": counts,
        }
        run = LearnRun(
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
            n_races=len(data), n_train_races=len(train), n_test_races=len(test),
            n_samples=len(X),
            weights_json=json.dumps(weights, ensure_ascii=False),
            suggested_json=json.dumps(suggested, ensure_ascii=False),
            metrics_json=json.dumps(metrics, ensure_ascii=False),
            params_json=json.dumps({"lam": lam_v, "alpha": alpha_v, "epochs": epochs_v, "test_ratio": ratio}),
        )
        session.add(run)
        session.commit()
    return RedirectResponse("/rating/learn", status_code=303)


@router.post("/rating/learn/apply/{run_id}")
def rating_learn_apply(run_id: int):
    with Session(engine, expire_on_commit=False) as session:
        run = session.get(LearnRun, run_id)
        if not run:
            return RedirectResponse("/rating/learn?error=学習の記録が見つかりません", status_code=303)
        suggested = json.loads(run.suggested_json or "{}")
        ensure_settings(session)
        for key, pts in suggested.items():
            row = session.get(RatingSetting, key)
            if row:
                row.value = float(pts)
                session.add(row)
        session.commit()
    return RedirectResponse("/rating/settings?saved=1", status_code=303)
