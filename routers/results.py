from urllib.parse import urlencode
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
def results_stats(request: Request, src: str = "fixed", full: int = 0, frozen: int = -1, kind: str = "単勝",
                  bk: str = "", l1: str = "", l2: str = "", l3: str = "", page: str = "stats"):
    """的中率: AIの予想(1位・買い方どおりの単勝・馬連)が、条件ごとにどれくらい当たっているか。
    src=fixed … 予想を固定したレース(あとで設定を変えても変わらない)
    src=now … 今の設定で全レース(「計算する」を押して計算したとき) / src=me … 自分の買い目。
    kind … 条件ごとの表で見る買い方。単勝 / 馬連(買い方の設定どおり) / custom(自分で作る買い目。AIの予想のときだけ)
    bk, l1〜l3 … custom のときの券種と、1頭目〜3頭目のレーティングの順位(「1」「2,3」「2-6」など)。"""
    from rating_models import Payout, RaceInfo, MyBet
    from snapshot import load_snapshots
    from rating import class_key
    with Session(engine, expire_on_commit=False) as session:
        bets = load_bets(session)
        snaps = load_snapshots(session)
        races = {r.id: r for r in session.exec(select(Race)).all()}
        conds = dict(session.exec(select(RaceInfo.race_id, RaceInfo.condition)).all())
        pays: dict[int, dict] = {}
        for rid_, kind_, combo_, amount_ in session.exec(
                select(Payout.race_id, Payout.kind, Payout.combo, Payout.amount)
                .where(Payout.kind.in_(["単勝", "複勝", "ワイド", "馬連", "馬単", "3連複", "3連単"]))):
            pays.setdefault(rid_, {})[(kind_, combo_)] = amount_
        mine = load_my_bets(session, list(pays)) if src == "me" else {}

        # 全期間の回収率: AI(予想を固定) / AI(今の設定。重いので「計算する」を押したとき) / 自分
        import app_cache
        from routers.rating import ensure_settings, load_standard_table, load_verdicts, unrated_race_ids
        # 全レース分は重いので、しばらく使い回す(買い方を変えたときは設定の保存で捨てられる)
        fixed_all = app_cache.get("fixed_all", lambda: fixed_settlements(session, bets))
        import site_mode
        if full and not site_mode.READ_ONLY:      # 全レースを計算し直すのは重いので、Render(見るだけ)ではしない
            no_rating = unrated_race_ids(session)
            ai_full = ai_settlements(session, bets, ensure_settings(session), load_standard_table(session),
                                     load_verdicts(session), no_rating)
        else:
            ai_full = app_cache.peek("ai_settle")
        my_ids = list(session.exec(select(MyBet.race_id).distinct()).all())
        my_all = my_settlements(session, my_ids)
        skip = unrated_race_ids(session)      # 新馬・障害はレーティングを出さないので記録できない
        n_unfrozen = len([r for r in pays if r not in snaps and r not in skip])
    venue_names = ["札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉"]
    total_rows = []
    for label, keep in [("全期間", lambda v: True)] + [(v, (lambda vv: lambda v: v == vv)(v)) for v in venue_names]:
        t_fix, t_ai, t_me = _new_total(), _new_total(), _new_total()
        for src_all, tot in ((fixed_all, t_fix), (ai_full or {}, t_ai), (my_all, t_me)):
            for rid, res in src_all.items():
                if rid in races and keep(races[rid].venue):
                    _add_total(tot, res)
        if label == "全期間" or t_fix["races"] or t_ai["races"] or t_me["races"]:
            total_rows.append({"label": label, "fixed": _finish_total(t_fix),
                               "ai": _finish_total(t_ai) if ai_full is not None else None, "me": _finish_total(t_me)})
    vs_fix, vs_ai, vs_me = _new_total(), _new_total(), _new_total()
    for rid, res in my_all.items():
        _add_total(vs_me, res)
        if rid in fixed_all:
            _add_total(vs_fix, fixed_all[rid])
        if ai_full and rid in ai_full:
            _add_total(vs_ai, ai_full[rid])
    vs_row = {"label": "自分が買ったレースだけ", "fixed": _finish_total(vs_fix),
              "ai": _finish_total(vs_ai) if ai_full is not None else None, "me": _finish_total(vs_me)}

    CLASS_NAME = {"shinba": "新馬", "misho": "未勝利", "1win": "1勝クラス", "2win": "2勝クラス", "3win": "3勝クラス",
                  "open": "オープン", "listed": "オープン", "g3": "重賞", "g2": "重賞", "g1": "重賞"}

    def dist_band(d):
        return "〜1400m" if d <= 1400 else ("1500〜1800m" if d <= 1800 else ("1900〜2200m" if d <= 2200 else "2300m〜"))

    KINDS = ("単勝", "馬連", "custom")
    if page == "bets":
        # 買い目を試す画面: いつも自分で作る買い目。中身が無ければ初期の形
        if src == "me":
            src = "fixed"
        if not custom_spec(bk, [l1, l2, l3]):
            bk, l1, l2, l3 = "3連複", "1", "2,3", "2-6"
        kind = "custom"
    elif kind == "custom":
        # 自分で作る買い目は「買い目を試す」画面で見る
        q = urlencode({"src": src, "kind": "custom", "bk": bk, "l1": l1, "l2": l2, "l3": l3})
        return RedirectResponse(f"/results/bets?{q}", status_code=303)
    if kind not in KINDS or src == "me":
        kind = "単勝" if kind not in ("単勝", "馬連") else kind
    spec = custom_spec(bk, [l1, l2, l3]) if kind == "custom" else None
    if kind == "custom" and not spec:
        kind = "単勝"
    if spec:
        spec["preset"] = next((lb for lb, k, legs in BET_PRESETS
                               if k == spec["kind"] and [parse_numbers(x) for x in legs] == spec["legs"]), "")

    def new_row():
        return {"races": 0, "top1_win": 0, "top1_in3": 0,
                "kinds": {k: {"races": 0, "hits": 0, "invest": 0, "return": 0} for k in KINDS}}

    if src == "now":
        import app_cache as _ac
        rank_src = _ac.peek("ai_rank") if ai_full is not None else None
    else:
        rank_src = snaps
    rank_src = rank_src or {}
    groups = {"全体": {}, "レースの区分": {}, "競馬場": {}, "芝・ダート": {}, "距離": {}, "クラス": {}}
    # レースの区分: 記録した順位と、そのレースのオッズ(確定)で判定する
    import race_class as RCL
    with Session(engine) as session:
        odds_by_race: dict[int, dict] = {}
        for rid_, um, od in session.exec(select(Horse.race_id, Horse.umaban, Horse.odds)
                                         .where(Horse.race_id.in_(list(rank_src) or [-1]))).all():
            if um:
                odds_by_race.setdefault(rid_, {})[um] = od
    for rid, pay in pays.items():
        race = races.get(rid)
        if not race:
            continue
        if src == "me":
            tickets = my_tickets(mine.get(rid, []))
            ranking = None
        else:
            if rid not in rank_src:
                continue
            ranking = rank_src[rid]
            tickets = ai_tickets({h["rank"]: h for h in ranking}, bets)
        if not tickets:
            continue
        res = settle(tickets, pay)
        winner = next((c for (k, c) in pay if k == "単勝"), None)
        places = {c for (k, c) in pay if k == "複勝"}
        cls = CLASS_NAME.get(class_key(conds.get(rid) or race.race_name), "その他")
        cls_key = None
        if rid in rank_src:
            c = RCL.classify(rank_src[rid], odds_by_race.get(rid, {}))
            cls_key = f"{c['mark']} {c['label']}"
        cust = custom_bet(ranking, pay, spec) if (spec and ranking) else None
        keys = {"全体": "全体", "レースの区分": cls_key, "競馬場": race.venue, "芝・ダート": "ダート" if race.surface.startswith("ダ") else "芝",
                "距離": dist_band(race.distance or 0), "クラス": cls}
        for g, key in keys.items():
            if key is None:
                continue
            row = groups[g].setdefault(key, new_row())
            row["races"] += 1
            if ranking:
                top = str(ranking[0]["umaban"])
                row["top1_win"] += 1 if top == winner else 0
                row["top1_in3"] += 1 if top in places else 0
            for kd, k in res["kinds"].items():
                if kd not in row["kinds"]:
                    continue
                kk = row["kinds"][kd]
                kk["races"] += 1
                kk["hits"] += 1 if k["hit"] else 0
                kk["invest"] += k["invest"]
                kk["return"] += k["return"]
            if cust:
                inv, ret = cust
                kk = row["kinds"]["custom"]
                kk["races"] += 1
                kk["hits"] += 1 if ret else 0
                kk["invest"] += inv
                kk["return"] += ret

    def finish(row):
        n = row["races"]
        row["top1_win_rate"] = round(row["top1_win"] * 100 / n, 1) if n else None
        row["top1_in3_rate"] = round(row["top1_in3"] * 100 / n, 1) if n else None
        for kk in row["kinds"].values():
            kk["hit_rate"] = round(kk["hits"] * 100 / kk["races"], 1) if kk["races"] else None
            kk["rate"] = round(kk["return"] * 100 / kk["invest"]) if kk["invest"] else None
        return row

    order = {"レースの区分": [f"{RCL.CLASSES[k]['mark']} {RCL.CLASSES[k]['label']}" for k in RCL.ORDER],
             "競馬場": ["札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉"],
             "芝・ダート": ["芝", "ダート"], "距離": ["〜1400m", "1500〜1800m", "1900〜2200m", "2300m〜"],
             "クラス": ["新馬", "未勝利", "1勝クラス", "2勝クラス", "3勝クラス", "オープン", "重賞", "その他"]}
    tables = []
    for g, rows in groups.items():
        keys = [k for k in order.get(g, list(rows)) if k in rows]
        tables.append({"name": g, "rows": [(k, finish(rows[k])) for k in keys]})
    page_qs = ("&" + urlencode({"kind": "custom", "bk": bk, "l1": l1, "l2": l2, "l3": l3})) if page == "bets" else ""
    return templates.TemplateResponse("bets_test.html" if page == "bets" else "stats.html", {
        "request": request, "tables": tables, "src": src, "n_unfrozen": n_unfrozen,
        "total_rows": total_rows, "vs_row": vs_row, "frozen": frozen,
        "n_fixed": len(snaps), "now_ready": src != "now" or bool(rank_src),
        "bets": {k: numbers_text(v) for k, v in bets.items()},
        "kind": kind, "spec": spec, "presets": BET_PRESETS, "bet_kinds": CUSTOM_KINDS,
        "form": {"bk": bk or "3連複", "l1": l1 or "1", "l2": l2 or "2,3", "l3": l3 or "2-6"},
        "page_url": "/results/bets" if page == "bets" else "/results/stats", "page_qs": page_qs,
    })


