"""よく使うけれど、めったに変わらないデータを、アプリの中に少しの間おいておく(キャッシュ)。

データベース(Neon)はアメリカにあり、1回の問い合わせに0.1〜0.2秒かかる。
設定・基準タイム・新馬/障害のレース一覧などは画面を開くたびに読んでいたので、ここにおいて使い回す。

・このアプリで書き換えたとき(設定の保存・取り込みなど)は、すぐに clear() で捨てて読み直す
・PCとRenderなど、別のところで書き換えた分は、TTL(秒)が過ぎたら読み直す
"""
import threading
import time

_lock = threading.Lock()
_store: dict[str, tuple[float, object]] = {}

TTL = {
    "settings": 120,        # 加減点ルールの設定
    "latest_scores": 900,   # 馬一覧のスコアの絞り込み: 全部の馬の一番新しい出走のレーティング
    "bets": 120,            # 結果一覧の買い方
    "learn": 120,           # 最新の学習結果
    "verdicts": 300,        # 大敗の判定
    "standard": 1800,       # 基準タイム(めったに変わらない)
    "unrated": 600,         # 新馬・障害のレースID
    "course_stats": 1800,   # コース傾向の集計(取り込みのたびに読み直す)
    "fixed_all": 600,       # 的中率: 記録した予想での全レースの精算
    "ai_settle": 1800,      # 結果一覧: 全レースのAIの買い目の精算
    "ai_rank": 1800,        # 的中率: 今の設定での全レースの順位(ai_settle と一緒に作る)
    "pace_table": 3600,     # 展開の指数に使う、コースごとの前半・上がりの平均
    "jockey_table": 3600,   # 芝・ダート別の上位騎手
    "level_index": 3600,    # 相手関係(レースごとの出走馬と、各馬の走りの順番)
    "rr_rows": 120,         # 走りの記録の全件(上の3つを作るときに1回だけ読む。大きいので長く持たない)
    "style_idx": 3600,      # 馬一覧の脚質: 馬ごとの走りの通過順(新しい順)
    "course_style": 86400,  # コースごとの脚質の有利さ(走りの記録の全件から作る。取り込みのたびに作り直す)
}


_build_locks: dict[str, threading.Lock] = {}

# データベースにも置いておく重い集計。PC(自分用)では作ったら保存し、Render(見るだけ)では作らずに読む。
# Render は使えるメモリが512MBしかなく、走りの記録の全件(約9万件)から作ると、それだけであふれるため。
PERSIST = {"pace_table", "jockey_table", "level_index", "course_style", "style_idx"}


def _save_blob(key: str, value):
    import pickle
    import zlib
    from datetime import datetime
    from sqlmodel import Session
    from database import engine
    from rating_models import CacheBlob
    try:
        data = zlib.compress(pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL), 6)
        with Session(engine) as s:
            row = s.get(CacheBlob, key) or CacheBlob(key=key)
            row.data = data
            row.updated_at = datetime.now().isoformat(timespec="seconds")
            s.add(row)
            s.commit()
    except Exception as e:
        print(f"[注意] 集計 {key} をデータベースに置けませんでした: {e}")


def _load_blob(key: str):
    """データベースに置いてある集計。無ければ None。"""
    import pickle
    import zlib
    from sqlmodel import Session
    from database import engine
    from rating_models import CacheBlob
    try:
        with Session(engine) as s:
            row = s.get(CacheBlob, key)
            return pickle.loads(zlib.decompress(row.data)) if row and row.data else None
    except Exception as e:
        print(f"[注意] 集計 {key} をデータベースから読めませんでした: {e}")
        return None


def _persisted(key: str, loader):
    """PERSIST の集計の読み方。見るだけのとき(Render)はデータベースから、自分用のときは作って保存する。"""
    import site_mode
    if site_mode.READ_ONLY:
        value = _load_blob(key)
        if value is not None:
            return value
        return loader()          # まだ置いていなければ、しかたなく作る
    value = loader()
    threading.Thread(target=_save_blob, args=(key, value), daemon=True).start()
    return value


def get(key: str, loader):
    """key のデータを返す。無いか古ければ loader() で読み直しておいておく。
    同じ key を同時に作らない(画面がいくつも同時に開くと、重い集計を何個も同時に作ってメモリがあふれるため)。
    2つめ以降は、1つめが作り終わるのを待って、それを使う。"""
    now = time.time()
    with _lock:
        hit = _store.get(key)
        if hit and now - hit[0] < TTL.get(key, 120):
            return hit[1]
        build_lock = _build_locks.setdefault(key, threading.Lock())
    with build_lock:
        with _lock:                       # 待っている間に、ほかの人が作り終えていたらそれを使う
            hit = _store.get(key)
            if hit and time.time() - hit[0] < TTL.get(key, 120):
                return hit[1]
        value = _persisted(key, loader) if key in PERSIST else loader()
        with _lock:
            _store[key] = (time.time(), value)
    return value


# 取り込んだデータだけで決まる重い集計。設定の保存などでは捨てない(取り込みのときは全部捨てる)
HEAVY = {"pace_table", "jockey_table", "level_index", "course_stats", "standard", "unrated", "rr_rows", "style_idx", "course_style"}


def put(key: str, value):
    """計算したデータを覚えておく(get の loader の外で作ったものを入れたいとき)。"""
    with _lock:
        _store[key] = (time.time(), value)


def peek(key: str):
    """覚えていて古くなければ返す。無ければ None(読み直しはしない)。"""
    with _lock:
        hit = _store.get(key)
        if hit and time.time() - hit[0] < TTL.get(key, 120):
            return hit[1]
    return None


def clear_light():
    """設定の保存などのあと: 重い集計(HEAVY)は残して、ほかを捨てる。"""
    with _lock:
        for k in list(_store):
            if k not in HEAVY:
                _store.pop(k, None)


def clear(*keys: str):
    """書き換えたデータを捨てる。keys を渡さなければ全部捨てる。"""
    with _lock:
        if not keys:
            _store.clear()
        for k in keys:
            _store.pop(k, None)
