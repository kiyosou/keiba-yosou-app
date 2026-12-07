from fastapi import APIRouter, Request, Form
from fastapi.responses import RedirectResponse
from sqlmodel import Session, select

from database import engine
from models import Race, RaceResult, Horse, ActualResult
from scoring import race_label, get_predicted_ranking, calculate_race_level
from templates import templates
from parsing import parse_result_table
from routers.horses import get_all_horse_names

router = APIRouter()

@router.get("/results/input")
def result_input_page(request: Request):
    with Session(engine) as session:
        races = session.exec(select(Race)).all()
        horse_names = get_all_horse_names(session)
    race_options = [{"id": r.id, "label": race_label(r)} for r in races]
    return templates.TemplateResponse("result_input.html", {
        "request": request, "race_options": race_options, "horse_names": horse_names,
    })

@router.post("/results/add")
def add_result(
    race_id: int = Form(...),
    first_place: str = Form(...),
    second_place: str = Form(...),
    third_place: str = Form(...),
    review_memo: str = Form(""),
):
    with Session(engine) as session:
        ranking = get_predicted_ranking(race_id, session)
        hit_umaren = hit_umatan = hit_sanrenpuku = False

        if len(ranking) >= 2:
            top2 = ranking[:2]
            actual_top2 = {first_place, second_place}
            if set(top2) == actual_top2:
                hit_umaren = True
            if ranking[0] == first_place and ranking[1] == second_place:
                hit_umatan = True

        if len(ranking) >= 3:
            top3 = set(ranking[:3])
            actual_top3 = {first_place, second_place, third_place}
            if top3 == actual_top3:
                hit_sanrenpuku = True

        result = RaceResult(
            race_id=race_id, first_place=first_place,
            second_place=second_place, third_place=third_place,
            hit_umaren=hit_umaren, hit_umatan=hit_umatan, hit_sanrenpuku=hit_sanrenpuku,
            review_memo=review_memo,
        )   
        session.add(result)
        session.commit()
    return RedirectResponse(url="/results/input", status_code=303)

@router.get("/results/stats")
def results_stats(request: Request):
    with Session(engine) as session:
        results = session.exec(select(RaceResult)).all()

    total = len(results)
    umaren_hits = sum(1 for r in results if r.hit_umaren)
    umatan_hits = sum(1 for r in results if r.hit_umatan)
    sanrenpuku_hits = sum(1 for r in results if r.hit_sanrenpuku)

    def rate(hits: int) -> float:
        return round(hits / total * 100, 1) if total > 0 else 0.0

    return templates.TemplateResponse("stats.html", {
        "request": request, "total": total,
        "umaren_hits": umaren_hits, "umaren_rate": rate(umaren_hits),
        "umatan_hits": umatan_hits, "umatan_rate": rate(umatan_hits),
        "sanrenpuku_hits": sanrenpuku_hits, "sanrenpuku_rate": rate(sanrenpuku_hits),
    })

@router.get("/search")
def search_page(request: Request, q: str = ""):
    horse_matches = []
    memo_matches = []

    if q:
        with Session(engine) as session:
            horses = session.exec(select(Horse)).all()
            for h in horses:
                if q in h.name:
                    race = session.get(Race, h.race_id)
                    horse_matches.append({
                        "race_id": h.race_id,
                        "race_label": race_label(race) if race else "不明なレース",
                        "name": h.name,
                        "running_style": h.running_style,
                        "memo_tag": h.memo_tag,
                    })

            results = session.exec(select(RaceResult)).all()
            for r in results:
                if q in r.review_memo:
                    race = session.get(Race, r.race_id)
                    memo_matches.append({
                        "race_label": race_label(race) if race else "不明なレース",
                        "review_memo": r.review_memo,
                    })

    return templates.TemplateResponse("search.html", {
        "request": request, "q": q,
        "horse_matches": horse_matches, "memo_matches": memo_matches,
    })

# ---------------------------------------------------------------------------
# 結果一覧: AIの買い目(レーティングの順位で決めた買い方)と、自分の買い目の対決
# ---------------------------------------------------------------------------
from bets import (load_bets, parse_numbers, numbers_text, pairs_of, ai_tickets, settle,
                  load_payouts, load_my_bets, my_tickets, rate_text)


@router.post("/results/bets")
def save_bets(bet_win: str = Form(""), bet_umaren_a: str = Form(""), bet_umaren_b: str = Form(""),
              date: str = Form(""), venue: str = Form(""), hit: int = Form(0)):
    from rating_models import RatingSetting
    values = {"bet_win": bet_win, "bet_umaren_a": bet_umaren_a, "bet_umaren_b": bet_umaren_b}
    with Session(engine) as session:
        load_bets(session)
        for key, text in values.items():
            row = session.get(RatingSetting, key)
            row.text = numbers_text(parse_numbers(text))
            session.add(row)
        session.commit()
    url = f"/results/list?date={date}&venue={venue}" + ("&hit=1" if hit else "")
    return RedirectResponse(url, status_code=303)


def _new_total():
    return {"races": 0, "invest": 0, "return": 0, "hit_races": 0, "win_hits": 0, "umaren_hits": 0}