@router.get("/results/bets")
def results_bets(request: Request, src: str = "fixed", full: int = 0,
                 bk: str = "", l1: str = "", l2: str = "", l3: str = ""):
    """買い目を試す: AIの順位で好きな券種・形の買い目を作って、過去の回収率を見る。"""
    return results_stats(request, src=src, full=full, frozen=-1, kind="custom",
                         bk=bk, l1=l1, l2=l2, l3=l3, page="bets")


# 自分で作る買い目 ------------------------------------------------------------
# 券種 → 選ぶ頭数・並び順を問うか
CUSTOM_KINDS = {"単勝": (1, True), "複勝": (1, False), "ワイド": (2, False), "馬連": (2, False),
                "馬単": (2, True), "3連複": (3, False), "3連単": (3, True)}
# よく使う形(的中率の画面にボタンで出す)
BET_PRESETS = [
    ("複勝 1位", "複勝", ["1"]),
    ("ワイド 1位-2〜4位", "ワイド", ["1", "2-4"]),
    ("馬単 1位→2〜4位", "馬単", ["1", "2-4"]),
    ("3連複F 1-23-2〜6", "3連複", ["1", "2,3", "2-6"]),
    ("3連複 1位軸 2〜6位流し", "3連複", ["1", "2-6", "2-6"]),
    ("3連単F 1→23→2〜6", "3連単", ["1", "2,3", "2-6"]),
]


