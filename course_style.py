"""脚質の予想(好走を重く見た過去の位置と、ハナを取った割合で、基準を決めて分ける)と、
コースごとの「どの脚質が有利か」の表(走りの記録の2年分から自動で作る)。

■ 脚質の予想
  ・馬ごとに直近4走を、好走した走りほど重く見る
      3着以内 … 3倍 / 人気以上の着順 … 2倍 / 大敗(10着以下か、人気より5つ以上下)… 0.3倍 / ほか … 1倍
  ・ハナ率 = 1角(最初のコーナー)で先頭だった割合
    位置   = 「1角と4角の位置の平均 ÷ 頭数」(前から何割のところか。頭数が違っても比べられる)
  ・逃げ: ハナ率が 0.4 以上の馬のうち、いちばん高い1頭。ほかに 0.75 以上の馬がいれば、その馬も逃げ(競り合い)
          0.4 以上の馬がいなければ、逃げは0頭(先行馬の誰かが押し出されて先頭になる)
  ・それ以外: 位置が 0.35 以下 = 先行 / 0.6 以下 = 差し / それより後ろ = 追込
  (2年分・約6万走で調べた値。今回の脚質を当てた割合はメンバー内の順位で決めるやり方 38.5% → 44.4%。
   今回の脚質は「1角で先頭 = 逃げ、ほかは4角の位置 ÷ 頭数が 1/3 まで先行・2/3 まで差し・その後ろ追込」で数えた)

■ コースの脚質の表
  ・過去のレースごとに、上のやり方でその時点の脚質を予想し、脚質ごとに3着内率を数える
  ・コースは「競馬場 × 芝/ダート × 距離の区分(短距離・マイル・中距離・長距離)」
  ・数が少ないコースは、同じ競馬場・同じ馬場の全体の率に寄せる
  ・有利さ = その脚質の3着内率 − 4つの脚質の平均(10%を1として返す)
"""
import re

from sqlmodel import select

import app_cache

STYLES = ("逃げ", "先行", "差し", "追込")
RECENT = 4            # 使う直近の走りの数
MIN_RUNS = 2          # 予想するのに必要な走りの数(位置が分かるもの)
SHRINK = 60           # コースの数が少ないとき、競馬場全体の率に寄せる強さ(頭数ぶん)
JRA_VENUES = {"札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉"}


def _num(text) -> int | None:
    m = re.match(r"\s*(\d+)", str(text or ""))
    return int(m.group(1)) if m else None


def _good_weight(finish: int | None, pop: int | None) -> float:
    if finish is None:
        return 1.0
    if finish <= 3:
        return 3.0
    if pop and finish <= pop:
        return 2.0
    if finish >= 10 or (pop and finish >= pop + 5):
        return 0.3
    return 1.0


HANA_MIN = 0.4       # 逃げの候補になるハナ率
HANA_DUEL = 0.75     # 2頭目以降も逃げにするハナ率(競り合い)
SENKO_MAX = 0.35     # 位置(前から何割)がここまでなら先行
SASHI_MAX = 0.6      # ここまでなら差し。後ろは追込


def position_profile(runs: list[dict], min_runs: int = MIN_RUNS) -> dict | None:
    """直近の走り(新しい順の dict。corners・field_size・finish・popularity を使う)から、
    {"rel": 前から何割の位置(0〜1。小さいほど前), "hana": ハナ率}。位置の分かる走りが min_runs 走未満なら None。"""
    rel = hana = weight = 0.0
    used = 0
    for r in runs:
        c = [int(x) for x in re.findall(r"\d+", r.get("corners") or "")]
        n = _num(r.get("field_size"))
        if not c or not n:
            continue
        w = _good_weight(_num(r.get("finish")), r.get("popularity"))
        rel += min((c[0] + c[-1]) / 2 / n, 1.0) * w
        hana += w if c[0] == 1 else 0.0
        weight += w
        used += 1
        if used >= RECENT:
            break
    if used < min_runs or not weight:
        return None
    return {"rel": rel / weight, "hana": hana / weight}


def position_value(runs: list[dict], min_runs: int = MIN_RUNS) -> float | None:
    """前に行く位置の目安(前から何割。小さいほど前)。分からなければ None。"""
    p = position_profile(runs, min_runs)
    return p["rel"] if p else None


def styles_by_rule(profiles: dict) -> dict:
    """{馬名: position_profile} → {馬名: 脚質}。値の無い馬は入れない。逃げは0頭のこともある。"""
    known = {n: p for n, p in profiles.items() if p}
    cand = sorted((n for n, p in known.items() if p["hana"] >= HANA_MIN),
                  key=lambda n: (-known[n]["hana"], known[n]["rel"]))
    nige = set(cand[:1]) | {n for n in cand[1:] if known[n]["hana"] >= HANA_DUEL}
    out = {}
    for n, p in known.items():
        out[n] = ("逃げ" if n in nige else "先行" if p["rel"] <= SENKO_MAX
                  else "差し" if p["rel"] <= SASHI_MAX else "追込")
    return out


