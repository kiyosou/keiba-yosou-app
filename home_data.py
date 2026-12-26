"""ホーム画面(今日のダッシュボード)に出すものをまとめて作る。

- 対象の日: 今日のレースがあれば今日、無ければ次の開催日(それも無ければ一番新しい日)
- 次のレース: 発走時刻が今より後で一番早いレースと、AIの1位(終わった日しか無いときは出さない)
- 今日の注目レース: 重賞・リステッドと、妙味・鉄板のレース(発走時刻の順、最大6つ)
- 今日のレースの内わけ: 区分ごとのレース数
- 前の開催日のAIの成績: 記録した予想(固定)での回収率・1位の1着率・3着内率
重いので、少しの間とっておく(取り込みや設定の変更で捨てる)。
"""
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from models import Race, Horse

JST = timezone(timedelta(hours=9))
CLS_ORDER = ["teppan", "mimi", "haran", "tenkai", "konsen", "miokuri", "nodata"]


def _target_date(session) -> str:
    today = datetime.now(JST).strftime("%Y-%m-%d")
    dates = sorted(set(session.exec(select(Race.date).distinct()).all()))
    if not dates:
        return ""
    if today in dates:
        return today
    later = [d for d in dates if d > today]
    return later[0] if later else dates[-1]


def _day_label(date: str) -> str:
    try:
        d = datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        return date
    return f"{d.month}月{d.day}日({'月火水木金土日'[d.weekday()]})"


def _race_rows(session, races):
    """レースごとに、レーティングの結果(行)を出す。新馬戦など対象外のレースは入らない。"""
    from routers.rating import (ensure_settings, load_standard_table, load_verdicts, rate_race,
                                unrated_race_ids, RaceData)
    skip = unrated_race_ids(session)
    targets = [r for r in races if r.id not in skip]
    if not targets:
        return {}
    s = ensure_settings(session)
    table = load_standard_table(session)
    verdicts = load_verdicts(session)
    data = RaceData(session, targets)
    out = {}
    for r in targets:
        try:
            rows = rate_race(session, r, s, table, verdicts, data=data)
        except Exception:
            continue
        if rows:
            out[r.id] = rows
    return out


def _pop_of(session, horse_ids):
    from rating_models import HorseLive
    if not horse_ids:
        return {}, ""
    lives = session.exec(select(HorseLive).where(HorseLive.horse_id.in_(horse_ids))).all()
    pops = {x.horse_id: x.popularity for x in lives if x.popularity}
    updated = max((x.updated_at for x in lives if x.updated_at), default="")
    return pops, updated


def _prev_day_stats(session, date: str):
    """date より前で、払戻金の入っている一番新しい日の、記録したAIの予想での成績。"""
    from rating_models import Payout
    from routers.results import load_bets, fixed_settlements
    from snapshot import load_snapshots
    paid_ids = set(session.exec(select(Payout.race_id).distinct()).all())
    if not paid_ids:
        return None
    rows = session.exec(select(Race.id, Race.date).where(Race.id.in_(list(paid_ids)), Race.date < date)).all()
    if not rows:
        return None
    prev = max(d for _, d in rows)
    ids = [rid for rid, d in rows if d == prev]
    settles = fixed_settlements(session, load_bets(session), ids)     # その日の分だけ精算する
    invest = sum(settles[i]["invest"] for i in ids if i in settles)
    ret = sum(settles[i]["return"] or 0 for i in ids if i in settles)
    if not invest:
        return None
    from routers.rating import finishes_for_race
    snaps = load_snapshots(session, ids)
    races = {r.id: r for r in session.exec(select(Race).where(Race.id.in_(ids))).all()}
    n = win = top3 = 0
    for rid, ranking in snaps.items():
        top = next((h for h in ranking if h.get("rank") == 1), None)
        if not top or rid not in races:
            continue
        fin = finishes_for_race(session, races[rid]).get(top["name"])
        if not fin or fin >= 90:
            continue
        n += 1
        win += fin == 1
        top3 += fin <= 3
    # 区分ごとの回収率(記録した順位と、そのレースのオッズで区分を決める。的中率の画面と同じ決め方)
    import race_class as RCL
    odds_by = {}
    for rid_, um, od in session.exec(select(Horse.race_id, Horse.umaban, Horse.odds)
                                     .where(Horse.race_id.in_(ids))).all():
        if um:
            odds_by.setdefault(rid_, {})[um] = od
    by_cls = {}
    for rid in ids:
        if rid not in settles or rid not in snaps:
            continue
        c = RCL.classify(snaps[rid], odds_by.get(rid, {}))
        row = by_cls.setdefault(c["key"], {"invest": 0, "return": 0, "races": 0})
        row["invest"] += settles[rid]["invest"]
        row["return"] += settles[rid]["return"] or 0
        row["races"] += 1
    cls_rates = [{"key": k, "label": RCL.CLASSES[k]["label"], "races": v["races"],
                  "rate": round(v["return"] * 100 / v["invest"]) if v["invest"] else 0}
                 for k, v in by_cls.items()]
    cls_rates.sort(key=lambda x: -x["rate"])
    return {"date": prev, "label": _day_label(prev), "invest": invest, "return": ret,
            "rate": round(ret * 100 / invest), "races": len([i for i in ids if i in settles]),
            "win_rate": round(win * 100 / n) if n else None, "top3_rate": round(top3 * 100 / n) if n else None,
            "cls_rates": cls_rates}


