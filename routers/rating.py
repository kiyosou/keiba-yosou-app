import copy
import json
import math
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
from picker import picker_months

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
    if rows and "margin_v2" not in rows:
        # 着差の補正を強くした: 前の初期値(1秒5点・上限5点)のままなら、新しい初期値(1秒10点・上限20点)にする
        mc, mx = rows.get("margin_coef"), rows.get("margin_clip")
        if mc and mx and float(mc.value) == 5 and float(mx.value) == 5:
            mc.value, mx.value = 10, 20
            session.add(mc)
            session.add(mx)
            added = True
    if rows and "jockey_rules_v2" not in rows:
        # 騎手のルールを重ならない形に変えた: 前は「上位騎手が騎乗」+「乗り替わりで上位騎手に」の両方が付いていたので、
        # 乗り替わりの点に、上位騎手の点を足しておく(合計が前と同じになるように)
        top, chg = rows.get("jockey_top"), rows.get("jockey_change_top")
        if top and chg:
            chg.value = round(float(chg.value) + float(top.value), 1)
            session.add(chg)
            added = True
    jt = rows.get("jockey_top")
    if jt and (jt.text or "").strip() in ("", "自動"):
        # いったん「自動」にしたものは、元の12人のリストに戻す(この中から芝・ダート別に絞り込む)
        jt.text = R.OLD_JOCKEY_TEXT
        session.add(jt)
        added = True
    # ルールの中身を変えたときは、名前と説明も新しくする(点数はそのまま)
    for key, old_label in (("local_only", "今回メイン4場で、ローカルでしか走れていない"),):
        row = rows.get(key)
        if row and row.label == old_label:
            d = next(x for x in R.DEFAULT_SETTINGS if x[0] == key)
            row.label, row.note = d[1], d[5]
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
    import race_level as RL
    level_index = RL.load_index(session)
    for h in horses:
        runs = by_name.get(h.name, [])
        for run in runs:
            run["verdict"] = verdicts.get(verdict_key(h.name, run["date"]), "")
            # 相手関係: そのレースの他の馬の、その後(今回より前)の成績
            run["level"] = RL.level_of(run, h.name, race.date, level_index)
        runs_by_horse[h.id] = runs
    # 脚質: 直近4走の位置を好走ほど重く見て、このメンバーの中で順位を付けて決める(course_style.py)。
    # (1走しかない馬もその1走で順位に入れる。走りの無い馬だけ、出走表の脚質か前走の通過順から決める)
    import course_style as CS
    from day_data import guess_running_style
    profiles = {h.name: CS.position_profile(runs_by_horse.get(h.id, []), 1) for h in horses}
    new_style = CS.styles_by_rule(profiles)
    order = {name: i for i, name in enumerate(CS.formation_order(profiles, new_style))}
    style_of = {}
    for h in horses:
        st = h.running_style if h.running_style in ("逃げ", "先行", "差し", "追込") else ""
        style_of[h.id] = new_style.get(h.name) or st or guess_running_style(runs_by_horse.get(h.id, []))
    styles = [style_of[h.id] for h in horses]
    race_d["course_style"] = CS.load_table(session)

    # 展開: 馬ごとのテン・末脚・まくりと、このメンバーでの印(逃げ候補・まくり・末脚)
    import pace as P
    table = P.load_pace_table(session)
    race_d["pace"] = P.race_marks({h.name: P.horse_profile(runs_by_horse.get(h.id, []), table) for h in horses})
    race_d["jockey_rates"] = P.load_jockey_table(session).get(race.surface, {})

    rows = []
    for h in horses:
        e = entries.get(h.id)
        entry = {"sex_age": e.sex_age if e else "", "weight": e.weight if e else None,
                 "jockey": e.jockey if e else "", "running_style": style_of[h.id],
                 "waku": h.waku, "stable": stables.get(h.id, ""), "name": h.name}
        m = manuals.get(h.id)
        result = R.rate_horse(entry, runs_by_horse.get(h.id, []), race_d, styles, standard_table, s,
                              manual=m.points if m else 0.0)
        result.update({"horse": h, "entry": entry, "manual_note": m.note if m else "", "runs": runs_by_horse.get(h.id, []),
                       "has_data": e is not None, "live": lives.get(h.id),
                       "pace": {**race_d["pace"]["profiles"].get(h.name, {}), **race_d["pace"]["marks"].get(h.name, {})},
                       "pace_forecast": race_d["pace"]["forecast"], "pace_kind": race_d["pace"]["kind"],
                       "pos_value": profiles[h.name]["rel"] if profiles.get(h.name) else None,
                       "hana": profiles[h.name]["hana"] if profiles.get(h.name) else None,
                       "pos_order": order.get(h.name)})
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
def race_classes(session, races) -> tuple[dict, set]:
    """レースの区分(鉄板・妙味・波乱・展開・混戦・見送り・データ不足)。
    返り値: ({レースid: 区分}, 出走表のデータ(騎手など)があるレースidの集合)。
    出走表のあるレースだけ計算する(レース一覧とレーティング一覧で共通)。"""
    import race_class as RCL
    ids = [r.id for r in races]
    races_with_data = set()
    if ids:
        races_with_data = set(session.exec(
            select(Horse.race_id).join(HorseEntry, HorseEntry.horse_id == Horse.id)
            .where(Horse.race_id.in_(ids)).distinct()).all())
    classes = {}
    rated = [r for r in races if r.id in races_with_data]
    if rated:
        s = ensure_settings(session)
        table = load_standard_table(session)
        verdicts = load_verdicts(session)
        rd = RaceData(session, rated)
        for r in rated:
            try:
                rows = rate_race(session, r, s, table, verdicts, data=rd)
            except Exception:
                continue
            if rows:
                cls = dict(RCL.classify(RCL.ranking_from_rows(rows),
                                        {x["horse"].umaban: x["horse"].odds for x in rows}))
                has_pace = any((x.get("pace") or {}).get("n") for x in rows)
                cls["pace"] = RCL.pace_label(rows[0].get("pace_kind", ""), has_pace)
                classes[r.id] = cls
    return classes, races_with_data


