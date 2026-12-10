"""展開の指数(テンの速さ・末脚・まくり)と、レースごとの「逃げそう・まくりそう・末脚が速い」馬の印。

■ 過去走1回ごとの指数(50が平均、10で1つ分のばらつき = 偏差値と同じ形)
  ・テン指数: 前半のタイム(走破タイム − 上がり3F)を、同じコース(競馬場・芝ダ・距離・馬場)の平均と比べる。
              速いほど大きい。前に行ける力。
  ・上がり指数: 上がり3Fを同じコースの平均と比べる。速いほど大きい。
              ただしスローペースだと誰でも上がりが速くなるので、そのレースの前半の速さで補正する
              (ハイペースなのに上がりも速い馬 = 本当に脚がある)。
  ・まくり: 1コーナーから4コーナーまでに上げた位置(頭数で割った割合)。

■ 馬ごと: 直近4走(JRAの平地で、計算できたもの)の平均と最高。

■ レースごとの印(それぞれ最大5頭。重なってもよい)
  ・逃げ・先行(テン): テン指数の平均が高い馬。1位を「逃げ候補」にする。
  ・まくり: 4コーナーまでに位置を上げることが多い馬。
  ・末脚: 上がり指数の平均が高い馬。
  ・展開の予想: テンの速い馬の数で「ハイペースになりそう / 楽に逃げられそう」を出す。
"""
import re
import statistics

from sqlmodel import select

import app_cache

JRA_VENUES = {"札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉"}
MIN_COURSE_RUNS = 20        # コースの平均を出すのに必要な走りの数(少ないと平均があてにならない)
RECENT = 4                  # 馬の指数に使う直近の走りの数
MAX_MARKS = 5               # 印は最大5頭
TEN_MARGIN = 0             # テン・末脚の印: このメンバーの平均 + この値 以上の馬
AGARI_MARGIN = 0
MAKURI_LINE = 0.15          # 1角→4角で、頭数の15%以上位置を上げていたら「まくり」
FAST_MARGIN = 7             # メンバー平均 + 7 以上のテンの馬を「テンが速い」とする
SOLO_GAP = 5                # テン1位と2位の差がこれ以上 → 楽に逃げられそう


def going_group(going: str) -> str:
    return "重" if going in ("重", "不良") else "良"


