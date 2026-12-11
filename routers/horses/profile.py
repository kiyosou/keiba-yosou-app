from fastapi import APIRouter, Request, Query
from sqlmodel import Session, select

from database import engine
from models import Race, Horse
from scoring import race_label
from templates import templates

router = APIRouter()

STYLES = ("逃げ", "先行", "差し", "追込")


def _style_index(session) -> dict:
    """馬名 → [(日付, その走りの脚質), ...](新しい順)。走りの記録の最後のコーナーの通過順から。"""
    import re
    import app_cache
    from rating_models import RunRecord
    from parsing import infer_running_style

    def load():
        idx = {}
        for name, date, corners in session.exec(
                select(RunRecord.horse_name, RunRecord.date, RunRecord.corners)
                .where(RunRecord.corners != "")).all():
            nums = re.findall(r"\d+", corners or "")
            if nums:
                idx.setdefault(name, []).append((date, infer_running_style(int(nums[-1]))))
        for lst in idx.values():
            lst.sort(reverse=True)
        return idx
    return app_cache.get("style_idx", load)


def _style(h, race_date: str, idx: dict) -> str:
    """脚質。出走表に書いてあればそれ、無ければそのレースより前の一番新しい走りの通過順から
    (レーティングの画面と同じ決め方)。前の走りが無い(新馬戦など)ときは「不明」。"""
    if h.running_style in STYLES:
        return h.running_style
    for d, st in idx.get(h.name, []):
        if d < race_date:
            return st
    return "不明"


def _finish_and_pop(session, rows) -> tuple[dict, dict]:
    """出走歴の着順と人気をまとめて読む。
    着順: (レースid, 馬名) → 着順(結果が無ければ、結果入力の1〜3着だけ)。
    人気: 馬のid → 人気(オッズ取り込みの人気。無ければ、そのレースの単勝オッズの低い順)。"""
    from models import ActualResult, RaceResult
    from rating_models import HorseLive
    race_ids = list({h.race_id for h, _ in rows})
    horse_ids = [h.id for h, _ in rows]
    if not race_ids:
        return {}, {}
    finishes = {(a.race_id, a.horse_name): a.finish_position
                for a in session.exec(select(ActualResult).where(ActualResult.race_id.in_(race_ids))).all()}
    have = {rid for rid, _ in finishes}
    for rr in session.exec(select(RaceResult).where(RaceResult.race_id.in_(race_ids))).all():
        if rr.race_id not in have:
            for pos, nm in ((1, rr.first_place), (2, rr.second_place), (3, rr.third_place)):
                if nm:
                    finishes[(rr.race_id, nm)] = pos
    pops = {hl.horse_id: hl.popularity
            for hl in session.exec(select(HorseLive).where(HorseLive.horse_id.in_(horse_ids))).all()
            if hl.popularity}
    missing = {h.race_id for h, _ in rows if h.id not in pops and h.odds}
    if missing:
        by_race = {}
        for hid, rid, odds in session.exec(select(Horse.id, Horse.race_id, Horse.odds)
                                           .where(Horse.race_id.in_(list(missing)))).all():
            if odds:
                by_race.setdefault(rid, []).append((odds, hid))
        for lst in by_race.values():
            lst.sort()
            for i, (_, hid) in enumerate(lst, start=1):
                pops.setdefault(hid, i)
    return finishes, pops


def _histories(session, names: list[str]) -> dict:
    """馬名 → 出走歴(新しい順)。スコアは今の設定でのレーティング。まとめて読む。"""
    if not names:
        return {}
    rows = session.exec(select(Horse, Race).join(Race, Race.id == Horse.race_id)
                        .where(Horse.name.in_(names))).all()
    totals = _ratings_for(session, [r for _, r in rows])
    idx = _style_index(session)
    finishes, pops = _finish_and_pop(session, rows)
    out = {n: [] for n in names}
    for h, race in rows:
        out[h.name].append({
            "race_id": h.race_id, "race_label": race_label(race), "race_date": race.date,
            "running_style": _style(h, race.date, idx), "memo_tag": h.memo_tag,
            "score": totals.get(h.id), "odds": h.odds,
            "finish": finishes.get((h.race_id, h.name)), "ninki": pops.get(h.id),
        })
    for lst in out.values():
        lst.sort(key=lambda x: x["race_date"], reverse=True)
    return out


@router.get("/horses/profile/{horse_name}")
def horse_profile(request: Request, horse_name: str):
    with Session(engine) as session:
        history = _histories(session, [horse_name])[horse_name]
    return templates.TemplateResponse("horse_profile.html", {
        "request": request, "horse_name": horse_name, "history": history,
    })

PER_PAGE = 100