def _add_total(total: dict, res: dict):
    """精算結果(settle)を合計に足す。払戻金がまだ無いレースは数えない。"""
    if res["return"] is None or not res["invest"]:
        return
    total["races"] += 1
    total["invest"] += res["invest"]
    total["return"] += res["return"]
    total["hit_races"] += 1 if res["hit"] else 0
    total["win_hits"] += 1 if res["kinds"].get("単勝", {}).get("hit") else 0
    total["umaren_hits"] += 1 if res["kinds"].get("馬連", {}).get("hit") else 0


def _finish_total(total: dict) -> dict:
    total["rate"] = rate_text(total["invest"], total["return"])
    total["profit"] = total["return"] - total["invest"]
    return total


@router.get("/results/list")
def results_list(request: Request, date: str = "", venue: str = "", hit: int = 0):
    """取り込んだ結果を、日付 → 競馬場 の順に選んで見る。
    1〜3着、レーティング上位の着順、AIの買い目と自分の買い目の的中・回収率を出す。"""
    # 循環 import を避けるため、ここで読む
    from rating_models import HorseLive, MyBet
    from routers.rating import (ensure_settings, load_standard_table, load_verdicts, rate_race,
                                finishes_for_race, unrated_race_ids)

    with Session(engine) as session:
        bets = load_bets(session)
        pairs = pairs_of(bets["umaren_a"], bets["umaren_b"])
        show_n = max([3] + bets["win"] + bets["umaren_a"] + bets["umaren_b"])

        # 結果があるレースだけを対象にする
        done_ids = set(session.exec(select(ActualResult.race_id)).all())
        done_ids |= set(session.exec(select(RaceResult.race_id)).all())
        races_all = session.exec(select(Race).where(Race.id.in_(list(done_ids)))).all() if done_ids else []
        dates = sorted({r.date for r in races_all}, reverse=True)
        if date not in dates:
            date = dates[0] if dates else ""
        day_races = [r for r in races_all if r.date == date]
        venues = sorted({r.venue for r in day_races})
        if venue not in venues:
            venue = venues[0] if venues else ""
        races = sorted([r for r in day_races if r.venue == venue], key=lambda r: r.race_number)

        s = ensure_settings(session)
        table = load_standard_table(session)
        verdicts = load_verdicts(session)
        no_rating = unrated_race_ids(session)
        ids = [r.id for r in races]
        payouts = load_payouts(session, ids)
        mine = load_my_bets(session, ids)

        def ranked_horses(race, finishes, by_name, lives):
            rated = rate_race(session, race, s, table, verdicts)
            out = []
            for i, r in enumerate(rated):
                h = r["horse"]
                live = lives.get(h.id)
                out.append({"rank": i + 1, "name": h.name, "umaban": h.umaban, "waku": h.waku,
                            "popularity": live.popularity if live else None,
                            "finish": finishes.get(h.name)})
            return out

        rows = []
        ai_total, my_total = _new_total(), _new_total()
        vs_ai, vs_me = _new_total(), _new_total()        # 自分が買ったレースだけで比べる
        for race in races:
            finishes = finishes_for_race(session, race)
            horses = session.exec(select(Horse).where(Horse.race_id == race.id)).all()
            by_name = {h.name: h for h in horses}
            hids = [h.id for h in horses]
            lives = {l.horse_id: l for l in session.exec(select(HorseLive).where(HorseLive.horse_id.in_(hids))).all()} if hids else {}
            times = {a.horse_name: a.time for a in session.exec(
                select(ActualResult).where(ActualResult.race_id == race.id)).all()}

            def horse_info(name, finish=None):
                h = by_name.get(name)
                live = lives.get(h.id) if h else None
                return {"name": name, "umaban": h.umaban if h else None, "waku": h.waku if h else None,
                        "popularity": live.popularity if live else None, "finish": finish}

            podium = []
            for pos in (1, 2, 3):
                for n in [n for n, f in finishes.items() if f == pos]:
                    podium.append(horse_info(n, pos))
            winner = next((p for p in podium if p["finish"] == 1), None)
            pay = payouts.get(race.id)

            top, ai = [], None
            if race.id not in no_rating and horses:
                ranked = ranked_horses(race, finishes, by_name, lives)
                top = ranked[:show_n]
                tickets = ai_tickets({h["rank"]: h for h in ranked}, bets)
                if tickets:
                    ai = settle(tickets, pay)
                    ai["tickets"] = tickets
                    # 払戻金がまだ無いときは着順で的中だけ判定する
                    if pay is None:
                        win_set = {str(h["umaban"]) for h in ranked if h["finish"] == 1}
                        top2 = sorted(h["umaban"] for h in ranked if h["finish"] in (1, 2) and h["umaban"])
                        q = "-".join(str(n) for n in top2) if len(top2) == 2 else ""
                        for k in ai["kinds"]:
                            ai["kinds"][k]["hit"] = any(t["kind"] == k and (t["combo"] in win_set if k == "単勝" else t["combo"] == q)
                                                        for t in tickets)
                    _add_total(ai_total, ai)

            me = None
            if mine.get(race.id):
                me = settle(my_tickets(mine[race.id]), pay)
                me["bets"] = mine[race.id]
                _add_total(my_total, me)
                if ai:
                    _add_total(vs_ai, ai)
                    _add_total(vs_me, me)

            memo = session.exec(select(RaceResult).where(RaceResult.race_id == race.id)).first()
            rows.append({
                "race": race, "podium": podium, "field_size": len(horses),
                "win_time": times.get(winner["name"], "") if winner else "",
                "top": top, "ai": ai, "me": me, "has_payout": pay is not None,
                "memo": memo.review_memo if memo else "",
            })

        # 全期間の対決(自分が買ったレースだけ。AIも同じレースで比べる)
        all_ai, all_me = _new_total(), _new_total()
        my_race_ids = sorted(set(session.exec(select(MyBet.race_id)).all()))
        if my_race_ids:
            all_pay = load_payouts(session, my_race_ids)
            all_mine = load_my_bets(session, my_race_ids)
            for rid in my_race_ids:
                race = session.get(Race, rid)
                if not race or rid not in all_pay:
                    continue
                m = settle(my_tickets(all_mine[rid]), all_pay[rid])
                _add_total(all_me, m)
                if rid in no_rating:
                    continue
                finishes = finishes_for_race(session, race)
                hs = session.exec(select(Horse).where(Horse.race_id == rid)).all()
                ranked = ranked_horses(race, finishes, {h.name: h for h in hs}, {})
                t = ai_tickets({h["rank"]: h for h in ranked}, bets)
                if t:
                    _add_total(all_ai, settle(t, all_pay[rid]))

    if hit:
        rows = [r for r in rows if (r["ai"] and r["ai"]["hit"]) or any(k["hit"] for k in (r["ai"] or {"kinds": {}})["kinds"].values())
                or (r["me"] and r["me"]["hit"])]

    return templates.TemplateResponse("results_list.html", {
        "request": request, "dates": dates[:10], "older_dates": dates[10:], "date": date,
        "venues": venues, "venue": venue, "rows": rows, "hit": hit,
        "bets": {k: numbers_text(v) for k, v in bets.items()}, "pairs": pairs,
        "ai_total": _finish_total(ai_total), "my_total": _finish_total(my_total),
        "vs_ai": _finish_total(vs_ai), "vs_me": _finish_total(vs_me),
        "all_ai": _finish_total(all_ai), "all_me": _finish_total(all_me),
        "has_payouts": any(r["has_payout"] for r in rows),
    })

