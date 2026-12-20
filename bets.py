"""馬券の買い目と、払戻金での精算(的中・回収率)。

・AIの買い目: レーティングの順位で決めた買い方(単勝○位、馬連 ○位―○位 のフォーメーション)。1点100円。
・自分の買い目: レースごとに自分で登録した馬券(MyBet)。金額も自分で入れる。
"""
import re
import unicodedata
from datetime import datetime

from sqlmodel import select

from rating_models import RatingSetting, Payout, MyBet

AI_STAKE = 100      # AIの買い目は1点100円

BET_DEFAULTS = {
    "bet_win": ("単勝で買う順位", "1"),
    "bet_umaren_a": ("馬連の1列目の順位", "1"),
    "bet_umaren_b": ("馬連の2列目の順位", "2,3"),
}


def parse_numbers(text: str, upper: int = 18) -> list[int]:
    """「1,2」「1-3」「1〜3」「１、２」などを [1, 2, 3] にする(順位にも馬番にも使う)。"""
    t = unicodedata.normalize("NFKC", text or "")
    t = t.replace("〜", "-").replace("~", "-").replace("ー", "-").replace("、", ",").replace("・", ",")
    nums = set()
    for part in re.split(r"[,\s/]+", t):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)-(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            nums.update(range(min(a, b), max(a, b) + 1))
        elif part.isdigit():
            nums.add(int(part))
    return sorted(n for n in nums if 1 <= n <= upper)


# 前の名前でも使えるように残す
parse_ranks = parse_numbers


def numbers_text(nums: list[int]) -> str:
    return ",".join(str(n) for n in nums)


ranks_text = numbers_text


def load_bets(session) -> dict:
    """保存してあるAIの買い方。無ければ初期値で作る(少しの間キャッシュする)。"""
    import copy
    import app_cache
    return copy.deepcopy(app_cache.get("bets", lambda: _load_bets_db(session)))


def _load_bets_db(session) -> dict:
    rows = {r.key: r for r in session.exec(
        select(RatingSetting).where(RatingSetting.key.in_(list(BET_DEFAULTS)))).all()}
    added = False
    for key, (label, text) in BET_DEFAULTS.items():
        if key not in rows:
            row = RatingSetting(key=key, label=label, kind="bet", text=text)
            session.add(row)
            rows[key] = row
            added = True
    if added:
        session.commit()
    return {
        "win": parse_numbers(rows["bet_win"].text),
        "umaren_a": parse_numbers(rows["bet_umaren_a"].text),
        "umaren_b": parse_numbers(rows["bet_umaren_b"].text),
    }


def pairs_of(a: list[int], b: list[int]) -> list[tuple[int, int]]:
    """馬連のフォーメーション(1列目×2列目)。同じ組み合わせは1点にまとめる。"""
    pairs = set()
    for x in a:
        for y in b:
            if x != y:
                pairs.add((min(x, y), max(x, y)))
    return sorted(pairs)


umaren_pairs = pairs_of


def ai_tickets(rank_to_horse: dict, bets: dict) -> list[dict]:
    """レーティングの順位 → 馬({"umaban":..}) から、AIの買い目(1点100円)を作る。"""
    tickets = []
    for r in bets["win"]:
        h = rank_to_horse.get(r)
        if h and h.get("umaban"):
            tickets.append({"kind": "単勝", "combo": str(h["umaban"]), "amount": AI_STAKE,
                            "label": f"{r}位"})
    for a, b in pairs_of(bets["umaren_a"], bets["umaren_b"]):
        ha, hb = rank_to_horse.get(a), rank_to_horse.get(b)
        if ha and hb and ha.get("umaban") and hb.get("umaban"):
            x, y = sorted([ha["umaban"], hb["umaban"]])
            tickets.append({"kind": "馬連", "combo": f"{x}-{y}", "amount": AI_STAKE, "label": f"{a}位-{b}位"})
    return tickets


def load_payouts(session, race_ids: list[int]) -> dict:
    """{race_id: {(券種, 組番): 払戻金(100円あたり)}}"""
    result: dict[int, dict] = {}
    if not race_ids:
        return result
    # ORM のオブジェクトを作らず、値だけ読む(全レース分だと数十万行になり、メモリを大きく使うため)
    for rid, kind, combo, amount in session.exec(
            select(Payout.race_id, Payout.kind, Payout.combo, Payout.amount).where(Payout.race_id.in_(race_ids))):
        result.setdefault(rid, {})[(kind, combo)] = amount
    return result


def load_my_bets(session, race_ids: list[int]) -> dict:
    """{race_id: [MyBet, ...]}"""
    result: dict[int, list] = {}
    if not race_ids:
        return result
    for b in session.exec(select(MyBet).where(MyBet.race_id.in_(race_ids)).order_by(MyBet.id)).all():
        result.setdefault(b.race_id, []).append(b)
    return result


def settle(tickets: list[dict], payouts: dict | None) -> dict:
    """買い目を払戻金で精算する。payouts が無ければ(まだ入っていない)払戻は None。
    tickets: [{"kind","combo","amount"}]"""
    invest = sum(t["amount"] for t in tickets)
    by_kind = {}
    for t in tickets:
        k = by_kind.setdefault(t["kind"], {"invest": 0, "return": 0, "hit": False, "points": 0})
        k["invest"] += t["amount"]
        k["points"] += 1
    if payouts is None:
        return {"invest": invest, "return": None, "hit": None, "kinds": by_kind, "hits": []}
    ret = 0
    hits = []
    for t in tickets:
        pay = payouts.get((t["kind"], t["combo"]))
        if pay:
            got = pay * t["amount"] // 100
            ret += got
            by_kind[t["kind"]]["return"] += got
            by_kind[t["kind"]]["hit"] = True
            hits.append({**t, "pay": pay, "got": got})
    return {"invest": invest, "return": ret, "hit": bool(hits), "kinds": by_kind, "hits": hits}


def my_tickets(bets: list) -> list[dict]:
    return [{"kind": b.kind, "combo": b.combo, "amount": b.amount, "id": b.id} for b in bets]


def add_my_bets(session, race_id: int, kind: str, first: str, second: str, amount: int) -> int:
    """自分の買い目を登録する。単勝は first の馬番すべて、馬連は first × second のフォーメーション。
    同じ馬券がすでにあれば金額を足す。登録した点数を返す。"""
    amount = max(0, int(amount or 0))
    if amount <= 0:
        return 0
    combos = []
    if kind == "単勝":
        combos = [str(n) for n in parse_numbers(first)]
    elif kind == "馬連":
        a = parse_numbers(first)
        b = parse_numbers(second) if second.strip() else a     # 2列目が空ならボックス
        combos = [f"{x}-{y}" for x, y in pairs_of(a, b)]
    existing = {(b.kind, b.combo): b for b in session.exec(select(MyBet).where(MyBet.race_id == race_id)).all()}
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    for c in combos:
        row = existing.get((kind, c))
        if row:
            row.amount += amount
        else:
            row = MyBet(race_id=race_id, kind=kind, combo=c, amount=amount, created_at=now)
        session.add(row)
    session.commit()
    return len(combos)


def rate_text(invest: int, ret: int | None) -> str:
    if not invest or ret is None:
        return "-"
    return f"{ret * 100 / invest:.0f}%"
