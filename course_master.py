"""コースの基本データ(JRAのコース紹介より)。回り・内回り/外回り・直線の長さ・ゴール前の坂・芝スタートのダート。

ルール(急坂・芝スタート・内回り/外回り・直線の長さ)と、レース画面のコースの表示に使う。
"""

# 坂: 急坂 = ゴール前にきつい上り坂 / 坂あり = 上り坂はあるが急坂ほどではない / 平坦 = 直線に坂なし
VENUES = {
    "札幌": {"turn": "右", "slope": "平坦", "turf": {"": 266}, "dirt": 264},
    "函館": {"turn": "右", "slope": "平坦", "turf": {"": 262}, "dirt": 260},
    "福島": {"turn": "右", "slope": "坂あり", "turf": {"": 292}, "dirt": 296},
    "新潟": {"turn": "左", "slope": "平坦", "turf": {"内": 359, "外": 659, "直線": 1000}, "dirt": 354},
    "東京": {"turn": "左", "slope": "坂あり", "turf": {"": 526}, "dirt": 502},
    "中山": {"turn": "右", "slope": "急坂", "turf": {"": 310}, "dirt": 308},
    "中京": {"turn": "左", "slope": "急坂", "turf": {"": 413}, "dirt": 411},
    "京都": {"turn": "右", "slope": "平坦", "turf": {"内": 328, "外": 404}, "dirt": 329},
    "阪神": {"turn": "右", "slope": "急坂", "turf": {"内": 357, "外": 474}, "dirt": 353},
    "小倉": {"turn": "右", "slope": "平坦", "turf": {"": 293}, "dirt": 291},
}

# 芝の内回り・外回り(両方ある距離は両方に入れる → レースごとの内外の情報で決める)
INNER = {
    "中山": {1800, 2000, 2500, 3600, 3200},
    "京都": {1100, 1200, 1400, 1600, 2000},
    "阪神": {1200, 1400, 2000, 2200, 3000, 3200},
    "新潟": {1200, 1400, 2000, 2200, 2400},
}
OUTER = {
    "中山": {1200, 1600, 2200, 2600, 4000, 3200},
    "京都": {1400, 1600, 1800, 2000, 2200, 2400, 3000, 3200},
    "阪神": {1400, 1600, 1800, 2400, 2600, 3200},
    "新潟": {1400, 1600, 1800, 2000, 3000, 3200},
}

# 芝スタートのダート
TURF_START = {
    "東京": {1600}, "中山": {1200}, "京都": {1400}, "阪神": {1400, 2000},
    "中京": {1400}, "新潟": {1200}, "福島": {1150},
}

SHORT_STRAIGHT = 300     # これ未満は「直線が短い」
LONG_STRAIGHT = 450      # これ以上は「直線が長い」


def _is_dirt(surface: str) -> bool:
    return (surface or "").startswith("ダ")


def inout_of(venue: str, surface: str, distance, race_inout: str = "") -> str:
    """内回り/外回り。レースに内外の情報があればそれ、無ければ表から。
    返り値: 内 / 外 / 両方(同じ距離で内外どちらもあり、レースの情報も無い) / 直線 / ""(内外の区別が無いコース)"""
    if _is_dirt(surface) or not distance:
        return ""
    if venue == "新潟" and distance == 1000:
        return "直線"
    if race_inout in ("内", "外"):
        return race_inout
    i = distance in INNER.get(venue, set())
    o = distance in OUTER.get(venue, set())
    if i and o:
        return "両方"
    return "内" if i else ("外" if o else "")


def course_info(venue: str, surface: str, distance, race_inout: str = "") -> dict:
    """コースの基本データ。{"turn", "inout", "straight", "slope", "turf_start", "chips": [表示用の短い言葉]}"""
    v = VENUES.get(venue)
    if not v:
        return {"turn": "", "inout": "", "straight": None, "slope": "", "turf_start": False, "chips": []}
    io = inout_of(venue, surface, distance, race_inout)
    if _is_dirt(surface):
        straight = v["dirt"]
    else:
        key = io if io in ("内", "外", "直線") else ""
        straight = v["turf"].get(key) or v["turf"].get("") or v["turf"].get("内")
        if io == "直線":
            straight = 1000
    turf_start = _is_dirt(surface) and distance in TURF_START.get(venue, set())
    chips = [f"{v['turn']}回り" if io != "直線" else "直線コース"]
    if io in ("内", "外"):
        chips.append(f"{io}回り")
    elif io == "両方":
        chips.append("内外どちらもあり")
    if straight:
        tag = "短い" if straight < SHORT_STRAIGHT else ("長い" if straight >= LONG_STRAIGHT else "")
        chips.append(f"直線{straight}m" + (f"({tag})" if tag else ""))
    chips.append(v["slope"])
    if turf_start:
        chips.append("芝スタート")
    return {"turn": v["turn"], "inout": io, "straight": straight, "slope": v["slope"],
            "turf_start": turf_start, "chips": chips}


def is_steep(venue: str) -> bool:
    return VENUES.get(venue, {}).get("slope") == "急坂"
