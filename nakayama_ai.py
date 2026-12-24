"""中山AI(特化AIの1つ目)。

いつものレーティング(全場共通AI)の合計点を土台にして、中山のコースの特徴に合わせた加点・減点を足す。
コースの特徴は「競馬場の教科書」系の攻略動画の内容(直線が短いので4角5番手以内が有利、など)をもとにしている。
点数はまだ試し中。中山の過去データで効き目を確かめてから調整する。
"""

LOCAL = {"札幌", "函館", "福島", "新潟", "中京", "小倉"}
LONG_STRAIGHT = {"東京", "新潟", "中京"}          # 直線の長い競馬場(阪神・京都は外回りのとき)

# コースごとの特徴(画面の「このコースの特徴」に出す)。verdict: 勝負 = 勝負できる / 見送り = 勝負レースにしない
COURSES = {
    ("芝", 1200): {"name": "芝1200m(外回り)", "verdict": "勝負",
                   "win": "4角5番手以内の逃げ・先行。5番人気以内なら差し切りもある",
                   "lose": "馬場が前有利の日の差し馬",
                   "gate": "下り坂スタートで前半が速い。内枠の先行が理想",
                   "flow": "ゴール前に坂。上のクラスは逃げ馬が坂で止まることもある"},
    ("芝", 1600): {"name": "芝1600m(外回り)", "verdict": "見送り",
                   "win": "内枠の逃げ・先行。ただ展開によっては差しも決まる(人気薄でも)",
                   "lose": "15頭以上・スロー・前有利のときの、7・8枠の人気の差し馬",
                   "gate": "スタートしてすぐコーナー。多頭数の外枠は不利",
                   "flow": "おにぎり型の特殊コースで読みにくい。リピーターが出やすい"},
    ("芝", 1800): {"name": "芝1800m(内回り)", "verdict": "勝負",
                   "win": "実績のある逃げ・先行(4角5番手以内)",
                   "lose": "差し・追込。距離延長(特に中山芝1600からの延長)",
                   "gate": "最初のコーナーが近く内枠有利",
                   "flow": "スタート後に坂があってペースが上がりにくい。人気馬は距離短縮・同距離を優先"},
    ("芝", 2000): {"name": "芝2000m(内回り)", "verdict": "勝負",
                   "win": "逃げ・先行。3〜4角で押し上げて4角5番手以内に入る馬",
                   "lose": "東京・阪神外回りなど直線の長いコースで差して好走してきた人気馬。外を回す差し馬",
                   "gate": "内枠やや有利(1800mほどではない)",
                   "flow": "小回りの2000m。前がかなり有利"},
    ("芝", 2200): {"name": "芝2200m(外回り)", "verdict": "勝負",
                   "win": "4角5番手以内。広いコース(左回り)で差して好走した馬も走る",
                   "lose": "差し馬(内回りより少し届くが基本は不利)",
                   "gate": "外回りなので、内回りの1800・2000mとは適性が少し違う",
                   "flow": "1月と9月は芝の種類が違う。リピーター多め"},
    ("芝", 2500): {"name": "芝2500m(内回り)", "verdict": "勝負",
                   "win": "4角5番手以内の先行馬。宝塚記念・エリザベス女王杯で走る馬",
                   "lose": "後方からの差し・追込",
                   "gate": "コーナー6回で内枠有利。多頭数のときの8枠は不利",
                   "flow": "後半1000mからペースが上がりやすい。坂2回で上のクラスは逃げ切りが難しい"},
    ("ダート", 1200): {"name": "ダート1200m", "verdict": "勝負",
                    "win": "5番人気以内なら前。6番人気以下なら現級で上位人気になったことがある馬",
                    "lose": "後方からの差し",
                    "gate": "芝スタートで外枠有利。ただ内枠をすぐ切らない",
                    "flow": "下り坂スタートで前半600mが速い。上のクラスは人気の差しが届くことも"},
    ("ダート", 1800): {"name": "ダート1800m", "verdict": "見送り",
                    "win": "4角5番手以内。前がバテたときは、中山ダ1800で同クラス以上の好走歴がある差し馬",
                    "lose": "ローカルのダ1700からの距離延長(人気でも大敗しやすい)。後方からの差し",
                    "gate": "外枠有利。内枠の差し馬は不利",
                    "flow": "坂を2回登るタフなコース。前残りと差しの大波乱の両極端になりやすい"},
}

# 加点・減点の大きさ(試し中)
POINTS = {
    "front": 4.0,          # 4角5番手以内の予想
    "back": -3.0,          # 4角9番手以下の予想(10頭以上)
    "back_bias": -2.0,     # 今日の馬場が前有利なのに後ろの予想
    "inner": 2.0,          # 内枠(1・2枠)が有利なコース
    "outer8": -2.0,        # 芝2500mの多頭数の8枠
    "mile_outer": -3.0,    # 芝1600mの15頭以上・7〜8枠の差し・追込
    "dirt_outer": 2.0,     # ダ1200mの外枠(7・8枠)
    "dirt_inner_closer": -1.0,   # ダートの内枠の差し・追込
    "ext_1600": -2.0,      # 中山芝1600→芝1800の距離延長
    "ext_local": -3.0,     # ローカルのダ1700→中山ダ1800の距離延長
    "long_closer": -2.0,   # 直線の長いコースで差して好走→中山芝1800・2000
    "repeater": 2.0,       # 中山の同じコースで3着以内
    "class_pop": 2.0,      # ダ1200の6番人気以下で、現級で3番人気以内になったことがある
}


