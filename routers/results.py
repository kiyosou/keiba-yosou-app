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
    with Session(engine, expire_on_commit=False) as session:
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
    with Session(engine, expire_on_commit=False) as session:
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
    with Session(engine, expire_on_commit=False) as session:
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
        with Session(engine, expire_on_commit=False) as session:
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
from picker import picker_months
from bets import (load_bets, parse_numbers, numbers_text, pairs_of, ai_tickets, settle,
                  load_payouts, load_my_bets, my_tickets, rate_text)


@router.post("/results/bets")
def save_bets(bet_win: str = Form(""), bet_umaren_a: str = Form(""), bet_umaren_b: str = Form(""),
              date: str = Form(""), venue: str = Form(""), hit: int = Form(0)):
    from rating_models import RatingSetting
    values = {"bet_win": bet_win, "bet_umaren_a": bet_umaren_a, "bet_umaren_b": bet_umaren_b}
    with Session(engine, expire_on_commit=False) as session:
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


def ai_settlements(session, bets, s, table, verdicts, no_rating) -> dict:
    """払戻金の入っている全レースの、AIの買い目の精算結果 {race_id: settle}。
    全レースのレーティングを計算するので重い。結果はしばらくキャッシュする
    (取り込み・設定の変更・買い方の変更をしたら読み直す)。"""
    import app_cache
    from rating_models import Payout
    from routers.rating import rate_race, RaceData

    def load():
        pay_ids = set(session.exec(select(Payout.race_id).distinct()).all()) - set(no_rating)
        if not pay_ids:
            return {}
        races = session.exec(select(Race).where(Race.id.in_(list(pay_ids)))).all()
        data = RaceData(session, races)
        payouts = load_payouts(session, list(pay_ids))
        out = {}
        for race in races:
            rated = rate_race(session, race, s, table, verdicts, data=data)
            rank_map = {i + 1: {"umaban": r["horse"].umaban} for i, r in enumerate(rated)}
            tickets = ai_tickets(rank_map, bets)
            if tickets and race.id in payouts:
                out[race.id] = settle(tickets, payouts[race.id])
        return out
    return app_cache.get("ai_settle", load)


def fixed_settlements(session, bets) -> dict:
    """記録しておいたAIの予想(順位)と今の買い方で、払戻金のあるレースを精算する {race_id: settle}。
    順位は記録したときのままなので、あとから設定や学習を変えても結果は変わらない。"""
    from snapshot import load_snapshots
    snaps = load_snapshots(session)
    payouts = load_payouts(session, list(snaps))
    out = {}
    for rid, ranking in snaps.items():
        if rid not in payouts:
            continue
        tickets = ai_tickets({h["rank"]: h for h in ranking}, bets)
        if tickets:
            out[rid] = settle(tickets, payouts[rid])
    return out


def my_settlements(session, race_ids: list[int]) -> dict:
    """自分の買い目の精算結果 {race_id: settle}(払戻金があるレースだけ)。"""
    mine = load_my_bets(session, race_ids)
    pay = load_payouts(session, list(mine))
    return {rid: settle(my_tickets(b), pay[rid]) for rid, b in mine.items() if rid in pay}


