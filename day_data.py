"""1日分の出走表データ(D/R/H/P 形式のテキスト)を読み取るための関数。

テキストの書き方:
    D|日付|競馬場
    R|レース番号|レース名|クラス条件|芝/ダート|距離|馬場|内回り/外回り(内・外・空)|発走時刻(例 09:50)  (最後の2つは無くてもよい)
    H|枠|馬番|馬名|性齢|斤量|騎手|所属(美浦・栗東)
    P|日付|場|クラス・レース名|着順|頭数|コース|馬場|時計|通過順|上がり3F|騎手|斤量|人気  (騎手・斤量・人気は無くてもよい)
    O|レース番号|馬番|単勝オッズ|人気|馬体重|増減  (オッズの更新用。R/H行が無いファイルでもよい)
    F|レース番号|馬番|着順|タイム|通過順|上がり3F|人気|馬体重|増減  (レース結果。学習に使う)
    W|レース番号|券種|組番|払戻金|人気  (払戻金。例: W|11|馬連|11-12|750|3)
「#」で始まる行と空行は読み飛ばす。未発表の項目は空欄のままでよい。
"""
import re
import unicodedata

from parsing import time_str_to_seconds, infer_running_style


def _to_int(value: str):
    value = (value or "").strip()
    return int(value) if value.isdigit() else None


def _to_float(value: str):
    try:
        return float((value or "").strip())
    except ValueError:
        return None


def _parse_course(text: str):
    """「芝2000」「ダ1800」「ダート1800」→ ("芝", 2000) / ("ダート", 1800)"""
    m = re.match(r"^(芝|ダート|ダ)(\d+)", (text or "").strip())
    if not m:
        return None, None
    surface = "芝" if m.group(1) == "芝" else "ダート"
    return surface, int(m.group(2))


def _normalize_surface(text: str) -> str:
    text = (text or "").strip()
    if text.startswith("ダ"):
        return "ダート"
    if text.startswith("芝"):
        return "芝"
    return text


ORDERLESS_KINDS = ("枠連", "ワイド", "馬連", "3連複")   # 並び順を問わない券種


def normalize_combo(kind: str, combo: str) -> str:
    """組番を「4-11」の形にそろえる。順番を問わない券種は小さい番号から並べる。"""
    nums = [int(n) for n in re.findall(r"\d+", unicodedata.normalize("NFKC", combo or ""))]
    if kind in ORDERLESS_KINDS:
        nums.sort()
    return "-".join(str(n) for n in nums)


