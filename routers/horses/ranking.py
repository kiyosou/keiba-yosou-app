from fastapi import APIRouter, Request
from sqlmodel import Session, select

from database import engine
from models import Race, Horse
from scoring import race_label, calculate_score
from templates import templates

router = APIRouter()

@router.get("/horses/ranking-page/{race_id}")
def ranking_page(
    request: Request, race_id: int,
    back_date: str = "", venue: str = "", surface: str = "",
    min_distance: str = "", max_distance: str = "",
):
    with Session(engine, expire_on_commit=False) as session:
        race = session.get(Race, race_id)
        horses = session.exec(select(Horse).where(Horse.race_id == race_id)).all()
        rated = {}
        finishes = {}
        if race:
            # レーティング(能力値+加減点)で並べる。脚質も、出走表に無ければ走りの記録(前走の通過順)から出す
            from routers.rating import ensure_settings, load_standard_table, load_verdicts, rate_race
            try:
                rows = rate_race(session, race, ensure_settings(session), load_standard_table(session),
                                 load_verdicts(session))
                rated = {r["horse"].id: r for r in rows}
            except Exception:
                rated = {}
            from routers.rating import finishes_for_race
            finishes = finishes_for_race(session, race)   # 結果があれば着順も出す
        # 同じ日のレース(前後のレース・レース番号・ほかの場)へのリンク
        same_day, prev_race, next_race, other_venues = [], None, None, []
        if race:
            all_day = session.exec(select(Race).where(Race.date == race.date)
                                   .order_by(Race.venue, Race.race_number)).all()
            same_day = [r for r in all_day if r.venue == race.venue]
            idx = [r.id for r in same_day].index(race.id)
            prev_race = same_day[idx - 1] if idx > 0 else None
            next_race = same_day[idx + 1] if idx + 1 < len(same_day) else None
            others = [o for o in all_day if o.venue != race.venue]
            for v in sorted({o.venue for o in others}):
                cands = [o for o in others if o.venue == v]
                other_venues.append(min(cands, key=lambda o: abs(o.race_number - race.race_number)))
        horse_list = []
        for h in horses:
            r = rated.get(h.id)
            style = h.running_style if h.running_style in ("逃げ", "先行", "差し", "追込") else ""
            if r and not style:
                style = r["entry"].get("running_style") or ""
            horse_list.append({
                "id": h.id,
                "name": h.name,
                "waku": h.waku,
                "umaban": h.umaban,
                "score": r["total"] if r else calculate_score(h),
                "odds": h.odds,
                "running_style": style or "不明",
                "memo_tag": h.memo_tag,
                "rated": r is not None,
                "finish": finishes.get(h.name),
            })
        horse_list.sort(key=lambda x: x["score"], reverse=True)

    # レースを移っても「レース一覧に戻る」の行き先を保てるように、受け取った条件を引き継ぐ
    from urllib.parse import urlencode
    keep = urlencode({k: v for k, v in (("back_date", back_date), ("venue", venue), ("surface", surface),
                                        ("min_distance", min_distance), ("max_distance", max_distance)) if v})
    back_url = ""
    if not back_date and race:
        back_date = race.date
        venue = venue or race.venue
    if back_date:
        params = []
        if venue:
            params.append(f"venue={venue}")
        if surface:
            params.append(f"surface={surface}")
        if min_distance:
            params.append(f"min_distance={min_distance}")
        if max_distance:
            params.append(f"max_distance={max_distance}")
        back_url = f"/races/{back_date}" + ("?" + "&".join(params) if params else "")

    return templates.TemplateResponse("ranking.html", {
        "request": request, "horses": horse_list,
        "race_label": race_label(race) if race else "",
        "race_id": race_id, "back_url": back_url,
        "has_finish": bool(finishes), "race": race, "same_day": same_day, "prev_race": prev_race,
        "next_race": next_race, "other_venues": other_venues, "keep": ("?" + keep) if keep else "",
    })