@router.get("/results/list")
def results_list(request: Request, date: str = "", venue: str = "", hit: int = 0):
    """取り込んだ結果を、日付 → 競馬場 の順に選んで見る。
    1〜3着、レーティング上位の着順、AIの買い目と自分の買い目の的中・回収率を出す。"""
    # 循環 import を避けるため、ここで読む
    from rating_models import HorseLive, MyBet
    from routers.rating import (ensure_settings, load_standard_table, load_verdicts, rate_race,
                                unrated_race_ids, RaceData)

    with Session(engine, expire_on_commit=False) as session:
        bets = load_bets(session)
        pairs = pairs_of(bets["umaren_a"], bets["umaren_b"])
        show_n = max([3] + bets["win"] + bets["umaren_a"] + bets["umaren_b"])

        # 結果があるレースだけを対象にする
        done_ids = set(session.exec(select(ActualResult.race_id).distinct()).all())
        done_ids |= set(session.exec(select(RaceResult.race_id).distinct()).all())
        races_all = session.exec(select(Race).where(Race.id.in_(list(done_ids)))).all() if done_ids else []
        dates = sorted({r.date for r in races_all}, reverse=True)
        if date not in dates:
            date = dates[0] if dates else ""
        day_races = [r for r in races_all if r.date == date]
        venues = sorted({r.venue for r in day_races})
        if venue not in venues:
            venue = venues[0] if venues else ""
        races = sorted([r for r in day_races if r.venue == venue], key=lambda r: r.race_number)
        data = RaceData(session, races)     # 表示するレースの分をまとめて読む

        s = ensure_settings(session)
        table = load_standard_table(session)
        verdicts = load_verdicts(session)
        no_rating = unrated_race_ids(session)
        ids = [r.id for r in races]
        payouts = load_payouts(session, ids)
        mine = load_my_bets(session, ids)
        from snapshot import load_snapshots
        snaps = load_snapshots(session, ids)      # 記録してあるAIの予想(順位)

        def ranked_horses(race, finishes, lives, data):
            rated = rate_race(session, race, s, table, verdicts, data=data)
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
            finishes = data.finishes(race)
            horses = data.horses.get(race.id, [])
            by_name = {h.name: h for h in horses}
            lives = data.lives
            times = {a.horse_name: a.time for a in data.actual.get(race.id, [])}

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

            top, ai, fixed = [], None, False
            if race.id in snaps:
                # 記録しておいた順位を使う(あとで設定を変えても変わらない)
                fixed = True
                ranked = []
                for h in snaps[race.id]:
                    info = horse_info(h["name"], finishes.get(h["name"]))
                    info["rank"] = h["rank"]
                    info["umaban"] = h["umaban"]
                    ranked.append(info)
            elif race.id not in no_rating and horses:
                ranked = ranked_horses(race, finishes, lives, data)
            else:
                ranked = []
            if ranked:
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

            memo = data.race_results.get(race.id)
            rows.append({
                "race": race, "podium": podium, "field_size": len(horses),
                "win_time": times.get(winner["name"], "") if winner else "",
                "top": top, "ai": ai, "me": me, "has_payout": pay is not None, "fixed": fixed,
                "memo": memo.review_memo if memo else "",
            })

        # ---- 回収率のまとめ(この日のこの場 / この日の全場 / この場の全期間 / 全期間) ----
        ai_all = ai_settlements(session, bets, s, table, verdicts, no_rating)
        fixed_all = fixed_settlements(session, bets)
        all_pay_ids = list(ai_all.keys()) + [rid for rid in session.exec(select(MyBet.race_id).distinct()).all()]
        my_all = my_settlements(session, list(set(all_pay_ids)))
        meta = {r.id: (r.date, r.venue) for r in races_all}
        scopes = [
            ("この日の" + venue, lambda d, v: d == date and v == venue),
            ("この日の全場", lambda d, v: d == date),
            (venue + "の全期間", lambda d, v: v == venue),
            ("全期間", lambda d, v: True),
        ]
        summary = []
        for label, keep in scopes:
            t_ai, t_me, t_fix = _new_total(), _new_total(), _new_total()
            for rid, res in ai_all.items():
                if rid in meta and keep(*meta[rid]):
                    _add_total(t_ai, res)
            for rid, res in fixed_all.items():
                if rid in meta and keep(*meta[rid]):
                    _add_total(t_fix, res)
            for rid, res in my_all.items():
                if rid in meta and keep(*meta[rid]):
                    _add_total(t_me, res)
            summary.append({"label": label, "fixed": _finish_total(t_fix), "ai": _finish_total(t_ai), "me": _finish_total(t_me)})
        # 自分が買ったレースだけで、AIと比べる(全期間)
        vs_all_ai, vs_all_me, vs_all_fixed = _new_total(), _new_total(), _new_total()
        for rid, res in my_all.items():
            if rid in ai_all:
                _add_total(vs_all_ai, ai_all[rid])
                _add_total(vs_all_me, res)
            if rid in fixed_all:
                _add_total(vs_all_fixed, fixed_all[rid])

    if hit:
        rows = [r for r in rows if (r["ai"] and r["ai"]["hit"]) or any(k["hit"] for k in (r["ai"] or {"kinds": {}})["kinds"].values())
                or (r["me"] and r["me"]["hit"])]

    return templates.TemplateResponse("results_list.html", {
        "request": request, "dates": dates[:10], "older_dates": dates[10:], "date": date,
        "months": picker_months([(r.date, r.venue) for r in races_all]),
        "venues": venues, "venue": venue, "rows": rows, "hit": hit,
        "bets": {k: numbers_text(v) for k, v in bets.items()}, "pairs": pairs,
        "ai_total": _finish_total(ai_total), "my_total": _finish_total(my_total),
        "vs_ai": _finish_total(vs_ai), "vs_me": _finish_total(vs_me),
        "summary": summary, "vs_all_ai": _finish_total(vs_all_ai), "vs_all_me": _finish_total(vs_all_me),
        "vs_all_fixed": _finish_total(vs_all_fixed), "has_fixed": bool(fixed_all),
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

    with Session(engine, expire_on_commit=False) as session:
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
    with Session(engine, expire_on_commit=False) as session:
        add_my_bets(session, race_id, kind, first, second, amount)
    return RedirectResponse(f"/rating/race/{race_id}#my-bets", status_code=303)


@router.post("/mybets/delete/{bet_id}")
def my_bet_delete(bet_id: int):
    from rating_models import MyBet
    with Session(engine, expire_on_commit=False) as session:
        bet = session.get(MyBet, bet_id)
        race_id = bet.race_id if bet else None
        if bet:
            session.delete(bet)
            session.commit()
    return RedirectResponse(f"/rating/race/{race_id}#my-bets" if race_id else "/rating", status_code=303)