def custom_spec(kind: str, legs: list[str]):
    """券種と、1頭目〜の順位の文字から {"kind", "legs": [[順位..], ..], "label", "points"} を作る。おかしければ None。"""
    if kind not in CUSTOM_KINDS:
        return None
    n, ordered = CUSTOM_KINDS[kind]
    parsed = [parse_numbers(t) for t in legs[:n]]
    if len(parsed) < n or not all(parsed):
        return None
    combos = _rank_combos(parsed, ordered)
    if not combos:
        return None
    label = kind + " " + (" → " if ordered else " - ").join(_ranks_label(x) for x in parsed)
    return {"kind": kind, "legs": parsed, "ordered": ordered, "combos": combos, "label": label, "points": len(combos)}


def _ranks_label(nums: list[int]) -> str:
    if len(nums) > 2 and nums == list(range(nums[0], nums[-1] + 1)):
        return f"{nums[0]}〜{nums[-1]}位"
    return "・".join(str(x) for x in nums) + "位"


def _rank_combos(legs: list[list[int]], ordered: bool) -> list[tuple]:
    """順位の組み合わせ(同じ馬は2回使わない)。並び順を問わない券種は重なりを1つにする。"""
    from itertools import product
    out, seen = [], set()
    for c in product(*legs):
        if len(set(c)) < len(c):
            continue
        key = c if ordered else frozenset(c)
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def custom_bet(ranking: list[dict], pay: dict, spec: dict):
    """記録した順位で spec の買い目を1点100円で買ったときの (投資, 払戻)。
    その券種の払戻金が入っていないレース(古いデータなど)や、頭数が足りず1点も作れないときは None。"""
    kind, ordered = spec["kind"], spec["ordered"]
    hits = {}
    for (k, c), amt in pay.items():
        if k == kind:
            nums = tuple(c.split("-"))
            hits[nums if ordered else frozenset(nums)] = amt
    if not hits:
        return None
    by_rank = {h["rank"]: str(h["umaban"]) for h in ranking if h.get("umaban")}
    inv = ret = 0
    for c in spec["combos"]:
        if not all(r in by_rank for r in c):
            continue
        nums = tuple(by_rank[r] for r in c)
        inv += 100
        ret += hits.get(nums if ordered else frozenset(nums), 0)
    return (inv, ret) if inv else None

