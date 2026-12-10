"""相手関係(レースレベル)の自動補正。

過去走1回ごとに「そのレースに一緒に出ていた馬が、その後どれだけ好走したか」を見て、
レベルの高いレース(出世レース)ほど走りの内容点を上げ、低いレースほど下げる。

■ 数え方
  ・一緒に走った馬(自分以外)の、そのレースの「次の1走」だけを見る。
  ・次走で3着以内なら1回、勝てば 1.5回 と数える(勝ち上がりは重く)。
  ・次走が上のクラスなら、1クラス上がるごとに 1.5倍(例: 未勝利戦の馬が、次走の1勝クラスで勝った → 1.5 × 1.5)。
    下のクラスに下がって好走したときは 0.7倍。
  ・好走率 = 好走の数 ÷ 次走を走った頭数。
  ・「平均」はクラス別(新馬・未勝利 / 1勝 / 2勝 / 3勝 / オープン以上)に出す。
    そのクラスのレースに出た馬が、次走でふつうどれくらい好走するか(同じ数え方)。
  ・頭数が少ないとあてにならないので、平均に寄せる(6頭分ならす)。次走を走った馬が3頭未満なら補正しない。
  ・補正 = (好走率 − そのクラスの平均) × 100 × 「相手関係の補正(10%あたりの点)」÷ 10。上限あり。

■ 負かした相手のその後(自分より後ろの着順だった馬)
  ・自分が負かした馬が次走で好走していれば、「その馬に勝った」ぶん自分も強いと考える。
  ・負かした馬の数が多いほど好走する馬も自然に多くなるので、「負かした頭数 × そのクラスの平均」より
    どれだけ多いか(少ないか)で見る。1回分多いごとに「負かした相手の補正」の点(上限あり)。

■ ずるをしない
  今回のレースより前の日付の走りだけを数える(今回より後の結果は、予想するときには分からないので)。
"""
import bisect
import re

from sqlmodel import select

import app_cache

JRA_VENUES = {"札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉"}
SMOOTH = 6.0         # 平均に寄せる強さ(頭数ぶん)
MIN_N = 3            # 次走を走った馬がこれ未満のレースは補正しない(1〜2頭ではあてにならない)
WIN_WEIGHT = 1.5     # 次走で勝ったら何回分と数えるか
UP_WEIGHT = 1.5      # 次走が1クラス上がるごとに何倍にするか
DOWN_WEIGHT = 0.7    # 次走が下のクラスのとき


def class_rank(class_text: str) -> int:
    from rating import CLASS_RANK, class_key
    return CLASS_RANK.get(class_key(class_text or ""), 0)


def next_value(finish: int, rank_from: int, rank_next: int) -> float:
    """次走1回の好走の重さ。"""
    v = WIN_WEIGHT if finish == 1 else (1.0 if finish <= 3 else 0.0)
    if not v:
        return 0.0
    step = rank_next - rank_from
    if step > 0:
        v *= UP_WEIGHT ** min(step, 2)
    elif step < 0:
        v *= DOWN_WEIGHT
    return v


def race_key(date, venue, surface, distance, class_text) -> tuple:
    return (date, venue, surface or "", distance or 0, class_text or "")


def _finish(f) -> int | None:
    m = re.sub(r"\D", "", str(f or ""))
    return int(m) if m else None


def load_index(session) -> dict:
    return app_cache.get("level_index", lambda: _build_index(session))


def _build_index(session) -> dict:
    from rating_models import RunRecord
    members: dict[tuple, list[tuple[str, int]]] = {}     # レース → [(馬名, 着順), ...]
    runs: dict[str, list[tuple[str, int, int]]] = {}       # 馬名 → [(日付, 着順, クラスの段), ...]
    rank_cache: dict[str, int] = {}
    for date, venue, cls, surface, dist, name, fin in session.exec(select(
            RunRecord.date, RunRecord.venue, RunRecord.class_text, RunRecord.surface,
            RunRecord.distance, RunRecord.horse_name, RunRecord.finish)).all():
        if venue not in JRA_VENUES or "障害" in (cls or ""):
            continue
        f = _finish(fin)
        if f is None:
            continue
        if cls not in rank_cache:
            rank_cache[cls] = class_rank(cls)
        members.setdefault(race_key(date, venue, surface, dist, cls), []).append((name, f))
        runs.setdefault(name, []).append((date, f, rank_cache[cls]))
    for lst in runs.values():
        lst.sort()
    dates = {n: [r[0] for r in lst] for n, lst in runs.items()}

    # クラス別の平均: そのクラスを走った馬の「次の1走」の好走の重さの平均
    sums: dict[int, list[float]] = {}
    for lst in runs.values():
        for (_, _, r1), (_, f2, r2) in zip(lst, lst[1:]):
            acc = sums.setdefault(r1, [0.0, 0])
            acc[0] += next_value(f2, r1, r2)
            acc[1] += 1
    base = {r: (v / n if n else 0.25) for r, (v, n) in sums.items()}
    return {"members": members, "runs": runs, "dates": dates, "base": base}


def level_of(run: dict, horse_name: str, before_date: str, index: dict) -> dict | None:
    """過去走1回のレースレベル。{"rate", "base", "good", "n"}。数えられなければ None。"""
    key = race_key(run.get("date"), run.get("venue"), run.get("surface"), run.get("distance"), run.get("class_text"))
    names = index["members"].get(key)
    if not names:
        return None
    rank_from = class_rank(run.get("class_text", ""))
    my_finish = _finish(run.get("finish"))
    good, n, up_wins = 0.0, 0, 0
    b_good, b_n = 0.0, 0          # 負かした相手(自分より後ろの着順)
    for other, other_finish in names:
        if other == horse_name:
            continue
        lst = index["runs"].get(other, [])
        ds = index["dates"].get(other, [])
        i = bisect.bisect_right(ds, run["date"])          # そのレースの次の走り
        if i >= len(lst) or lst[i][0] >= before_date:     # 今回より前に走っていなければ数えない
            continue
        _, f, rank_next = lst[i]
        v = next_value(f, rank_from, rank_next)
        n += 1
        good += v
        if f == 1 and rank_next > rank_from:
            up_wins += 1
        if my_finish is not None and other_finish > my_finish:
            b_n += 1
            b_good += v
    if n < MIN_N:
        return None
    base = index["base"].get(rank_from, 0.25)
    rate = (good + base * SMOOTH) / (n + SMOOTH)
    return {"rate": rate, "base": base, "good": round(good, 1), "n": n, "up_wins": up_wins,
            "beaten_n": b_n, "beaten_good": round(b_good, 1), "beaten_expect": round(b_n * base, 1)}


def level_points(level: dict | None, s: dict) -> float:
    if not level:
        return 0.0
    pts = (level["rate"] - level["base"]) * 100 * s["level_coef"]["value"] / 10
    clip = s["level_clip"]["value"]
    return round(max(-clip, min(clip, pts)), 1)


def beaten_points(level: dict | None, s: dict) -> float:
    """負かした相手の、その後の好走が「ふつう」よりどれだけ多いか × 点。"""
    if not level or not level.get("beaten_n"):
        return 0.0
    extra = level["beaten_good"] - level["beaten_expect"]
    pts = extra * s["beaten_coef"]["value"]
    clip = s["beaten_clip"]["value"]
    return round(max(-clip, min(clip, pts)), 1)
