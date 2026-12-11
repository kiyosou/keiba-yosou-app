"""レースの区分(買うレースを選ぶための目安)。1レースに1つだけ、上から順に当てはまったものにする。

| 順 | 区分 | 印 | 条件 |
|----|------|----|------|
| 0 | データ不足 | ❓ | 過去走のある馬が6割未満 |
| 1 | 鉄板 | 🛡️ | AIの1位が1番人気で、2位との差が5点以上、1番人気のオッズが3.0倍以下 |
| 2 | 妙味 | 💰 | AIの1位が3番人気以下(オッズ30倍以下) |
| 3 | 波乱 | 🌊 | 1番人気を、AIが4位以下に見ている |
| 4 | 展開 | 🏇 | 展開の予想がはっきり(楽に逃げられそう/ハイペース)で、それで得をする馬がAIの上位3頭にいる |
| 5 | 混戦 | 🆚 | AIの1位と5位の差が4点以内 |
| 6 | 見送り | 🔺 | どれにも当てはまらない |

オッズが無いとき(取り込む前)は、オッズを使う区分(鉄板・妙味・波乱)は判定しない。
"""

TEPPAN_GAP = 5.0        # 鉄板: 1位と2位の点差
TEPPAN_ODDS = 3.0       # 鉄板: 1番人気のオッズの上限
MIMI_POP = 3            # 妙味: AIの1位の人気がこれ以下(3番人気以下)
MIMI_ODDS = 30.0        # 妙味: AIの1位のオッズの上限(人気がなさすぎる馬は除く)
HARAN_RANK = 4          # 波乱: 1番人気のAIの順位がこれ以下
KONSEN_GAP = 4.0        # 混戦: 1位と5位の点差
DATA_SHARE = 0.6        # 見送り: 過去走のある馬の割合がこれ未満

CLASSES = {
    "teppan": {"label": "鉄板", "mark": "🛡️"},
    "mimi": {"label": "妙味", "mark": "💰"},
    "haran": {"label": "波乱", "mark": "🌊"},
    "tenkai": {"label": "展開", "mark": "🏇"},
    "konsen": {"label": "混戦", "mark": "🆚"},
    "miokuri": {"label": "見送り", "mark": "🔺"},
    "nodata": {"label": "データ不足", "mark": "❓"},
}
ORDER = ["teppan", "mimi", "haran", "tenkai", "konsen", "miokuri", "nodata"]


import re as _re

GRADE_RE = _re.compile(r"\s*((?:J・)?G(?:III|II|I)|リステッド|\(L\))\s*$")
GRADE_KEYS = {"GI": "g1", "GII": "g2", "GIII": "g3", "リステッド": "l", "(L)": "l"}


def grade_of(race_name: str) -> dict | None:
    """レース名の後ろの格付け(GI・GII・GIII・リステッド)。無ければ None。
    返り値: {"key": g1/g2/g3/l, "label": 表示する文字}。障害の J・GI なども同じ色。"""
    m = GRADE_RE.search(race_name or "")
    if not m:
        return None
    g = m.group(1)
    key = GRADE_KEYS.get(g.replace("J・", ""), "l")
    label = "L" if key == "l" else g.replace("III", "Ⅲ").replace("II", "Ⅱ").replace("GI", "GⅠ")
    return {"key": key, "label": label}


PACE_LABELS = {"high": "ハイ", "solo": "単騎", "slow": "スロー"}


def pace_label(kind: str, has_data: bool = True) -> str:
    """ペース予想の短い名前: ハイ・単騎・スロー・ミドル(どれでもない)。展開のデータが無ければ空。"""
    if not has_data:
        return ""
    return PACE_LABELS.get(kind or "", "ミドル")


def classify(ranking: list[dict], odds: dict) -> dict:
    """ranking: AIの順位 [{"rank", "umaban", "total", "has_data"?, "nige"?, "agari_rank"?, "pace_kind"?}, ...]
    odds: {馬番: 単勝オッズ}。 返り値: {"key", "label", "mark", "reason"}"""
    def out(key, reason):
        return {"key": key, **CLASSES[key], "reason": reason}

    if len(ranking) < 2:
        return out("nodata", "頭数が少ない")
    known = [h for h in ranking if "has_data" in h]
    if known and sum(1 for h in known if h["has_data"]) / len(known) < DATA_SHARE:
        return out("nodata", "過去走のある馬が少ない")

    totals = [h.get("total") or 0 for h in ranking]
    top = ranking[0]
    od = {int(k): v for k, v in (odds or {}).items() if v}
    have_odds = len(od) >= len(ranking) * 0.8
    pop = {}
    if have_odds:
        for i, (u, _) in enumerate(sorted(od.items(), key=lambda kv: kv[1]), start=1):
            pop[u] = i
        fav = min(od, key=od.get)
        fav_rank = next((h["rank"] for h in ranking if h["umaban"] == fav), None)
        gap12 = totals[0] - totals[1]
        if top["umaban"] == fav and gap12 >= TEPPAN_GAP and od[fav] <= TEPPAN_ODDS:
            return out("teppan", f"AIの1位が1番人気({od[fav]}倍)で、2位と{gap12:.1f}点差")
        top_pop = pop.get(top["umaban"])
        top_odds = od.get(top["umaban"])
        if top_pop and top_pop >= MIMI_POP and top_odds and top_odds <= MIMI_ODDS:
            return out("mimi", f"AIの1位が{top_pop}番人気({top_odds}倍)")
        if fav_rank and fav_rank >= HARAN_RANK:
            return out("haran", f"1番人気({od[fav]}倍)をAIは{fav_rank}位に見ている")

    kind = top.get("pace_kind", "")
    top3 = ranking[:3]
    if kind == "solo" and any(h.get("nige") for h in top3):
        return out("tenkai", "楽に逃げられそうな逃げ候補がAIの上位3頭にいる")
    if kind == "high" and any((h.get("agari_rank") or 99) <= 3 for h in top3):
        return out("tenkai", "ハイペース予想で、末脚上位の馬がAIの上位3頭にいる")
    if len(totals) >= 5 and totals[0] - totals[4] <= KONSEN_GAP:
        return out("konsen", f"1位と5位の差が{totals[0] - totals[4]:.1f}点")
    return out("miokuri", "はっきりした特徴がない")


def ranking_from_rows(rows: list[dict]) -> list[dict]:
    """rate_race の結果から、区分の判定に使う順位の形にする(記録用にも使う)。"""
    out = []
    for i, r in enumerate(rows):
        p = r.get("pace") or {}
        out.append({"rank": i + 1, "umaban": r["horse"].umaban, "name": r["horse"].name, "total": r["total"],
                    "has_data": bool(r["ability"].get("perfs")), "nige": bool(p.get("nige")),
                    "agari_rank": p.get("agari_rank"), "pace_kind": r.get("pace_kind", "")})
    return out