def _ratings_for(session, races) -> dict:
    """表示する馬が出たレースだけ、今の設定でレーティングを出す(馬のid → 合計点)。
    新馬戦など、レーティングを出さないレースの馬は入らない(画面では「-」)。"""
    from routers.rating import (ensure_settings, load_standard_table, load_verdicts, rate_race,
                                unrated_race_ids, RaceData)
    uniq = {r.id: r for r in races}
    skip = unrated_race_ids(session)
    targets = [r for rid, r in uniq.items() if rid not in skip]
    if not targets:
        return {}
    s = ensure_settings(session)
    table = load_standard_table(session)
    verdicts = load_verdicts(session)
    data = RaceData(session, targets)      # まとめて読む(レースごとに問い合わせない)
    out = {}
    for race in targets:
        try:
            for row in rate_race(session, race, s, table, verdicts, data=data):
                out[row["horse"].id] = row["total"]
        except Exception:
            continue
    return out


def _num(v: str):
    try:
        return float(v) if str(v).strip() != "" else None
    except ValueError:
        return None


def _latest_scores(session) -> dict:
    """全部の馬の「一番新しい出走」のレーティング(馬のid → 合計点)。
    計算に時間がかかるので少しの間とっておく(設定を変えると捨てて計算し直す)。"""
    import app_cache

    def load():
        latest = (select(Horse.id, Horse.race_id).join(Race, Race.id == Horse.race_id)
                  .distinct(Horse.name).order_by(Horse.name, Race.date.desc(), Horse.id.desc()))
        race_ids = {rid for _, rid in session.exec(latest).all()}
        races = session.exec(select(Race).where(Race.id.in_(list(race_ids) or [-1]))).all()
        return _ratings_for(session, races)
    return app_cache.get("latest_scores", load)


@router.get("/horses")
def horses_list(request: Request, style: str = "", q: str = "", page: int = 1,
                smin: str = "", smax: str = ""):
    """馬ごとに一番新しい出走だけを、100頭ずつ表示する(名前で検索できる)。
    脚質やスコア(○点以上○点以下)で絞り込める。"""
    from sqlalchemy import func
    page = max(1, page)
    q = q.strip()
    lo, hi = _num(smin), _num(smax)
    by_score = lo is not None or hi is not None
    with Session(engine) as session:
        idx = _style_index(session)
        # 馬名ごとに一番新しいレースの1行だけを選ぶ(PostgreSQL の DISTINCT ON)
        latest = (select(Horse.id.label("hid"), Horse.name, Horse.running_style, Race.date)
                  .join(Race, Race.id == Horse.race_id)
                  .distinct(Horse.name)
                  .order_by(Horse.name, Race.date.desc(), Horse.id.desc()))
        if q:
            latest = latest.where(Horse.name.contains(q))
        scores = _latest_scores(session) if by_score else {}
        if style or by_score:
            # 脚質は出走表に無いことが多く、スコアは計算で出すので、全頭ぶん出してから絞る
            class _H:
                __slots__ = ("name", "running_style")
            cands = []
            for hid, name, rs, d in session.exec(latest).all():
                if style:
                    o = _H(); o.name = name; o.running_style = rs
                    if _style(o, d, idx) != style:
                        continue
                if by_score:
                    sc = scores.get(hid)
                    if sc is None or (lo is not None and sc < lo) or (hi is not None and sc > hi):
                        continue
                # スコアで絞ったときは点数の高い順、それ以外は新しく走った順
                cands.append(((scores.get(hid), d) if by_score else (d,), hid))
            cands.sort(reverse=True)
            total = len(cands)
            ids = [hid for _, hid in cands[(page - 1) * PER_PAGE: page * PER_PAGE]]
            order = {hid: i for i, hid in enumerate(ids)}
            cond = Horse.id.in_(ids or [-1])
            offset = 0
        else:
            sub = latest.subquery()
            total = session.exec(select(func.count()).select_from(sub)).one()
            cond = Horse.id.in_(select(sub.c.hid))
            offset = (page - 1) * PER_PAGE
        rows = session.exec(
            select(Horse, Race).join(Race, Race.id == Horse.race_id).where(cond)
            .order_by(Race.date.desc(), Race.venue, Race.race_number, Horse.name)
            .offset(offset).limit(PER_PAGE)
        ).all()
        if style or by_score:
            rows = sorted(rows, key=lambda hr: order.get(hr[0].id, 0))   # 上で決めた順に並べ直す
        totals = scores if by_score else _ratings_for(session, [r for _, r in rows])
        horse_list = [{
            "id": h.id, "name": h.name, "race_id": h.race_id,
            "race_label": race_label(r), "race_date": r.date,
            "running_style": _style(h, r.date, idx), "memo_tag": h.memo_tag,
            "score": totals.get(h.id), "odds": h.odds,
        } for h, r in rows]

    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    return templates.TemplateResponse("horses_list.html", {
        "request": request, "horses": horse_list, "style": style, "q": q,
        "smin": smin.strip(), "smax": smax.strip(),
        "page": min(page, pages), "pages": pages, "total": total,
    })

@router.get("/horses/compare")
def horses_compare(request: Request, names: list[str] = Query(default=[])):
    if len(names) > 18:
        names = names[:18]

    with Session(engine) as session:
        hist = _histories(session, names)
        horse_histories = [{"name": n, "history": hist[n]} for n in names]

    return templates.TemplateResponse("horses_compare.html", {
        "request": request, "horse_histories": horse_histories,
    })