def parse_day_text(text: str) -> dict:
    text = unicodedata.normalize("NFKC", text or "")
    day = {"date": "", "venue": "", "races": [], "odds": [], "finishes": [], "payouts": [], "errors": []}
    race = None
    horse = None

    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        cols = [c.strip() for c in line.split("|")]
        kind = cols[0]

        if kind == "D":
            day["date"] = cols[1] if len(cols) > 1 else ""
            day["venue"] = cols[2] if len(cols) > 2 else ""

        elif kind == "R":
            cols += [""] * (9 - len(cols))
            race = {
                "post_time": cols[8] if re.fullmatch(r"\d{1,2}:\d{2}", cols[8].strip()) else "",
                "number": _to_int(cols[1]),
                "name": cols[2],
                "condition": cols[3],
                "surface": _normalize_surface(cols[4]),
                "distance": _to_int(cols[5]),
                "going": cols[6] if cols[6] in ("良", "稍重", "重", "不良") else "",
                "inout": cols[7] if cols[7] in ("内", "外") else "",
                "horses": [],
            }
            if race["number"] is None or race["distance"] is None:
                day["errors"].append(f"{line_no}行目: レース番号か距離が読めません")
            day["races"].append(race)
            horse = None

        elif kind == "H":
            if race is None:
                day["errors"].append(f"{line_no}行目: R行より前に馬が書かれています")
                continue
            cols += [""] * (8 - len(cols))
            horse = {
                "waku": _to_int(cols[1]),
                "umaban": _to_int(cols[2]),
                "name": cols[3],
                "sex_age": cols[4],
                "weight": cols[5],
                "weight_value": _to_float(cols[5]),
                "jockey": re.sub(r"^[▲△☆★◇]", "", cols[6]),
                "stable": cols[7] if cols[7] in ("美浦", "栗東") else "",
                "past_races": [],
            }
            if not horse["name"]:
                day["errors"].append(f"{line_no}行目: 馬名がありません")
                continue
            race["horses"].append(horse)

        elif kind == "P":
            if horse is None:
                day["errors"].append(f"{line_no}行目: H行より前に近走が書かれています")
                continue
            cols += [""] * (14 - len(cols))
            surface, distance = _parse_course(cols[6])
            time_str = cols[8]
            seconds = time_str_to_seconds(time_str) if re.match(r"^\d", time_str) else 0.0
            # JRAの馬柱は「2勝ク」のように略すので「2勝クラス」に戻す
            class_text = re.sub(r"(\d勝ク)(?!ラス)", r"\1ラス", cols[3])
            horse["past_races"].append({
                "date": cols[1],
                "venue": cols[2],
                "race_class_text": class_text,
                "finish": cols[4],
                "field_size": cols[5],
                "surface": surface,
                "distance": distance,
                "going": cols[7],
                "time": time_str,
                "time_seconds": seconds,
                "corners": cols[9],
                "final_3f": cols[10],
                "jockey": re.sub(r"^[▲△☆★◇]", "", cols[11]),
                "weight": _to_float(cols[12]),
                "popularity": _to_int(cols[13]),
            })

        elif kind == "O":
            # O|レース番号|馬番|単勝オッズ|人気|馬体重|増減
            cols += [""] * (7 - len(cols))
            race_no, umaban = _to_int(cols[1]), _to_int(cols[2])
            if race_no is None or umaban is None:
                day["errors"].append(f"{line_no}行目: オッズの行のレース番号か馬番が読めません")
                continue
            diff = cols[6].replace("+", "")
            day["odds"].append({
                "race": race_no, "umaban": umaban,
                "odds": _to_float(cols[3]), "popularity": _to_int(cols[4]),
                "body_weight": _to_int(cols[5]),
                "body_weight_diff": int(diff) if re.fullmatch(r"-?\d+", diff) else None,
            })

        elif kind == "F":
            # F|レース番号|馬番|着順|タイム|通過順|上がり3F|人気|馬体重|増減  (レース結果)
            cols += [""] * (10 - len(cols))
            race_no, umaban = _to_int(cols[1]), _to_int(cols[2])
            if race_no is None or umaban is None:
                day["errors"].append(f"{line_no}行目: 結果の行のレース番号か馬番が読めません")
                continue
            diff = cols[9].replace("+", "")
            day["finishes"].append({
                "race": race_no, "umaban": umaban, "finish": cols[3], "time": cols[4],
                "corners": cols[5], "final_3f": cols[6], "popularity": _to_int(cols[7]),
                "body_weight": _to_int(cols[8]),
                "body_weight_diff": int(diff) if re.fullmatch(r"-?\d+", diff) else None,
            })

        elif kind == "W":
            # W|レース番号|券種|組番|払戻金|人気  (払戻金)
            cols += [""] * (6 - len(cols))
            race_no = _to_int(cols[1])
            amount = _to_int(cols[4].replace(",", "").replace("円", ""))
            if race_no is None or amount is None or not cols[2] or not cols[3]:
                day["errors"].append(f"{line_no}行目: 払戻金の行が読めません")
                continue
            day["payouts"].append({"race": race_no, "kind": cols[2], "combo": normalize_combo(cols[2], cols[3]),
                                   "amount": amount, "popularity": _to_int(cols[5])})

        else:
            day["errors"].append(f"{line_no}行目: 先頭が D/R/H/P/O/F/W のどれでもありません")

    return day


def guess_running_style(past_races: list[dict]) -> str:
    """前走の最後のコーナー通過順から脚質を推定する(前走が無ければ「不明」)。"""
    for pr in past_races:
        nums = [int(n) for n in re.findall(r"\d+", pr.get("corners", ""))]
        if nums:
            return infer_running_style(nums[-1])
    return "不明"


def scorable_past_races(past_races: list[dict], limit: int = 3) -> list[dict]:
    """スコア計算に使える(距離・馬場・タイムがそろった)近走を新しい順に最大 limit 走返す。"""
    usable = [
        pr for pr in past_races
        if pr["surface"] and pr["distance"] and pr["time_seconds"]
        and "障害" not in pr["race_class_text"]
        and not pr["final_3f"].startswith("1F")  # 障害レースは上がりが「1F」で書かれる
    ]
    return usable[:limit]