def formation_order(profiles: dict, styles: dict) -> list:
    """隊列の予想の並び(前から): 逃げ(ハナ率の高い順) → ほかは位置の前から。"""
    known = [n for n, p in profiles.items() if p]
    return sorted(known, key=lambda n: (0 if styles.get(n) == "逃げ" else 1,
                                        -profiles[n]["hana"] if styles.get(n) == "逃げ" else profiles[n]["rel"]))


PAIR_GAP = 0.07      # 位置(前から何割)の差がこれ以内なら、並んで走る(併走)とみる


def formation_columns(horses: list) -> list:
    """隊列の図の列。horses = [{"umaban", "waku", "style", "rel"}, ...] を前から並べたもの。
    脚質ごとに区切り、その中で位置の近い2頭だけを1列(内と外)にする。離れた馬は1頭で真ん中。
    内は馬番の小さいほう(内枠のほうが内に入りやすい)。
    返り値: [{"style": 脚質, "cols": [{"inner": 馬, "outer": 馬 or None}, ...]}, ...]"""
    groups = []
    for h in horses:
        if not groups or groups[-1]["style"] != h["style"]:
            groups.append({"style": h["style"], "cols": []})
        cols = groups[-1]["cols"]
        last = cols[-1] if cols else None
        if last and last["outer"] is None and abs(h["rel"] - last["inner"]["rel"]) <= PAIR_GAP:
            a, b = sorted((last["inner"], h), key=lambda x: x["umaban"] or 99)
            last["inner"], last["outer"] = a, b
        else:
            cols.append({"inner": h, "outer": None})
    return groups


def dist_band(distance) -> str:
    d = distance or 0
    return "短距離" if d <= 1400 else "マイル" if d <= 1800 else "中距離" if d <= 2200 else "長距離"


# ---------------------------------------------------------------------------
# コースの脚質の表
# ---------------------------------------------------------------------------
def load_table(session) -> dict:
    return app_cache.get("course_style", lambda: build_table(session))


def build_table(session) -> dict:
    from rating_models import RunRecord
    rows = session.exec(select(RunRecord.horse_name, RunRecord.date, RunRecord.venue, RunRecord.surface,
                               RunRecord.distance, RunRecord.class_text, RunRecord.finish,
                               RunRecord.popularity, RunRecord.corners, RunRecord.field_size)).all()
    by_horse: dict[str, list] = {}
    races: dict[tuple, list] = {}
    for name, date, venue, surface, dist, cls, fin, pop, corners, field in rows:
        if venue not in JRA_VENUES or "障害" in (cls or "") or surface not in ("芝", "ダート") or not dist:
            continue
        run = {"date": date, "corners": corners, "finish": fin, "popularity": pop, "field_size": field}
        by_horse.setdefault(name, []).append(run)
        races.setdefault((date, venue, surface, dist, cls or ""), []).append((name, run))
    for lst in by_horse.values():
        lst.sort(key=lambda r: r["date"], reverse=True)          # 新しい順
    count: dict[tuple, list] = {}      # (競馬場, 馬場, 距離の区分 or "全体", 脚質) → [頭数, 3着以内]
    n_races = 0
    for (date, venue, surface, dist, cls), members in races.items():
        if len(members) < 6 or "新馬" in cls:
            continue
        values = {}
        for name, run in members:
            prior = [r for r in by_horse.get(name, []) if r["date"] < date]
            values[name] = position_profile(prior)
        known = {n: v for n, v in values.items() if v is not None}
        if len(known) < len(members) * 0.7:
            continue
        n_races += 1
        styles = styles_by_rule(known)
        band = dist_band(dist)
        for name, run in members:
            st = styles.get(name)
            if not st:
                continue
            fin = _num(run["finish"])
            for key in ((venue, surface, band, st), (venue, surface, "全体", st)):
                c = count.setdefault(key, [0, 0])
                c[0] += 1
                c[1] += 1 if fin is not None and fin <= 3 else 0
    table = {"n_races": n_races, "rates": {}, "counts": {}}
    for (venue, surface, band, st), (n, top3) in count.items():
        if band == "全体":
            continue
        base_n, base_top3 = count.get((venue, surface, "全体", st), (0, 0))
        base = base_top3 / base_n if base_n else 0.0
        table["rates"].setdefault(f"{venue}|{surface}|{band}", {})[st] = (top3 + SHRINK * base) / (n + SHRINK)
        table["counts"].setdefault(f"{venue}|{surface}|{band}", {})[st] = n
    return table


def advantage(table: dict, venue: str, surface: str, distance, style: str) -> float:
    """そのコースで、その脚質がどれだけ有利か(3着内率 − 4つの脚質の平均。10%を1にして返す)。分からなければ 0。"""
    if style not in STYLES or not table:
        return 0.0
    rates = (table.get("rates") or {}).get(f"{venue}|{surface}|{dist_band(distance)}")
    if not rates or len(rates) < len(STYLES) or style not in rates:
        return 0.0
    mean = sum(rates.values()) / len(rates)
    return round((rates[style] - mean) / 0.10, 2)
