"""枠番の色分け。

JRAの枠は1〜8枠。頭数が8頭以下なら馬番=枠番。
9頭以上は、各枠に (頭数÷8) 頭ずつ入れて、余りは外の枠(8枠→7枠→…)から1頭ずつ増やす。
例: 18頭 → 1〜6枠が2頭ずつ、7・8枠が3頭ずつ(7枠13〜15番、8枠16〜18番)。
"""

# 枠番 → (背景色, 文字色)
WAKU_COLORS = {
    1: ("#ffffff", "#222222"),  # 白
    2: ("#222222", "#ffffff"),  # 黒
    3: ("#e53935", "#ffffff"),  # 赤
    4: ("#1e5bd8", "#ffffff"),  # 青
    5: ("#fdd835", "#222222"),  # 黄
    6: ("#2e7d32", "#ffffff"),  # 緑
    7: ("#fb8c00", "#ffffff"),  # 橙
    8: ("#f06292", "#ffffff"),  # 桃
}


def waku_of(umaban, field_size) -> int | None:
    """馬番と頭数から枠番を出す。"""
    try:
        umaban = int(umaban)
        n = int(field_size)
    except (TypeError, ValueError):
        return None
    if umaban < 1 or n < 1 or umaban > n:
        return None
    if n <= 8:
        return umaban
    base, extra = divmod(n, 8)
    total = 0
    for w in range(1, 9):
        total += base + (1 if w > 8 - extra else 0)
        if umaban <= total:
            return w
    return 8


def pick_waku(umaban, waku, field_size) -> int | None:
    """登録してある枠番を優先。無ければ頭数から計算する。"""
    try:
        w = int(waku) if waku else None
    except (TypeError, ValueError):
        w = None
    if w and 1 <= w <= 8:
        return w
    return waku_of(umaban, field_size)