@router.get("/search")
def search_page(request: Request, q: str = ""):
    horse_matches = []
    memo_matches = []

    if q:
        with Session(engine, expire_on_commit=False) as session:
            # Horse はレースごとの出走の行なので、馬名ごとに1行にまとめる(一番新しい出走を見せる)
            rows = session.exec(select(Horse, Race).join(Race, Race.id == Horse.race_id)
                                .where(Horse.name.contains(q))).all()
            by_name = {}
            for h, race in rows:
                d = by_name.setdefault(h.name, {"name": h.name, "runs": 0, "last": None, "style": ""})
                d["runs"] += 1
                key = (race.date, race.race_number)
                if d["last"] is None or key > d["last"][0]:
                    d["last"] = (key, h, race)
            # 脚質は、走りの記録に保存してある「一番新しい走りで実際に走った脚質」
            from rating_models import RunRecord
            last_style = {}
            if by_name:
                for name, date, style in session.exec(
                        select(RunRecord.horse_name, RunRecord.date, RunRecord.style)
                        .where(RunRecord.horse_name.in_(list(by_name)), RunRecord.style != "")).all():
                    if name not in last_style or date > last_style[name][0]:
                        last_style[name] = (date, style)
            for d in by_name.values():
                _, h, race = d["last"]
                horse_matches.append({
                    "name": d["name"], "runs": d["runs"],
                    "running_style": last_style.get(d["name"], (None, "-"))[1],
                    "memo_tag": h.memo_tag, "race_id": h.race_id, "race_label": race_label(race),
                    "date": race.date,
                })
            horse_matches.sort(key=lambda m: (not m["name"].startswith(q), m["name"]))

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