def _all_paid(session, date: str) -> bool:
    """その日のレースすべてに払戻金が入っているか(その日の競馬が全部終わって、結果を取り込み終えたか)。"""
    import app_cache
    from rating_models import Payout

    def load():
        ids = set(session.exec(select(Race.id).where(Race.date == date)).all())
        if not ids:
            return False
        paid = set(session.exec(select(Payout.race_id).where(Payout.race_id.in_(list(ids))).distinct()).all())
        return ids <= paid
    return app_cache.get(f"home_paid:{date}", load)


def build(session) -> dict:
    import app_cache
    import race_class as RCL
    from rating_models import RaceTime

    date = _target_date(session)
    if not date:
        return {"date": ""}

    def load():
        races = session.exec(select(Race).where(Race.date == date)
                             .order_by(Race.venue, Race.race_number)).all()
        venues = []
        for r in races:
            if r.venue not in venues:
                venues.append(r.venue)
        times = {t.race_id: t.post_time for t in session.exec(
            select(RaceTime).where(RaceTime.race_id.in_([r.id for r in races] or [-1]))).all()}
        rows_by = _race_rows(session, races)
        top_ids = [rows[0]["horse"].id for rows in rows_by.values()]
        pops, updated = _pop_of(session, [h.id for rows in rows_by.values() for h in [rows[0]["horse"]]] or top_ids)
        items, counts = [], {k: 0 for k in CLS_ORDER}
        for r in races:
            rows = rows_by.get(r.id)
            cls = None
            top = None
            if rows:
                ranking = RCL.ranking_from_rows(rows)
                cls = RCL.classify(ranking, {x["horse"].umaban: x["horse"].odds for x in rows})
                counts[cls["key"]] = counts.get(cls["key"], 0) + 1
                h = rows[0]["horse"]
                top = {"umaban": h.umaban, "name": h.name, "odds": h.odds, "ninki": pops.get(h.id)}
            items.append({
                "id": r.id, "venue": r.venue, "number": r.race_number,
                "name": RCL.GRADE_RE.sub("", r.race_name or ""), "grade": RCL.grade_of(r.race_name),
                "course": f"{r.surface}{r.distance}m", "post_time": times.get(r.id, ""),
                "cls": cls, "top": top, "pace": (rows[0].get("pace_kind") if rows else ""),
            })
        # 注目: 重賞・リステッド → 妙味・鉄板(妙味は人気の低い順)。最大6つを発走時刻の順に
        graded = [i for i in items if i["grade"]]
        picks = [i for i in items if not i["grade"] and i["cls"] and i["cls"]["key"] in ("mimi", "teppan")]
        picks.sort(key=lambda i: -(i["top"]["ninki"] or 0) if i["cls"]["key"] == "mimi" else 0)
        chosen = (graded + picks)[:6]
        chosen.sort(key=lambda i: (i["post_time"] or "99:99", i["venue"], i["number"]))
        return {"date": date, "label": _day_label(date), "venues": venues, "items": items,
                "notable": chosen, "counts": counts, "updated": updated}

    data = dict(app_cache.get(f"home:{date}", load))
    # 次のレース(今の時刻で毎回決める)
    now = datetime.now(JST)
    nxt = None
    if date == now.strftime("%Y-%m-%d"):
        hm = now.strftime("%H:%M")
        later = sorted([i for i in data["items"] if i["post_time"] and i["post_time"] > hm],
                       key=lambda i: i["post_time"])
        if later:
            nxt = dict(later[0])
            h, m = map(int, nxt["post_time"].split(":"))
            mins = (h * 60 + m) - (now.hour * 60 + now.minute)
            nxt["until"] = f"あと {mins // 60}時間{mins % 60}分" if mins >= 60 else f"あと {mins}分"
    elif data["items"]:
        first = sorted([i for i in data["items"] if i["post_time"]], key=lambda i: i["post_time"])
        if first:
            nxt = dict(first[0])
            nxt["until"] = data["label"]
    today = now.strftime("%Y-%m-%d")
    is_past = date < today          # 次の開催がまだ入っていない(一番新しい日がもう終わった)
    if is_past:
        nxt = None                  # 終わった日のレースは「次のレース」に出さない
    data["next"] = nxt
    data["is_today"] = date == today
    data["is_past"] = is_past
    # 成績: 終わった日を見ているときはその日を含めて、一番新しい日の成績を出す。
    # 今日でも、全レースの払戻金が入っていれば(今日の競馬が終わっていれば)今日の成績を出す。
    include_day = is_past or (data["is_today"] and _all_paid(session, date))
    stats_before = (datetime.strptime(date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d") if include_day else date
    data["prev"] = app_cache.get(f"home_prev:{stats_before}", lambda: _prev_day_stats(session, stats_before))
    data["cls_meta"] = [(k, RCL.CLASSES[k]["label"], data["counts"].get(k, 0)) for k in CLS_ORDER
                        if k != "nodata" or data["counts"].get(k)]
    return data