def course_note(surface: str, distance: int) -> dict | None:
    sf = "ダート" if "ダ" in (surface or "") else "芝"
    return COURSES.get((sf, distance))


def class_token(text: str) -> str:
    t = text or ""
    for key, tok in (("新馬", "新馬"), ("未勝利", "未勝利"), ("1勝", "1勝"), ("500万", "1勝"), ("2勝", "2勝"),
                     ("1000万", "2勝"), ("3勝", "3勝"), ("1600万", "3勝")):
        if key in t:
            return tok
    return "オープン"


def _last_corner(corners: str):
    parts = [p for p in (corners or "").replace("(", "-").replace(")", "").split("-") if p.strip().isdigit()]
    return int(parts[-1]) if parts else None


def _num(v, default=99) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def _is_dirt(surface: str) -> bool:
    return "ダ" in (surface or "")


def _odds_ranks(rows) -> dict:
    odds = sorted((r["horse"].odds, r["horse"].id) for r in rows if r["horse"].odds)
    return {hid: i + 1 for i, (_, hid) in enumerate(odds)}


def score(rows: list[dict], race, condition: str, bias: dict) -> list[dict]:
    """rate_race の結果(rows)に中山の加点・減点を足して、中山AIの順位を付けた新しいリストを返す。"""
    dirt = _is_dirt(race.surface)
    dist = race.distance
    n = len(rows)
    front_bias = (bias or {}).get("front") or 0
    today_cls = class_token(condition or race.race_name)
    pop_rank = _odds_ranks(rows)
    out = []
    for r in rows:
        h = r["horse"]
        style = r["entry"].get("running_style") or ""
        closer = style in ("差し", "追込")
        waku = h.waku or 0
        runs = r.get("runs") or []
        tags, pts = [], 0.0

        def add(key, text, scale=1.0):
            nonlocal pts
            v = POINTS[key] * scale
            pts += v
            tags.append({"text": text, "plus": v > 0})

        # 4角の予想位置(隊列の順番。0 = 先頭)
        po = r.get("pos_order")
        pos = po + 1 if po is not None else None
        scale = 0.5 if (not dirt and dist == 2200) else 1.0     # 外回りの2200mは差しも少し届く
        if pos is not None:
            if pos <= 5:
                add("front", "4角5番手以内", scale)
            elif pos >= 9 and n >= 10:
                add("back", "4角9番手以下の予想", scale)
                if front_bias > 0:
                    add("back_bias", "前有利の馬場で後ろ")
        # 枠
        if not dirt:
            if dist in (1800, 2000, 2500) and waku and waku <= 2:
                add("inner", "内枠")
            if dist == 2500 and n >= 14 and waku == 8:
                add("outer8", "多頭数の8枠")
            if dist == 1600 and n >= 15 and waku >= 7 and closer:
                add("mile_outer", "多頭数の外枠の差し")
        else:
            if dist == 1200 and waku >= 7:
                add("dirt_outer", "芝スタートの外枠")
            if waku and waku <= 2 and closer:
                add("dirt_inner_closer", "内枠の差し")
        # 前走からの替わり
        last = runs[0] if runs else None
        if last:
            if not dirt and dist == 1800 and last.get("venue") == "中山" and not _is_dirt(last.get("surface")) \
                    and _num(last.get("distance"), 0) == 1600:
                add("ext_1600", "中山芝1600からの延長")
            if dirt and dist == 1800 and last.get("venue") in LOCAL and _is_dirt(last.get("surface")) \
                    and _num(last.get("distance"), 0) == 1700:
                add("ext_local", "ローカルのダ1700からの延長")
            if not dirt and dist in (1800, 2000) and not _is_dirt(last.get("surface")) \
                    and _num(last.get("finish")) <= 3:
                lc = _last_corner(last.get("corners"))
                fs = _num(last.get("field_size"), 0)
                long_course = last.get("venue") in LONG_STRAIGHT or (
                    last.get("venue") in ("阪神", "京都") and _num(last.get("distance"), 0) in (1600, 1800, 2400))
                if long_course and lc and fs and lc > fs / 2:
                    add("long_closer", "直線の長いコースで差して好走")
        # 中山の同じコースで好走(リピーター)
        if any(x.get("venue") == "中山" and _is_dirt(x.get("surface")) == dirt and _num(x.get("distance"), 0) == dist
               and _num(x.get("finish")) <= 3 for x in runs):
            add("repeater", "中山の同コースで好走")
        # ダ1200: 人気薄でも、現級で上位人気になったことがある
        if dirt and dist == 1200 and pop_rank.get(h.id, 0) >= 6 and any(
                class_token(x.get("class_text")) == today_cls and _num(x.get("popularity")) <= 3 for x in runs):
            add("class_pop", "現級で上位人気の経験")

        out.append({**r, "nk_points": round(pts, 1), "nk_total": round(r["total"] + pts, 1),
                    "nk_tags": tags, "nk_pos": pos, "nk_pop": pop_rank.get(h.id), "base_rank": r["rank"]})
    out.sort(key=lambda x: x["nk_total"], reverse=True)
    for i, x in enumerate(out, start=1):
        x["nk_rank"] = i
    return out