@router.get("/results/paste/{race_id}")
def result_paste_page(request: Request, race_id: int):
    return templates.TemplateResponse("result_paste.html", {
        "request": request, "race_id": race_id, "entries": None, "raw_text": "",
    })

@router.post("/results/paste/{race_id}")
def result_paste_parse(request: Request, race_id: int, raw_text: str = Form(...)):
    entries = parse_result_table(raw_text)
    return templates.TemplateResponse("result_paste.html", {
        "request": request, "race_id": race_id, "entries": entries, "raw_text": raw_text,
    })

@router.post("/results/paste-confirm/{race_id}")
async def result_paste_confirm(race_id: int, request: Request):
    form = await request.form()
    count = int(form.get("count", 0))

    with Session(engine) as session:
        race = session.get(Race, race_id)
        for i in range(count):
            name = form.get(f"name_{i}")
            if not name:
                continue
            actual = ActualResult(
                race_id=race_id,
                horse_name=name,
                finish_position=int(form.get(f"finish_position_{i}") or 0),
                time=form.get(f"time_{i}", ""),
                corner_positions=form.get(f"corner_positions_{i}", ""),
                final_3f=form.get(f"final_3f_{i}", ""),
                weight=form.get(f"weight_{i}", ""),
            )
            session.add(actual)
        session.commit()

        race_level = None
        winner_time = form.get("time_0", "")
        if race and winner_time:
            race_level = calculate_race_level(session, race, winner_time)

    return templates.TemplateResponse("result_paste_done.html", {
        "request": request, "race_id": race_id, "race_level": race_level,
    })

# ---------------------------------------------------------------------------
# 自分の買い目(レーティングのレース画面から登録する)
# ---------------------------------------------------------------------------
@router.post("/mybets/{race_id}/add")
def my_bet_add(race_id: int, kind: str = Form("単勝"), first: str = Form(""), second: str = Form(""),
               amount: int = Form(100)):
    from bets import add_my_bets
    with Session(engine) as session:
        add_my_bets(session, race_id, kind, first, second, amount)
    return RedirectResponse(f"/rating/race/{race_id}#my-bets", status_code=303)


@router.post("/mybets/delete/{bet_id}")
def my_bet_delete(bet_id: int):
    from rating_models import MyBet
    with Session(engine) as session:
        bet = session.get(MyBet, bet_id)
        race_id = bet.race_id if bet else None
        if bet:
            session.delete(bet)
            session.commit()
    return RedirectResponse(f"/rating/race/{race_id}#my-bets" if race_id else "/rating", status_code=303)
