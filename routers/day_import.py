from fastapi import APIRouter, Request, Form, UploadFile, File
from sqlmodel import Session, select

from database import engine
from models import Race, Horse
from scoring import calculate_score_from_past_races
from templates import templates
from parsing import age_category_from_sex_age
from day_data import parse_day_text, guess_running_style, scorable_past_races

router = APIRouter()


def _render(request: Request, **context):
    base = {"request": request, "raw_text": "", "error": "", "errors": [], "results": None}
    base.update(context)
    return templates.TemplateResponse("day_import.html", base)


@router.get("/day-import")
def day_import_page(request: Request):
    return _render(request)


@router.post("/day-import")
async def day_import(
    request: Request,
    raw_text: str = Form(""),
    overwrite: str = Form(""),
    upload: UploadFile | None = File(None),
):
    text = raw_text
    if upload is not None and upload.filename:
        content = await upload.read()
        text = content.decode("utf-8-sig", errors="replace")

    if not text.strip():
        return _render(request, error="テキストを貼り付けるか、ファイルを選んでください。")

    day = parse_day_text(text)
    if not day["date"] or not day["venue"]:
        return _render(request, raw_text=text, errors=day["errors"],
                       error="1行目付近に「D|日付|競馬場」の行が必要です。")
    if not day["races"]:
        return _render(request, raw_text=text, errors=day["errors"],
                       error="R行(レース)が1つも見つかりませんでした。")

    results = []
    with Session(engine) as session:
        for r in day["races"]:
            if r["number"] is None or r["distance"] is None:
                continue

            existing = session.exec(
                select(Race).where(
                    Race.date == day["date"],
                    Race.venue == day["venue"],
                    Race.race_number == r["number"],
                )
            ).first()

            if existing and not overwrite:
                results.append({"race_id": existing.id, "label": f"{r['number']}R {r['name']}",
                                "status": "登録済みのため飛ばしました", "horses": []})
                continue

            if existing:
                race = existing
                for old in session.exec(select(Horse).where(Horse.race_id == race.id)).all():
                    session.delete(old)
                race.race_name = r["name"]
                race.surface = r["surface"]
                race.distance = r["distance"]
                status = "上書きしました"
            else:
                race = Race(
                    race_name=r["name"],
                    date=day["date"],
                    venue=day["venue"],
                    race_number=r["number"],
                    surface=r["surface"],
                    course_type="",
                    distance=r["distance"],
                    weather="",
                    track_condition="",
                )
                status = "新しく登録しました"
            session.add(race)
            session.commit()
            session.refresh(race)

            horse_rows = []
            for h in r["horses"]:
                age_category = age_category_from_sex_age(h["sex_age"])
                usable = scorable_past_races(h["past_races"])
                score_info = calculate_score_from_past_races(session, usable, age_category)
                running_style = guess_running_style(h["past_races"])

                memo_parts = [p for p in (h["sex_age"], h["jockey"],
                                          f"{h['weight']}kg" if h["weight"] else "") if p]
                horse = Horse(
                    race_id=race.id,
                    name=h["name"],
                    waku=h["waku"],
                    umaban=h["umaban"],
                    running_style=running_style,
                    memo_tag=" ".join(memo_parts),
                    past_performance_score=score_info["score"],
                    course_aptitude_score=5.0,
                    pace_score=5.0,
                )
                session.add(horse)
                horse_rows.append({
                    "umaban": h["umaban"],
                    "name": h["name"],
                    "running_style": running_style,
                    "score": score_info["score"],
                    "sample_count": score_info["sample_count"],
                    "past_count": len(h["past_races"]),
                })
            session.commit()

            results.append({"race_id": race.id, "label": f"{r['number']}R {r['name']}",
                            "status": status, "horses": horse_rows})

    return _render(request, results=results, errors=day["errors"],
                   day_label=f"{day['date']} {day['venue']}")