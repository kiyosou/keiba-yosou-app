"""コース傾向: 競馬場・芝ダート・距離ごとに、枠と脚質の3着内率を出す。

・取り込んだ結果(ActualResult)すべてを使う(障害は除く)
・枠: 内(1〜2枠)・中(3〜6枠)・外(7〜8枠)
・脚質: そのレースで実際に走った位置(最初のコーナーの通過順)で決める
"""
import re

import course_master as CM
from fastapi import APIRouter, Request
from sqlmodel import Session, select

from database import engine
from models import Race, Horse, ActualResult
from parsing import infer_running_style
from templates import templates
import app_cache

router = APIRouter()

WAKU_GROUPS = [("内", (1, 2)), ("中", (3, 4, 5, 6)), ("外", (7, 8))]
STYLES = ["逃げ", "先行", "差し", "追込"]
MIN_RUNS = 20       # これより少ない頭数の数字は、あてにならないので薄く出す


def surface_group(surface: str) -> str:
    return "ダート" if (surface or "").startswith("ダ") else "芝"


def _empty():
    return {"runs": 0, "top3": 0}


def _add(cell: dict, top3: bool):
    cell["runs"] += 1
    cell["top3"] += 1 if top3 else 0


def build_stats(session) -> dict:
    """{競馬場: {(芝/ダート, 距離): 集計}}。集計は全体・枠・脚質ごとの「頭数・3着以内の数」。"""
    races = {r.id: r for r in session.exec(select(Race)).all()
             if "障害" not in (r.race_name or "") and (r.surface or "")[:1] in ("芝", "ダ")}
    wakus = {(h.race_id, h.name): h.waku for h in session.exec(
        select(Horse.race_id, Horse.name, Horse.waku)).all()}
    stats: dict = {}
    seen_races: dict = {}
    for a in session.exec(select(ActualResult.race_id, ActualResult.horse_name, ActualResult.finish_position,
                                 ActualResult.corner_positions)).all():
        race = races.get(a.race_id)
        if not race or not a.finish_position or a.finish_position >= 90:     # 中止・除外などは数えない
            continue
        key = (surface_group(race.surface), race.distance)
        venue = stats.setdefault(race.venue, {})
        for k in (key, (key[0], "全体")):
            c = venue.setdefault(k, {"races": set(), "all": _empty(),
                                     "waku": {g: _empty() for g, _ in WAKU_GROUPS},
                                     "style": {s: _empty() for s in STYLES}})
            c["races"].add(race.id)
            top3 = a.finish_position <= 3
            _add(c["all"], top3)
            w = wakus.get((a.race_id, a.horse_name))
            for g, nums in WAKU_GROUPS:
                if w in nums:
                    _add(c["waku"][g], top3)
            nums = [int(n) for n in re.findall(r"\d+", a.corner_positions or "")]
            if nums:
                _add(c["style"][infer_running_style(nums[0])], top3)
    return stats


def _rate(cell: dict) -> float | None:
    return cell["top3"] * 100 / cell["runs"] if cell["runs"] else None


@router.get("/course")
def course_page(request: Request, venue: str = ""):
    with Session(engine, expire_on_commit=False) as session:
        stats = app_cache.get("course_stats", lambda: build_stats(session))
    venues = sorted(stats)
    if venue not in venues:
        venue = venues[0] if venues else ""
    rows = []
    for (surface, dist), c in sorted(stats.get(venue, {}).items(),
                                     key=lambda kv: (kv[0][0], kv[0][1] != "全体", kv[0][1] if kv[0][1] != "全体" else 0)):
        base = _rate(c["all"])
        cells = []
        for name, cell in list(c["waku"].items()) + list(c["style"].items()):
            r = _rate(cell)
            mark = ""
            if r is not None and cell["runs"] >= MIN_RUNS and base is not None:
                if r >= base + 8:
                    mark = "good"
                elif r <= base - 8:
                    mark = "bad"
            cells.append({"name": name, "rate": r, "runs": cell["runs"], "mark": mark,
                          "few": cell["runs"] < MIN_RUNS})
        if dist == "全体":
            v = CM.VENUES.get(venue, {})
            chips = [f"{v['turn']}回り", v["slope"]] if v else []
        else:
            info = CM.course_info(venue, surface, dist)
            chips = [c for c in info["chips"] if not c.endswith("回り") or c in ("内回り", "外回り")
                     ] if info["chips"] else []
            chips = [c for c in chips if c not in ("急坂", "坂あり", "平坦")]
        rows.append({"surface": surface, "dist": dist, "n_races": len(c["races"]), "base": base, "cells": cells,
                     "chips": chips})
    return templates.TemplateResponse("course.html", {
        "request": request, "venues": venues, "venue": venue, "rows": rows,
        "heads": [g for g, _ in WAKU_GROUPS] + STYLES,
    })
