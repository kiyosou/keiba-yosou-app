from race_presets import RACE_NAME_PRESETS
from fastapi import APIRouter, Request, Form
from fastapi.responses import RedirectResponse
from picker import picker_months
from sqlmodel import Session, select

from database import engine
from models import Race, Horse, RaceResult, TrackBias
from scoring import race_label
from templates import templates

router = APIRouter()

@router.get("/races/add")
def race_add_page(request: Request):
    return templates.TemplateResponse("race_add.html", {
        "request": request, "race_name_presets": RACE_NAME_PRESETS,
    })

@router.post("/races/add")
def add_race(
    race_name: str = Form(...),
    date: str = Form(...),
    venue: str = Form(...),
    race_number: int = Form(...),
    surface: str = Form(...),
    distance: int = Form(...),
    course_type: str = Form(""),
    weather: str = Form(...),
    track_condition: str = Form(...),
):
    race = Race(
        race_name=race_name, date=date, venue=venue, race_number=race_number,
        surface=surface, distance=distance, course_type=course_type,
        weather=weather, track_condition=track_condition,
    )
    with Session(engine) as session:
        session.add(race)
        session.commit()
    return RedirectResponse(url="/", status_code=303)

@router.get("/races")
def races_dates(request: Request, venue: str = ""):
    """レース一覧は、いちばん新しい開催日の画面を開いて、日にち・場を選ぶカレンダーを最初から出しておく。"""
    with Session(engine) as session:
        latest = session.exec(select(Race.date).order_by(Race.date.desc())).first()
    if latest:
        return RedirectResponse(f"/races/{latest}?" + (f"venue={venue}&" if venue else "") + "pick=1", status_code=303)
    with Session(engine) as session:
        races = session.exec(select(Race)).all()

    venues = sorted(set(r.venue for r in races))
    filtered = [r for r in races if r.venue == venue] if venue else races
    dates = sorted(set(r.date for r in filtered), reverse=True)
    date_list = [{"date": d, "venues": sorted(set(r.venue for r in filtered if r.date == d))} for d in dates]

    return templates.TemplateResponse("race_dates.html", {
        "request": request, "dates": date_list, "venues": venues, "selected_venue": venue,
    })


@router.get("/races/{date}")
def races_by_date(request: Request, date: str, venue: str = "", pick: int = 0):
    """その日のレース一覧。開催場をボタンで切り替えて、選んだ場の1〜12Rを出す。"""
    with Session(engine) as session:
        races = session.exec(select(Race).where(Race.date == date)).all()
        day_venues = sorted(set(r.venue for r in races))
        if venue not in day_venues:
            venue = day_venues[0] if day_venues else ""

        selected = sorted([r for r in races if r.venue == venue], key=lambda r: r.race_number)
        # レースの区分の印(レーティング一覧と同じ)。新馬戦など、レーティングを出さないレースには付けない
        from routers.rating import race_classes, unrated_race_ids
        import race_class as RCL
        skip = unrated_race_ids(session)
        classes, _ = race_classes(session, [r for r in selected if r.id not in skip])
        from rating_models import RaceTime
        times = {t.race_id: t.post_time for t in session.exec(
            select(RaceTime).where(RaceTime.race_id.in_([r.id for r in selected] or [-1]))).all()}
        race_list = [{"id": r.id, "number": r.race_number,
                      # 日付と競馬場は画面の上で選んでいるので、レース番号・レース名・コースだけ
                      "label": f"{r.race_number}R {RCL.GRADE_RE.sub('', r.race_name or '')}({r.surface}{r.distance}m)",
                      "cls": classes.get(r.id), "grade": RCL.grade_of(r.race_name),
                      "post_time": times.get(r.id, "")} for r in selected]

        bias = session.exec(
            select(TrackBias).where(TrackBias.date == date, TrackBias.venue == venue)
        ).first() if venue else None
        venue_bias = {"turf_bias": bias.turf_bias if bias else "", "dirt_bias": bias.dirt_bias if bias else ""}

        # 日にち・場の選択画面用と、前後の開催日
        pairs = session.exec(select(Race.date, Race.venue).distinct()).all()
        all_dates = sorted({d for d, _ in pairs})
    idx = all_dates.index(date) if date in all_dates else -1
    prev_date = all_dates[idx - 1] if idx > 0 else None
    next_date = all_dates[idx + 1] if 0 <= idx < len(all_dates) - 1 else None

    return templates.TemplateResponse("races.html", {
        "request": request, "races": race_list, "date": date, "venue": venue,
        "day_venues": day_venues, "venue_bias": venue_bias,
        "prev_date": prev_date, "next_date": next_date, "months": picker_months(pairs),
        "pick": bool(pick),
    })


@router.post("/races/{race_id}/delete")
def delete_race(race_id: int):
    with Session(engine) as session:
        race = session.get(Race, race_id)
        date = race.date if race else None

        horses = session.exec(select(Horse).where(Horse.race_id == race_id)).all()
        for h in horses:
            session.delete(h)

        results = session.exec(select(RaceResult).where(RaceResult.race_id == race_id)).all()
        for r in results:
            session.delete(r)

        if race:
            session.delete(race)

        session.commit()
    venue_q = f"?venue={race.venue}" if race else ""
    return RedirectResponse(url=f"/races/{date}{venue_q}" if date else "/races", status_code=303)

@router.get("/races/{race_id}/edit")
def race_edit_page(request: Request, race_id: int):
    with Session(engine) as session:
        race = session.get(Race, race_id)
    return templates.TemplateResponse("race_edit.html", {
        "request": request, "race": race, "race_name_presets": RACE_NAME_PRESETS,
    })

@router.post("/races/{race_id}/edit")
def race_edit_submit(
    race_id: int,
    race_name: str = Form(...),
    date: str = Form(...),
    venue: str = Form(...),
    race_number: int = Form(...),
    surface: str = Form(...),
    distance: int = Form(...),
    weather: str = Form(...),
    track_condition: str = Form(...),
):
    with Session(engine) as session:
        race = session.get(Race, race_id)
        if race:
            race.race_name = race_name
            race.date = date
            race.venue = venue
            race.race_number = race_number
            race.surface = surface
            race.distance = distance
            race.weather = weather
            race.track_condition = track_condition
            session.add(race)
            session.commit()
        return RedirectResponse(url=f"/races/{date}?venue={venue}", status_code=303)

@router.post("/races/{date}/bias/{venue}")
def save_track_bias(date: str, venue: str, turf_bias: str = Form(""), dirt_bias: str = Form("")):
    with Session(engine) as session:
        bias = session.exec(
            select(TrackBias).where(TrackBias.date == date, TrackBias.venue == venue)
        ).first()
        if bias:
            bias.turf_bias = turf_bias
            bias.dirt_bias = dirt_bias
        else:
            bias = TrackBias(date=date, venue=venue, turf_bias=turf_bias, dirt_bias=dirt_bias)
        session.add(bias)
        session.commit()
    return RedirectResponse(url=f"/races/{date}?venue={venue}", status_code=303)