def ai_settlements(session, bets, s, table, verdicts, no_rating, race_ids=None) -> dict:
    """払戻金の入っているレースの、今の設定でのAIの買い目の精算結果 {race_id: settle}。
    race_ids を渡せばそのレースだけ(軽い)。渡さなければ全レース(重いので、結果はしばらくキャッシュする)。"""
    import app_cache
    from rating_models import Payout
    from routers.rating import rate_race, RaceData

    def load(only=None):
        pay_ids = set(session.exec(select(Payout.race_id).distinct()).all()) - set(no_rating)
        if only is not None:
            pay_ids &= set(only)
        if not pay_ids:
            return {}
        races = session.exec(select(Race).where(Race.id.in_(list(pay_ids)))).all()
        data = RaceData(session, races)
        payouts = load_payouts(session, list(pay_ids))
        from race_class import ranking_from_rows
        out, ranks = {}, {}
        for race in races:
            rated = rate_race(session, race, s, table, verdicts, data=data)
            rank_map = {i + 1: {"umaban": r["horse"].umaban} for i, r in enumerate(rated)}
            if rated:
                ranks[race.id] = ranking_from_rows(rated)
            tickets = ai_tickets(rank_map, bets)
            if tickets and race.id in payouts:
                out[race.id] = settle(tickets, payouts[race.id])
        if only is None:
            app_cache.put("ai_rank", ranks)      # 的中率の「今の設定」の表で使う
        return out
    if race_ids is not None:
        return load(race_ids)
    return app_cache.get("ai_settle", load)


def fixed_settlements(session, bets, race_ids=None) -> dict:
    """記録しておいたAIの予想(順位)と今の買い方で、払戻金のあるレースを精算する {race_id: settle}。
    順位は記録したときのままなので、あとから設定や学習を変えても結果は変わらない。
    race_ids を渡せば、そのレースだけ(全レース分は重いので、要るときだけにする)。"""
    from snapshot import load_snapshots
    snaps = load_snapshots(session, race_ids)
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
        # 回収率はその日の分だけ(全期間・場ごとの全期間は「的中率」の画面)
        day_ids = [r.id for r in races_all if r.date == date]
        ai_all = ai_settlements(session, bets, s, table, verdicts, no_rating, race_ids=day_ids)
        fixed_all = fixed_settlements(session, bets, day_ids)     # まとめはこの日の分だけなので、この日だけ精算する
        my_all = my_settlements(session, day_ids)
        meta = {r.id: (r.date, r.venue) for r in races_all}
        scopes = [
            ("この日の" + venue, lambda d, v: d == date and v == venue),
            ("この日の全場", lambda d, v: d == date),
        ]
        summary = []
        for label, keep in scopes:
            t_ai, t_me, t_fix = _new_total(), _new_total(), _new_total()
            for src_all, tot in ((ai_all, t_ai), (fixed_all, t_fix), (my_all, t_me)):
                for rid, res in src_all.items():
                    if rid in meta and keep(*meta[rid]):
                        _add_total(tot, res)
            summary.append({"label": label, "fixed": _finish_total(t_fix), "ai": _finish_total(t_ai),
                            "me": _finish_total(t_me)})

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
        "summary": summary,
        "has_payouts": any(r["has_payout"] for r in rows),
    })

@router.post("/results/freeze-all")
def results_freeze_all():
    """結果のあるレースのうち、まだ予想を記録していないレースを、今の設定でまとめて記録する。
    (この機能を入れる前のレースも、「AI(予想を固定)」で全期間の回収率を出せるようにするため)"""
    from snapshot import make_snapshots
    with Session(engine, expire_on_commit=False) as session:
        ids = list(set(session.exec(select(ActualResult.race_id).distinct()).all()))
        n = make_snapshots(session, ids)
    return RedirectResponse(f"/results/stats?frozen={n}", status_code=303)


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