def _num(text) -> float | None:
    try:
        v = float(text)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def _positions(corners: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", corners or "")]


def _field(run) -> int | None:
    try:
        n = int(re.sub(r"\D", "", str(run.get("field_size") if isinstance(run, dict) else run.field_size) or ""))
        return n if n >= 2 else None
    except ValueError:
        return None


def _usable(venue, class_text, surface, distance, time_seconds, final_3f) -> bool:
    return (venue in JRA_VENUES and "障害" not in (class_text or "") and surface in ("芝", "ダート")
            and distance and distance > 600 and time_seconds and _num(final_3f) is not None)


# ---------------------------------------------------------------------------
# コースの平均(全部の走りの記録から作る。重いのでしばらく覚えておく)
# ---------------------------------------------------------------------------
def load_pace_table(session) -> dict:
    return app_cache.get("pace_table", lambda: _build_pace_table(session))


def load_run_rows(session) -> list:
    """走りの記録の全件(展開の指数・騎手・相手関係で使う列だけ)。重いので1回だけ読んで使い回す。
    (date, venue, class_text, surface, distance, going, time_seconds, final_3f, horse_name, finish, jockey)"""
    from rating_models import RunRecord
    return app_cache.get("rr_rows", lambda: session.exec(select(
        RunRecord.date, RunRecord.venue, RunRecord.class_text, RunRecord.surface, RunRecord.distance,
        RunRecord.going, RunRecord.time_seconds, RunRecord.final_3f, RunRecord.horse_name,
        RunRecord.finish, RunRecord.jockey)).all())


def _build_pace_table(session) -> dict:
    rows = [r[:8] for r in load_run_rows(session)]
    groups: dict[tuple, dict] = {}
    races: dict[tuple, list] = {}
    for date, venue, cls, surface, dist, going, sec, f3 in rows:
        if not _usable(venue, cls, surface, dist, sec, f3):
            continue
        a3 = _num(f3)
        front = sec - a3
        for key in ((venue, surface, dist, going_group(going)), (venue, surface, dist, "")):
            g = groups.setdefault(key, {"front": [], "agari": []})
            g["front"].append(front)
            g["agari"].append(a3)
        races.setdefault((date, venue, surface, dist, cls), []).append((going_group(going), front, a3))

    stats = {}
    for key, g in groups.items():
        if len(g["front"]) < MIN_COURSE_RUNS:
            continue
        stats[key] = {
            "front_mean": statistics.fmean(g["front"]), "front_sd": statistics.pstdev(g["front"]) or 1.0,
            "agari_mean": statistics.fmean(g["agari"]), "agari_sd": statistics.pstdev(g["agari"]) or 1.0,
        }
    table = {"stats": stats, "k": 0.0, "pace": {}}

    # レースのペース(前半の速さの平均。速いほどプラス)と、ペースが上がりに与える影響 k を求める
    xs, ys = [], []
    for (date, venue, surface, dist, cls), items in races.items():
        zf, za = [], []
        for gg, front, a3 in items:
            st = _stat(table, venue, surface, dist, gg)
            if st:
                zf.append((st["front_mean"] - front) / st["front_sd"])
                za.append((st["agari_mean"] - a3) / st["agari_sd"])
        if len(zf) >= 5:
            pace = statistics.fmean(zf)
            table["pace"][(date, venue, surface, dist, cls)] = pace
            xs.append(pace)
            ys.append(statistics.fmean(za))
    if len(xs) >= 30:
        mx, my = statistics.fmean(xs), statistics.fmean(ys)
        var = sum((x - mx) ** 2 for x in xs)
        table["k"] = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var if var else 0.0
    return table


def _stat(table, venue, surface, dist, gg):
    return table["stats"].get((venue, surface, dist, gg)) or table["stats"].get((venue, surface, dist, ""))


# ---------------------------------------------------------------------------
# 1走ごとの指数
# ---------------------------------------------------------------------------
def run_indices(run: dict, table: dict) -> dict | None:
    """過去走1回の テン指数・上がり指数・まくり。計算できなければ None。"""
    if not _usable(run.get("venue"), run.get("class_text"), run.get("surface"), run.get("distance"),
                   run.get("time_seconds"), run.get("final_3f")):
        return None
    st = _stat(table, run["venue"], run["surface"], run["distance"], going_group(run.get("going", "")))
    if not st:
        return None
    a3 = _num(run["final_3f"])
    front = run["time_seconds"] - a3
    ten_z = (st["front_mean"] - front) / st["front_sd"]
    agari_z = (st["agari_mean"] - a3) / st["agari_sd"]
    # ペースの補正: そのレースが速い流れだったぶん、上がりは遅くなりやすい → その分を足し戻す
    pace = table["pace"].get((run["date"], run["venue"], run["surface"], run["distance"], run.get("class_text", "")))
    if pace is not None:
        agari_z -= table["k"] * pace
    pos = _positions(run.get("corners", ""))
    field = _field(run)
    gain = None
    first = None
    if pos and field:
        first = pos[0] / field
        if len(pos) >= 2:
            gain = (pos[0] - pos[-1]) / field
    return {"ten": 50 + 10 * ten_z, "agari": 50 + 10 * agari_z, "gain": gain, "first": first,
            "pace": None if pace is None else 50 + 10 * pace}


def horse_profile(runs: list[dict], table: dict) -> dict:
    """直近の走りから、馬のテン・末脚・まくりの平均と最高。"""
    idx = []
    for r in runs:
        v = run_indices(r, table)
        if v:
            idx.append(v)
        if len(idx) >= RECENT:
            break
    if not idx:
        return {"n": 0}
    gains = [v["gain"] for v in idx if v["gain"] is not None]
    firsts = [v["first"] for v in idx if v["first"] is not None]
    return {
        "n": len(idx),
        "ten": round(statistics.fmean(v["ten"] for v in idx), 1),
        "ten_best": round(max(v["ten"] for v in idx), 1),
        "agari": round(statistics.fmean(v["agari"] for v in idx), 1),
        "agari_best": round(max(v["agari"] for v in idx), 1),
        "gain": round(statistics.fmean(gains), 2) if gains else None,
        "first": round(statistics.fmean(firsts), 2) if firsts else None,
    }


# ---------------------------------------------------------------------------
# レースの中での印
# ---------------------------------------------------------------------------
def race_marks(profiles: dict) -> dict:
    """profiles: {馬名: horse_profile}。
    返り値: {"marks": {馬名: {"ten_rank": 順位, "makuri_rank": 順位, "agari_rank": 順位, "nige": bool}}, "forecast": 文}"""
    have = {n: p for n, p in profiles.items() if p.get("n")}
    marks = {n: {} for n in profiles}
    if not have:
        return {"marks": marks, "forecast": "", "kind": "", "profiles": profiles}
    # 指数はコースの平均(全クラス)と比べているので、上のクラスほど全体に高くなる。
    # そこで「このメンバーの平均」より上かどうかで印を付ける。
    ten_mean = statistics.fmean(p["ten"] for p in have.values())
    agari_mean = statistics.fmean(p["agari"] for p in have.values())

    ten = sorted([n for n, p in have.items() if p["ten"] >= ten_mean + TEN_MARGIN],
                 key=lambda n: -have[n]["ten"])[:MAX_MARKS]
    for i, n in enumerate(ten, start=1):
        marks[n]["ten_rank"] = i
    if ten:
        marks[ten[0]]["nige"] = True

    mk = sorted([n for n, p in have.items() if p.get("gain") is not None and p["gain"] >= MAKURI_LINE],
                key=lambda n: -have[n]["gain"])[:MAX_MARKS]
    for i, n in enumerate(mk, start=1):
        marks[n]["makuri_rank"] = i

    ag = sorted([n for n, p in have.items() if p["agari"] >= agari_mean + AGARI_MARGIN],
                key=lambda n: -have[n]["agari"])[:MAX_MARKS]
    for i, n in enumerate(ag, start=1):
        marks[n]["agari_rank"] = i

    # 展開の予想(このメンバーの中で、テンが飛び抜けて速い馬が何頭いるか)
    tens = sorted((p["ten"] for p in have.values()), reverse=True)
    n_fast = sum(1 for t in tens if t >= ten_mean + FAST_MARGIN)
    forecast, kind = "", ""
    if n_fast >= 3:
        forecast, kind = f"テンの速い馬が{n_fast}頭 → 先行争いが激しく、ハイペースになりそう(差し・末脚の馬に向く)", "high"
    elif len(tens) >= 2 and tens[0] - tens[1] >= SOLO_GAP:
        forecast, kind = "テンが速い馬は1頭だけ → 楽に逃げられそう(逃げ候補に向く)", "solo"
    elif n_fast == 0:
        forecast, kind = "テンが飛び抜けて速い馬がいない → スローになりそう(前に行ける馬に向く)", "slow"
    return {"marks": marks, "forecast": forecast, "kind": kind, "profiles": profiles}


def pace_features(name: str, race_pace: dict) -> dict:
    """学習・加点に使う展開のルール(当てはまれば 1)。"""
    m = (race_pace or {}).get("marks", {}).get(name, {})
    prof = (race_pace or {}).get("profiles", {}).get(name, {})
    kind = (race_pace or {}).get("kind", "")
    return {
        "pace_nige": 1.0 if m.get("nige") else 0.0,
        "pace_ten": 1.0 if m.get("ten_rank") else 0.0,
        "pace_makuri": 1.0 if m.get("makuri_rank") else 0.0,
        "pace_agari": 1.0 if m.get("agari_rank") and m["agari_rank"] <= 3 else 0.0,
        "pace_high_agari": 1.0 if m.get("agari_rank") and kind == "high" else 0.0,
        "pace_slow_front": 1.0 if kind == "slow" and (prof.get("first") is not None and prof["first"] <= 0.35) else 0.0,
    }


# ---------------------------------------------------------------------------
# 騎手の芝・ダート別の成績(上位騎手のリストを、芝・ダートで絞り込むのに使う)
# ---------------------------------------------------------------------------
def load_jockey_table(session) -> dict:
    """{"芝": {騎手: (3着内率, 騎乗数)}, "ダート": {...}}(JRAの平地)"""
    return app_cache.get("jockey_table", lambda: _build_jockey_table(session))


def _build_jockey_table(session) -> dict:
    import unicodedata
    from rating_models import RunRecord
    stats: dict[tuple, list] = {}
    rows = [(r[1], r[2], r[3], r[9], r[10]) for r in load_run_rows(session)]
    for venue, cls, surface, finish, jockey in rows:
        if venue not in JRA_VENUES or "障害" in (cls or "") or surface not in ("芝", "ダート"):
            continue
        name = unicodedata.normalize("NFKC", jockey or "").replace(" ", "").lstrip("▲△☆★◇")
        f = re.sub(r"\D", "", str(finish or ""))
        if not name or not f:
            continue
        st = stats.setdefault((name, surface), [0, 0])
        st[0] += 1
        st[1] += 1 if int(f) <= 3 else 0
    table = {"芝": {}, "ダート": {}}
    for (name, surface), (rides, good) in stats.items():
        table[surface][name] = (good / rides, rides)
    return table
