"""脚質の予想(好走を重く見て、そのレースのメンバーの中で順位を付ける)と、
コースごとの「どの脚質が有利か」の表(走りの記録の2年分から自動で作る)。

■ 脚質の予想
  ・馬ごとに、直近4走の「1角と4角の位置の平均」を、好走した走りほど重く見て平均する
      3着以内 … 3倍 / 人気以上の着順 … 2倍 / 大敗(10着以下か、人気より5つ以上下)… 0.3倍 / ほか … 1倍
  ・そのレースのメンバーで、この値の小さい(前に行く)順に並べて
      1〜2番目 = 逃げ / 3〜6番目 = 先行 / 7〜11番目 = 差し / 12番目〜 = 追込
  (2年分・約6万走で、今回の4角の位置を「前走だけ」「平均だけ」より当てやすかったやり方)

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


def position_value(runs: list[dict], min_runs: int = MIN_RUNS) -> float | None:
    """直近の走り(新しい順の dict。corners・finish・popularity を使う)から、前に行く位置の目安。
    小さいほど前。位置の分かる走りが min_runs 走未満なら None。"""
    total = weight = 0.0
    used = 0
    for r in runs:
        c = [int(x) for x in re.findall(r"\d+", r.get("corners") or "")]
        if not c:
            continue
        w = _good_weight(_num(r.get("finish")), r.get("popularity"))
        total += (c[0] + c[-1]) / 2 * w
        weight += w
        used += 1
        if used >= RECENT:
            break
    return total / weight if used >= min_runs and weight else None


def style_of_rank(rank: int) -> str:
    return "逃げ" if rank <= 2 else "先行" if rank <= 6 else "差し" if rank <= 11 else "追込"


def styles_by_rank(values: dict) -> dict:
    """{馬名: position_value} → {馬名: 脚質}。値の無い馬は入れない。"""
    ordered = sorted((v, n) for n, v in values.items() if v is not None)
    return {n: style_of_rank(i) for i, (_, n) in enumerate(ordered, start=1)}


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
                               RunRecord.popularity, RunRecord.corners)).all()
    by_horse: dict[str, list] = {}
    races: dict[tuple, list] = {}
    for name, date, venue, surface, dist, cls, fin, pop, corners in rows:
        if venue not in JRA_VENUES or "障害" in (cls or "") or surface not in ("芝", "ダート") or not dist:
            continue
        run = {"date": date, "corners": corners, "finish": fin, "popularity": pop}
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
            values[name] = position_value(prior)
        known = {n: v for n, v in values.items() if v is not None}
        if len(known) < len(members) * 0.7:
            continue
        n_races += 1
        styles = styles_by_rank(known)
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
