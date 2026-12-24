"""特化AI(競馬場や条件にしぼったAI)。1つ目は中山AI。

画面: /tokka(特化AIを選ぶ)、/tokka/nakayama(いちばん新しい中山の開催へ)、/tokka/nakayama/{race_id}(レースの予想)
いつものレーティング(全場共通AI)の計算をそのまま使い、その上に中山の加点・減点を足す(nakayama_ai.py)。
"""
from datetime import date as _date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlmodel import Session, select

from database import engine
from models import Race
from templates import templates

router = APIRouter()


def _nakayama_day(session) -> str | None:
    """今日以降でいちばん近い中山の開催日。なければいちばん新しい中山の開催日。"""
    today = _date.today().isoformat()
    up = session.exec(select(Race.date).where(Race.venue == "中山", Race.date >= today)
                      .order_by(Race.date).limit(1)).first()
    if up:
        return up
    return session.exec(select(Race.date).where(Race.venue == "中山").order_by(Race.date.desc()).limit(1)).first()


@router.get("/tokka")
def tokka_select(request: Request):
    with Session(engine) as session:
        day = _nakayama_day(session)
    return templates.TemplateResponse("tokka_select.html", {"request": request, "nakayama_day": day})


@router.get("/tokka/nakayama")
def tokka_nakayama_latest(date: str = ""):
    with Session(engine) as session:
        day = date or _nakayama_day(session)
        race = None
        if day:
            race = session.exec(select(Race).where(Race.venue == "中山", Race.date == day)
                                .order_by(Race.race_number).limit(1)).first()
    if not race:
        return RedirectResponse("/tokka", status_code=303)
    return RedirectResponse(f"/tokka/nakayama/{race.id}", status_code=303)


@router.get("/tokka/nakayama/{race_id}")
def tokka_nakayama_race(request: Request, race_id: int):
    import nakayama_ai as NK
    from routers.rating import (RaceData, rate_race, ensure_settings, load_standard_table, day_bias,
                                finishes_for_race, unrated_race_ids)
    with Session(engine, expire_on_commit=False) as session:
        race = session.get(Race, race_id)
        if not race:
            return HTMLResponse("レースが見つかりません", status_code=404)
        if race.venue != "中山":
            return RedirectResponse(f"/rating/race/{race.id}", status_code=303)
        s = ensure_settings(session)
        data = RaceData(session, [race])
        rows = rate_race(session, race, s, load_standard_table(session), data=data)
        info = data.info.get(race.id)
        condition = info.condition if info and info.condition else ""
        bias = day_bias(session, race, data)
        nk = NK.score(rows, race, condition, bias)
        finishes = finishes_for_race(session, race, data)
        for r in nk:
            r["finish"] = finishes.get(r["horse"].name)
        hidden = unrated_race_ids(session) - {race.id}
        same_day = [r for r in session.exec(select(Race).where(Race.date == race.date, Race.venue == "中山")
                                            .order_by(Race.race_number)).all() if r.id not in hidden]
        ids = [r.id for r in same_day]
        idx = ids.index(race.id) if race.id in ids else 0
        prev_race = same_day[idx - 1] if idx > 0 else None
        next_race = same_day[idx + 1] if idx + 1 < len(same_day) else None
    note = NK.course_note(race.surface, race.distance)
    # 全場共通AIの1位が、中山AIでは何位か(大きく違うときだけ出す)
    diff = None
    top = next((r for r in nk if r["base_rank"] == 1), None)
    if top and top["nk_rank"] >= 3:
        reasons = [t["text"] for t in top["nk_tags"] if not t["plus"]]
        diff = {"umaban": top["horse"].umaban, "name": top["horse"].name, "rank": top["nk_rank"],
                "reasons": "・".join(reasons) or "ほかの馬の加点が大きい"}
    return templates.TemplateResponse("nakayama_race.html", {
        "request": request, "race": race, "condition": condition, "note": note, "rows": nk,
        "bias": bias, "has_finish": bool(finishes), "same_day": same_day,
        "prev_race": prev_race, "next_race": next_race, "diff": diff,
    })