@router.get("/rating")
def rating_list(request: Request, date: str = "", venue: str = "", all: int = 0):
    """日付 → 競馬場 の順に選んで、その場のレースだけを出す。"""
    with Session(engine, expire_on_commit=False) as session:
        pairs = session.exec(select(Race.date, Race.venue).distinct()).all()
        dates = sorted({d for d, _ in pairs}, reverse=True)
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
        classes, races_with_data = race_classes(session, races)
        items = [{"race": r, "has_data": r.id in races_with_data, "cls": classes.get(r.id)} for r in races]
        goings = (day_goings(session, date, venue, races=[r for r in day_races if r.venue == venue])
                  if venue else {"芝": "", "ダート": ""})
    return templates.TemplateResponse("rating_list.html", {
        "request": request, "dates": dates[:10], "older_dates": dates[10:], "date": date,
        "months": picker_months(pairs),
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
        if weights and weights.get("model") == "clogit" and rows:
            # 自分のモデルの勝率(レースの中で比べる) → オッズがそろっていれば世間の見方と組み合わせて期待値を出す
            mean = sum(r["ability"]["value"] for r in rows) / len(rows)
            keys = ["ability"] + R.RULE_KEYS
            wv = [weights.get(k, 0.0) for k in keys]
            X = [[(r["ability"]["value"] - mean) / 10] + [r["features"][k] for k in R.RULE_KEYS] for r in rows]
            p_model = L.race_probs(wv, X)
            odds = [r["horse"].odds for r in rows]
            mm = weights.get("market_model")
            if mm and odds and all(odds):
                # オッズ+ルールのモデル(世間の見方を土台に、ルールで上げ下げした勝率)
                mw = [mm.get(k, 0.0) for k in ["market"] + keys]
                p_final = L.race_probs(mw, L.with_market(X, odds))
            elif mm and any(odds):
                idx = [i for i, o in enumerate(odds) if o]
                mw = [mm.get(k, 0.0) for k in ["market"] + keys]
                sub = L.race_probs(mw, L.with_market([X[i] for i in idx], [odds[i] for i in idx]))
                p_final = [0.0] * len(odds)
                for i, p in zip(idx, sub):
                    p_final[i] = p
            else:
                p_final = L.blend(p_model, odds, weights.get("blend_a", 0.5), weights.get("blend_b", 0.5))
            for r, pm, pf, o in zip(rows, p_model, p_final, odds):
                r["win_prob"] = round(pf * 100, 1)
                r["ev"] = round(pf * o, 2) if o else None
                # AIだけの勝率(オッズを使わず、能力値とルールだけで出したもの)と、それで見た期待値
                r["ai_prob"] = round(pm * 100, 1)
                r["ai_ev"] = round(pm * o, 2) if o else None
        elif weights:
            weights = None      # 古い学習結果(3着内のロジスティック回帰)は使わない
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
    import course_master as CM
    with Session(engine) as session:
        rc = session.exec(select(RaceCourse).where(RaceCourse.race_id == race.id)).first()
    course = CM.course_info(race.venue, race.surface, race.distance, rc.inout if rc else "")
    import race_class as RCL
    race_cls = RCL.classify(RCL.ranking_from_rows(rows), {r["horse"].umaban: r["horse"].odds for r in rows}) if rows else None
    # 隊列の予想(前から。逃げはハナ率の高い順、ほかは位置の前から)
    import course_style as CS
    placed = sorted((r for r in rows if r.get("pos_order") is not None), key=lambda r: r["pos_order"])
    formation = CS.formation_columns([{"umaban": r["horse"].umaban, "waku": r["horse"].waku,
                                       "name": r["horse"].name, "style": r["entry"]["running_style"],
                                       "rel": r["pos_value"], "hana": r["hana"]} for r in placed])
    unplaced = [r for r in rows if r.get("pos_order") is None]
    n_nige = sum(1 for r in placed if r["entry"]["running_style"] == "逃げ")
    return templates.TemplateResponse("rating_race.html", {
        "request": request, "race": race, "condition": info.condition if info else "", "course": course,
        "formation": formation, "formation_unplaced": unplaced, "n_nige": n_nige,
        "race_cls": race_cls,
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
        # 日付だけを読む(以前は全レースを読んでいたので重かった)
        dates = list(session.exec(select(Race.date).distinct().order_by(Race.date.desc())).all())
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
    import pace as P
    with Session(engine, expire_on_commit=False) as session:
        s = ensure_settings(session)
        table = P.load_jockey_table(session)
    # 設定のリストの騎手の、芝・ダート別の成績(上位騎手になるか)
    line = s["jockey_min_rate"]["value"] / 100
    jockeys = {}
    for surf in ("芝", "ダート"):
        lst = []
        for n in sorted(R._jockey_list(s), key=lambda n: -(table[surf].get(n, (0, 0))[0])):
            rate, rides = table[surf].get(n, (None, 0))
            ok = rides < R.JOCKEY_MIN_RIDES or rate is None or rate >= line
            lst.append({"name": n, "rate": rate, "rides": rides, "ok": ok})
        jockeys[surf] = lst
    groups = {"base": [], "param": [], "rule": []}
    for key, label, kind, value, text, note in R.DEFAULT_SETTINGS:
        if kind not in groups:
            continue
        item = dict(s[key])
        item["key"] = key
        item["default"] = value
        groups[kind].append(item)
    return templates.TemplateResponse("rating_settings.html", {"request": request, "groups": groups, "saved": saved,
                                                               "jockeys": jockeys,
                                                               "rule_groups": R.group_rules(groups["rule"])})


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
    """結果のあるレースごとに、各馬の入力 x(能力値の差・各ルール)と、1〜3着の馬の番号を作る。"""
    from rating_models import Payout
    standard_table = load_standard_table(session)
    data = []
    entry_ids = {e.horse_id for e in session.exec(select(HorseEntry)).all()}
    verdicts = load_verdicts(session)
    skip = unrated_race_ids(session)
    races = [r for r in session.exec(select(Race).order_by(Race.date, Race.race_number)).all() if r.id not in skip]
    rd = RaceData(session, races)      # 全レースの分をまとめて読む
    win_pay = {}                       # 単勝の払戻金(期待値で買ったときの回収率を出すため)
    for p in session.exec(select(Payout).where(Payout.kind == "単勝")).all():
        win_pay.setdefault(p.race_id, {})[p.combo] = p.amount
    for race in races:
        finishes = rd.finishes(race)
        if not finishes:
            continue
        rows = [r for r in rate_race(session, race, s, standard_table, verdicts, data=rd) if r["horse"].id in entry_ids]
        if any(r["horse"].odds for r in rows):
            # オッズのある馬がいるレースでは、オッズの無い馬(取消・除外)は走っていないので外す
            rows = [r for r in rows if r["horse"].odds]
        if len(rows) < 4:
            continue
        race_mean = sum(r["ability"]["value"] for r in rows) / len(rows)
        X, totals, fin, odds, umaban = [], [], [], [], []
        for r in rows:
            # 能力値は「そのレースの平均との差」で入れる(レースの中で比べるので)
            X.append([(r["ability"]["value"] - race_mean) / 10] + [r["features"][k] for k in R.RULE_KEYS])
            totals.append(r["total"])
            f = finishes.get(r["horse"].name)
            fin.append(f if f is not None and f < 90 else 99)
            odds.append(r["horse"].odds)
            umaban.append(r["horse"].umaban)
        order = sorted([i for i in range(len(rows)) if fin[i] <= 3], key=lambda i: fin[i])
        if not order or fin[order[0]] != 1:
            continue
        data.append({"race": race, "X": X, "order": order, "totals": totals, "finish": fin,
                     "odds": odds, "umaban": umaban, "win_pay": win_pay.get(race.id, {})})
    return data


def _rank_metrics(races: list[dict], scores_of) -> dict:
    """点(または確率)の高い順に並べたときの、1位の勝率・1位の3着内率・上位3頭の3着内率。"""
    n = win = top1 = top3 = 0
    for d in races:
        sc = scores_of(d)
        ranked = sorted(range(len(sc)), key=lambda i: sc[i], reverse=True)
        n += 1
        win += 1 if d["finish"][ranked[0]] == 1 else 0
        top1 += 1 if d["finish"][ranked[0]] <= 3 else 0
        top3 += sum(1 for i in ranked[:3] if d["finish"][i] <= 3)
    return {"n": n, "win": round(win / n, 3) if n else 0, "top1_in3": round(top1 / n, 3) if n else 0,
            "top3": round(top3 / (3 * n), 3) if n else 0}


EV_THRESHOLDS = (0.8, 0.9, 1.0, 1.1, 1.2, 1.5)
MARKET_LAMBDA = 0.3      # オッズ+ルールのモデルの正則化の強さ(前の決め打ちの値)
# ルールの上げ下げをどれだけ抑えるか(正則化の強さ)の選択肢。大きいほど上げ下げが小さい(オッズに近い)
MARKET_LAMBDAS = {"強め": 0.3, "ふつう": 0.1, "弱め": 0.03}


def _ev_backtest(races: list[dict], probs_of, thresholds=EV_THRESHOLDS) -> list[dict]:
    """期待値(勝率×オッズ)が しきい値 以上の馬の単勝を100円ずつ買っていたら、の回収率。"""
    out = []
    for t in thresholds:
        bet = ret = hits = n_races = 0
        for d in races:
            if any(not o for o in d["odds"]):
                continue
            n_races += 1
            ps = probs_of(d)
            for i, (p, o) in enumerate(zip(ps, d["odds"])):
                if p * o >= t:
                    bet += 100
                    if d["finish"][i] == 1:
                        hits += 1
                        ret += d["win_pay"].get(str(d["umaban"][i]), round(o * 100))
        out.append({"threshold": t, "races": n_races, "bet": bet, "ret": ret, "hits": hits,
                    "rate": round(ret * 100 / bet) if bet else None})
    return out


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
    if view:
        # オッズ+ルールのモデルの重み → 「同じオッズの馬どうしで何倍勝ちやすいか」(exp(重み))
        mm = view["weights"].get("market_model")
        counts_r = view["metrics"].get("rule_counts") or {}
        market = []
        if mm:
            market.append({"label": "能力値(レース平均より10点高いごとに)", "count": None, "ratio": math.exp(mm.get("ability", 0))})
            for r in rules:
                c = counts_r.get(r["key"])
                if c is None or c < MIN_RULE_SAMPLES:
                    continue
                market.append({"key": r["key"], "label": r["label"], "count": c, "ratio": math.exp(mm.get(r["key"], 0))})
            market[1:] = sorted(market[1:], key=lambda x: -x["ratio"])
        view["market"] = market
        # 種類ごとにまとめる(種類の中は勝ちやすい順)
        view["market_groups"] = [(g, sorted(items, key=lambda x: -x["ratio"]))
                                 for g, items in R.group_rules(market[1:])] if market else []
    return templates.TemplateResponse("rating_learn.html", {
        "request": request, "n_races": len(counts), "n_samples": sum(counts.values()),
        "view": view, "rules": rules, "error": error, "rule_groups": R.group_rules(rules),
    })


SUGGEST_LAMBDA = 0.05      # おすすめ: 今の点数からのずれを 0 に寄せる強さ
MAX_STEP = 3.0             # おすすめ: 1回の学習で動かすのは今の点数から ±3点まで(何回か学習して少しずつ寄せる)
Z_SURE, Z_MAYBE = 2.5, 1.5  # 信頼度: ずれ ÷ 標準誤差 がこれ以上なら「高」「中」(それ未満は「低」)


def _shares(train: list[dict], pts: dict) -> tuple[float, float]:
    """レースの中で、能力値とルールの合計がどれだけばらつくか(分散の平均)。"""
    va = vr = 0.0
    n = 0
    for d in train:
        a = [x[0] * 10 for x in d["X"]]                                   # 能力値(レース平均との差、点)
        r = [sum(pts.get(k, 0.0) * x[i + 1] for i, k in enumerate(R.RULE_KEYS)) for x in d["X"]]
        if len(a) < 2:
            continue
        ma, mr = sum(a) / len(a), sum(r) / len(r)
        va += sum((v - ma) ** 2 for v in a) / len(a)
        vr += sum((v - mr) ** 2 for v in r) / len(r)
        n += 1
    return (va / n, vr / n) if n else (1.0, 0.0)


def suggest_points(train: list[dict], s: dict, counts: dict, share: float, alpha: float, epochs: int):
    """おすすめの点数(今の点数から出発して、データがはっきり示すぶんだけ動かす)。
    1) 今の点数のままの合計点(能力値+ルール)が、どれくらい勝ち負けを説明するか(強さ a)を学ぶ。
    2) 合計点に足りない分を、ルールごとの「ずれ」として学ぶ(0 に寄せる正則化つき = はっきりしないものは動かない)。
       ずれ ÷ 標準誤差 で信頼度(高 / 中 / 低)を出す。低は今の点数のまま、
       中は半分だけ動かす。1回で動かすのは ±3点まで(学習をくり返して少しずつ寄せる)。
    3) 全体の大きさを、ルールの合計が全体の share(例 3割)になるように合わせる(能力値で割って膨らむのを防ぐ)。"""
    cur = {k: (s[k]["value"] if s[k]["enabled"] else 0.0) for k in R.RULE_KEYS}
    # 1) 合計点(10点 = 1)の強さ
    def combined(x):
        return x[0] + sum(cur[k] * x[i + 1] for i, k in enumerate(R.RULE_KEYS)) / 10
    base_races = [{"X": [[combined(x)] for x in d["X"]], "order": d["order"]} for d in train]
    a = L.train_clogit(base_races, lam=0.0, alpha=alpha, epochs=epochs)["w"][0]
    if a <= 1e-6:
        return {}, {"error": "合計点が勝ち負けをほとんど説明していません"}
    # 2) ルールごとのずれ
    dev_races = [{"X": [[combined(x)] + x[1:] for x in d["X"]], "order": d["order"]} for d in train]
    res = L.train_clogit(dev_races, lam=SUGGEST_LAMBDA, alpha=alpha, epochs=epochs,
                         prior=[a] + [0.0] * len(R.RULE_KEYS), frozen=(0,))
    wd = res["w"]
    info = L.fisher_diag(wd, dev_races)
    raw, conf = {}, {}
    for i, k in enumerate(R.RULE_KEYS):
        d_w = wd[i + 1]
        se = 1 / math.sqrt(info[i + 1]) if info[i + 1] > 0 else float("inf")
        z = d_w / se if se != float("inf") else 0.0
        if counts.get(k, 0) < MIN_RULE_SAMPLES:
            conf[k] = {"level": "データ不足", "z": 0.0}
            raw[k] = cur[k]
            continue
        level = "高" if abs(z) >= Z_SURE else ("中" if abs(z) >= Z_MAYBE else "低")
        conf[k] = {"level": level, "z": round(z, 1)}
        delta = d_w * 10 / a
        if level == "中":
            delta *= 0.5                       # 信頼度・中: 半分だけ動かす
        elif level == "低":
            delta = 0.0
        raw[k] = cur[k] + max(-MAX_STEP, min(MAX_STEP, delta))
    # 3) 全体の大きさ: ルールの合計の割合を share に合わせる
    va, vr_cur = _shares(train, cur)
    _, vr_raw = _shares(train, raw)
    scale = math.sqrt(share / (1 - share) * va / vr_raw) if vr_raw > 0 else 1.0
    suggested = {}
    for k in R.RULE_KEYS:
        if conf[k]["level"] == "データ不足":
            continue
        pts = round(raw[k] * scale, 1) or 0.0
        suggested[k] = max(-SUGGEST_LIMIT, min(SUGGEST_LIMIT, pts))
    cur_share = vr_cur / (va + vr_cur) if va + vr_cur else 0
    return suggested, {"conf": conf, "scale": round(scale, 2), "strength": round(a, 3),
                       "share_now": round(cur_share * 100), "share_target": round(share * 100)}


@router.post("/rating/learn")
def rating_learn_run(lam: str = Form("0.01"), alpha: str = Form("0.05"), epochs: str = Form("100"),
                     test_ratio: str = Form("0.3"), rule_share: str = Form("30"), market_lam: str = Form("auto")):
    try:
        lam_v, alpha_v = float(lam), float(alpha)
        share_v = min(60.0, max(5.0, float(rule_share))) / 100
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
        # 学習は何分もかかるので、そのあいだデータベースとの接続をいったん返す
        # (つないだまま長く待つと切られて、最後の保存で失敗する)。保存のときにつなぎ直す
        session.close()

        # 日付の古いレースで学習し、新しいレースでテストする
        n_test = max(1, round(len(data) * ratio))
        train, test = data[:-n_test], data[-n_test:]
        result = L.train_clogit([{"X": d["X"], "order": d["order"]} for d in train],
                                lam=lam_v, alpha=alpha_v, epochs=epochs_v)
        w = result["w"]

        keys = ["ability"] + R.RULE_KEYS
        weights = {k: round(v, 4) for k, v in zip(keys, w)}
        weights["model"] = "clogit"         # レースの中で比べる勝率のモデル(条件付きロジット)

        # 自分のモデルの勝率と、オッズ(世間の見方)の組み合わせ方を決める(オッズのあるレースが30以上のとき)
        with_odds = [d for d in train if all(d["odds"])]
        if len(with_odds) >= 30:
            weights["blend_a"], weights["blend_b"] = L.fit_blend(
                [{"p_model": L.race_probs(w, d["X"]), "odds": d["odds"], "winner": d["order"][0]} for d in with_odds])
            weights["blend_n"] = len(with_odds)
        else:
            weights["blend_a"], weights["blend_b"], weights["blend_n"] = 0.5, 0.5, 0

        allX = [x for d in train for x in d["X"]]
        counts = {k: sum(1 for x in allX if x[i + 1] != 0) for i, k in enumerate(R.RULE_KEYS)}
        suggested, suggest_info = suggest_points(train, s, counts, share_v, alpha_v, epochs_v)

        # ---- オッズ+ルールのモデル: 世間の見方(オッズ)に比べて、どのルールの馬が勝ちやすいか ----
        # 入力の先頭に log(オッズから出る勝率) を入れて学習する。ルールの重みがプラスなら
        # 「オッズが思っているより勝つ」= 過小評価されている(期待値が高くなりやすい)ということ。
        m_train = [{"X": L.with_market(d["X"], d["odds"]), "order": d["order"]} for d in train if all(d["odds"])]
        test_odds = [d for d in test if all(d["odds"])]
        market = None
        market_compare = []
        if len(m_train) >= 30:
            # オッズの重みは 1 に固定(=オッズはそのまま信じる)。ルールは「オッズとのずれ」だけを学ぶ。
            # ずれをどれだけ 0 に寄せるか(抑える強さ)は3通り試して、テスト期間の成績を並べる。
            # 弱いほど上げ下げが大きくなり期待値1超えの馬が増えるが、学習データに合わせすぎることもある。
            fits = {}
            # 抑え方を選んだときはそれだけ学習する(速い)。「おまかせ」のときは3通り学習して比べる
            todo = {market_lam: MARKET_LAMBDAS[market_lam]} if market_lam in MARKET_LAMBDAS else MARKET_LAMBDAS
            for label, lam_m in todo.items():
                m_res = L.train_clogit(m_train, lam=lam_m, alpha=alpha_v, epochs=epochs_v,
                                       prior=[1.0] + [0.0] * len(keys), frozen=(0,))
                mw_ = m_res["w"]
                p_ = (lambda w_: (lambda d: L.race_probs(w_, L.with_market(d["X"], d["odds"]))))(mw_)
                fits[label] = mw_
                market_compare.append({
                    "label": label, "lam": lam_m,
                    "loss": round(L.log_loss(test_odds, p_), 4) if test_odds else None,
                    "ev": _ev_backtest(test, p_),
                })
            # どれを使うか: 選んだもの。「おまかせ」ならテスト期間の当てはまり(小さいほど良い)が一番よいもの
            if market_lam in MARKET_LAMBDAS:
                chosen = market_lam
            else:
                ok = [c for c in market_compare if c["loss"] is not None]
                chosen = min(ok, key=lambda c: c["loss"])["label"] if ok else "強め"
            for c in market_compare:
                c["chosen"] = c["label"] == chosen
            mw = fits[chosen]
            market = {"market": round(mw[0], 4)}
            market.update({k: round(v, 4) for k, v in zip(keys, mw[1:])})
            weights["market_model"] = market
            weights["market_n"] = len(m_train)
            weights["market_lam"] = MARKET_LAMBDAS[chosen]
        market_w = [market[k] for k in ["market"] + keys] if market else None
        market_p = (lambda d: L.race_probs(market_w, L.with_market(d["X"], d["odds"]))) if market_w else None

        # テスト: 学習したモデル と 今の点数 を、同じものさしで比べる
        a_, b_ = weights["blend_a"], weights["blend_b"]
        model_p = lambda d: L.race_probs(w, d["X"])
        metrics = {
            "model_test": _rank_metrics(test, model_p),
            "current_test": _rank_metrics(test, lambda d: d["totals"]),
            "odds_test": _rank_metrics(test_odds, lambda d: [-o for o in d["odds"]]) if test_odds else None,
            "ev_test": _ev_backtest(test, lambda d: L.blend(model_p(d), d["odds"], a_, b_)),
            "ev_market": _ev_backtest(test, market_p) if market_p else None,
            "market_compare": market_compare,
            "loss_test": {
                "n": len(test_odds),
                "odds": round(L.log_loss(test_odds, lambda d: L.market_probs(d["odds"])), 4),
                "market": round(L.log_loss(test_odds, market_p), 4) if market_p else None,
            } if test_odds else None,
            "test_period": f"{test[0]['race'].date} 〜 {test[-1]['race'].date}",
            "train_period": f"{train[0]['race'].date} 〜 {train[-1]['race'].date}" if train else "",
            "rule_counts": counts,
            "final_loss": round(result["loss"], 4),
            "suggest": suggest_info,
        }
        run = LearnRun(
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
            n_races=len(data), n_train_races=len(train), n_test_races=len(test),
            n_samples=len(allX),
            weights_json=json.dumps(weights, ensure_ascii=False),
            suggested_json=json.dumps(suggested, ensure_ascii=False),
            metrics_json=json.dumps(metrics, ensure_ascii=False),
            params_json=json.dumps({"lam": lam_v, "alpha": alpha_v, "epochs": epochs_v, "test_ratio": ratio,
                                    "rule_share": round(share_v * 100), "market_lam": market_lam}, ensure_ascii=False),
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
