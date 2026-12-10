"""結果のデータから加減点の点数を学習する(生体情報工学 第5〜9回の内容をそのまま使う)。

■ モデル(ロジスティック回帰 = シグモイドを活性化関数にした形式ニューロン1個)
    入力  x = (x₀=1, 能力値の入力, ルール1の当てはまり, ルール2, …)
    内部状態 u = Σ wᵢxᵢ            … 加点方式の合計点と同じ形
    出力  p = f(u) = 1 / (1 + e⁻ᵘ)  … 「3着以内に来る確率」
    教師信号 t = 1(3着以内) / 0(4着以下)

■ 損失関数(第7回): 交差エントロピー + L2正則化(第9回)
    L(w) = −(1/D) Σ [ t log p + (1−t) log(1−p) ] + (λ/2) Σ wᵢ²   (w₀ は正則化しない)

■ 勾配(第8・9回のデルタルール。出力層1個・シグモイド・交差エントロピーのとき δ = p − t)
    ∂L/∂wᵢ = (1/D) Σ (p − t) xᵢ + λwᵢ

■ 最適化(第7〜9回)
    ミニバッチ勾配降下法 + モーメンタム法。初期値依存性があるので、初期値を何通りか試して
    訓練データの損失がいちばん小さいものを使う。

■ 評価(第3・5回)
    訓練に使っていない「新しい日付のレース」をテストデータにして、混同行列・正解率・適合率・再現率・F値を出す。
    「予想で上位3頭 = 3着以内と判定」として数える。

外部ライブラリは使わず、式どおりに Python で書いている。
"""
import math
import random


def sigmoid(u: float) -> float:
    u = max(-30.0, min(30.0, u))
    return 1.0 / (1.0 + math.exp(-u))


def predict(w: list[float], x: list[float]) -> float:
    return sigmoid(sum(wi * xi for wi, xi in zip(w, x)))


def loss(w: list[float], X: list[list[float]], T: list[int], lam: float) -> float:
    eps = 1e-12
    total = 0.0
    for x, t in zip(X, T):
        p = predict(w, x)
        total += -(t * math.log(p + eps) + (1 - t) * math.log(1 - p + eps))
    reg = lam / 2 * sum(wi * wi for wi in w[1:])
    return total / max(1, len(X)) + reg


def train_logistic(X: list[list[float]], T: list[int], lam: float = 0.01, alpha: float = 0.1,
                   beta: float = 0.9, epochs: int = 400, batch_size: int = 32,
                   n_inits: int = 5, seed: int = 0) -> dict:
    """ミニバッチ勾配降下法 + モーメンタム法で重み w を学習する。"""
    n = len(X[0])
    rng = random.Random(seed)
    best = None
    for init in range(n_inits):
        w = [rng.uniform(-0.1, 0.1) for _ in range(n)]       # 初期値(乱数)
        v = [0.0] * n                                         # モーメンタムの「勢い」
        order = list(range(len(X)))
        history = []
        for epoch in range(epochs):
            rng.shuffle(order)
            for start in range(0, len(order), batch_size):
                batch = order[start:start + batch_size]
                grad = [0.0] * n
                for d in batch:
                    delta = predict(w, X[d]) - T[d]          # δ = p − t
                    for i in range(n):
                        grad[i] += delta * X[d][i]
                for i in range(n):
                    grad[i] /= len(batch)
                    if i > 0:
                        grad[i] += lam * w[i]                 # L2正則化(荷重減衰)
                    v[i] = -alpha * grad[i] + beta * v[i]     # モーメンタム法
                    w[i] += v[i]
            if epoch % 20 == 0 or epoch == epochs - 1:
                history.append(round(loss(w, X, T, lam), 4))
        final = loss(w, X, T, lam)
        if best is None or final < best["loss"]:
            best = {"w": w, "loss": final, "history": history, "init": init}
    return best


def confusion_top3(races: list[list[tuple[float, int]]]) -> dict:
    """レースごとに、点(または確率)の上位3頭を「3着以内」と判定して混同行列を作る。
    races: [[(予想の値, 実際に3着以内なら1), ...], ...]"""
    tp = fp = fn = tn = 0
    top1_in3 = 0
    for horses in races:
        ranked = sorted(horses, key=lambda h: h[0], reverse=True)
        for idx, (_, t) in enumerate(ranked):
            pred = 1 if idx < 3 else 0
            if pred and t:
                tp += 1
            elif pred and not t:
                fp += 1
            elif not pred and t:
                fn += 1
            else:
                tn += 1
        if ranked and ranked[0][1]:
            top1_in3 += 1
    total = tp + fp + fn + tn
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "accuracy": round((tp + tn) / total, 3) if total else 0.0,
        "precision": round(precision, 3),
        "recall": round(recall, 3),
        "f1": round(f1, 3),
        "top1_in3_rate": round(top1_in3 / len(races), 3) if races else 0.0,
        "n_races": len(races),
    }


# =============================================================================
# 条件付きロジット(レースごとのソフトマックス)
# =============================================================================
"""■ モデル
    馬 i の点   u_i = Σ wₖ xᵢₖ                (今の加点方式の合計点と同じ形)
    勝つ確率    p_i = exp(u_i) / Σ_j exp(u_j)  (同じレースの中で比べる。全馬を足すと 1 になる)

■ 学習(Plackett-Luce / 「順番に勝ち抜く」考え方)
    1着の馬が全馬の中から選ばれ、2着の馬が残りの馬の中から選ばれ、… と考えて、
    実際の1〜3着が起こる確率が大きくなるように w を決める。
    L(w) = −(1/R) Σ_レース Σ_k cₖ [ u_(k着) − log Σ_(まだ残っている馬) exp(u_j) ] + (λ/2) Σ wₖ²
    cₖ は2着・3着ほど小さくする重み(着順が下がるほど偶然が大きいので)。
    勾配は ∂L/∂wₖ = (1/R) Σ Σ cₖ [ Σ_j p_j x_jk − x_(k着)k ] + λwₖ  (ロジスティック回帰の δ = p − t と同じ形)
"""

STAGE_WEIGHTS = (1.0, 0.6, 0.4)     # 1着・2着・3着の重み


def softmax(us: list[float]) -> list[float]:
    m = max(us)
    es = [math.exp(max(-50.0, u - m)) for u in us]
    s = sum(es)
    return [e / s for e in es]


def race_probs(w: list[float], X: list[list[float]]) -> list[float]:
    """1レース分の、各馬の勝つ確率。"""
    return softmax([sum(wi * xi for wi, xi in zip(w, x)) for x in X])


def _race_loss_grad(w: list[float], X: list[list[float]], order: list[int], need_grad: bool):
    n = len(w)
    remaining = list(range(len(X)))
    loss = 0.0
    grad = [0.0] * n if need_grad else None
    for k, winner in enumerate(order[:len(STAGE_WEIGHTS)]):
        if winner not in remaining or len(remaining) < 2:
            break
        c = STAGE_WEIGHTS[k]
        us = [sum(wi * xi for wi, xi in zip(w, X[j])) for j in remaining]
        ps = softmax(us)
        idx = remaining.index(winner)
        loss -= c * math.log(ps[idx] + 1e-12)
        if need_grad:
            for p, j in zip(ps, remaining):
                for i in range(n):
                    grad[i] += c * p * X[j][i]
            for i in range(n):
                grad[i] -= c * X[winner][i]
        remaining.remove(winner)
    return loss, grad


def _sparse(races: list[dict]) -> list[dict]:
    """学習を速くするための下ごしらえ: 0 の入力は計算しても意味がないので、0 でない所だけ持っておく
    (ルールは当てはまらない馬が多いので、ほとんど 0)。"""
    out = []
    for r in races:
        rows = [[(i, v) for i, v in enumerate(x) if v] for x in r["X"]]
        order = [k for k in r["order"][:len(STAGE_WEIGHTS)] if 0 <= k < len(rows)]
        out.append({"rows": rows, "order": order})
    return out


def _sparse_loss_grad(w, race, grad):
    """1レース分の損失を返し、勾配を grad に足す(_race_loss_grad と同じ計算を速くしたもの)。
    点 u はレースで1回だけ計算して、2着・3着の段でも使い回す。"""
    rows = race["rows"]
    us = [sum(w[i] * v for i, v in row) for row in rows]
    remaining = list(range(len(rows)))
    loss = 0.0
    for k, winner in enumerate(race["order"]):
        if winner not in remaining or len(remaining) < 2:
            break
        c = STAGE_WEIGHTS[k]
        m = max(us[j] for j in remaining)
        es = [math.exp(max(-50.0, us[j] - m)) for j in remaining]
        z = sum(es)
        loss -= c * (us[winner] - m - math.log(z))
        if grad is not None:
            for e, j in zip(es, remaining):
                p = c * e / z
                for i, v in rows[j]:
                    grad[i] += p * v
            for i, v in rows[winner]:
                grad[i] -= c * v
        remaining.remove(winner)
    return loss


def clogit_loss(w, races, lam, prior=None):
    sp = races if races and "rows" in races[0] else _sparse(races)
    total = sum(_sparse_loss_grad(w, r, None) for r in sp)
    prior = prior or [0.0] * len(w)
    return total / max(1, len(sp)) + lam / 2 * sum((wi - p) ** 2 for wi, p in zip(w, prior))


def train_clogit(races: list[dict], lam: float = 0.01, alpha: float = 0.05, beta: float = 0.9,
                 epochs: int = 100, batch_size: int = 16, n_inits: int = 1, seed: int = 0,
                 prior: list[float] | None = None, frozen: tuple = ()) -> dict:
    """races: [{"X": [[特徴…], …], "order": [1着の馬の番号, 2着, 3着]}, …]
    ミニバッチ勾配降下法 + モーメンタム法(ロジスティック回帰と同じやり方)で w を学習する。
    条件付きロジットの損失は「お椀型」(凸)なので、どこから始めても同じ答えに近づく → 初期値は1回で十分。
    prior: 重みを「0」ではなく「この値」に近づける(正則化の中心)。オッズ+ルールのモデルでは
    オッズの重みを 1(=オッズをそのまま信じる)に置き、ルールはデータがはっきり示すときだけ動かす。"""
    n = len(races[0]["X"][0])
    prior = prior or [0.0] * n
    sp = _sparse(races)
    rng = random.Random(seed)
    best = None
    for init in range(n_inits):
        w = [p if i in frozen else p + rng.uniform(-0.05, 0.05) for i, p in enumerate(prior)]
        v = [0.0] * n
        order = list(range(len(sp)))
        avg, n_avg = [0.0] * n, 0        # 後半の重みの平均(ミニバッチのぶれを打ち消す)
        for epoch in range(epochs):
            rng.shuffle(order)
            for start in range(0, len(order), batch_size):
                batch = order[start:start + batch_size]
                grad = [0.0] * n
                for d in batch:
                    _sparse_loss_grad(w, sp[d], grad)
                for i in range(n):
                    if i in frozen:          # 固定する重み(オッズの重みを 1 のままにする、など)
                        continue
                    g = grad[i] / len(batch) + lam * (w[i] - prior[i])
                    v[i] = -alpha * g + beta * v[i]
                    w[i] += v[i]
            if epoch >= epochs // 2:
                n_avg += 1
                for i in range(n):
                    avg[i] += (w[i] - avg[i]) / n_avg
        if n_avg:
            w = avg
        final = clogit_loss(w, sp, lam, prior)
        if best is None or final < best["loss"]:
            best = {"w": w, "loss": final, "init": init}
    return best


def blend(p_model: list[float], odds: list[float | None], a: float, b: float) -> list[float]:
    """自分のモデルの勝率と、オッズから出る世間の勝率を組み合わせる(Benter の方法)。
    p ∝ p_model^a × p_market^b 。オッズが1頭でも欠けていたら、自分のモデルの勝率をそのまま返す。"""
    if not odds or not any(o and o > 0 for o in odds):
        return p_model
    # オッズの無い馬(取消・除外など)は勝率0として、残りの馬だけで組み合わせる
    idx = [i for i, o in enumerate(odds) if o and o > 0]
    p_mkt = market_probs([odds[i] for i in idx])
    sub = softmax([a * math.log(p_model[i] + 1e-12) + b * math.log(pk + 1e-12) for i, pk in zip(idx, p_mkt)])
    out = [0.0] * len(odds)
    for i, p in zip(idx, sub):
        out[i] = p
    return out


def market_probs(odds: list[float]) -> list[float]:
    """単勝オッズから出る「世間の見方」の勝率(控除のぶんを除いて、足すと1になるようにする)。"""
    inv = [1 / o for o in odds]
    s = sum(inv)
    return [x / s for x in inv]


def with_market(X: list[list[float]], odds: list[float]) -> list[list[float]]:
    """オッズ+ルールのモデルの入力: 先頭に log(世間の勝率) を付ける。"""
    return [[math.log(p + 1e-12)] + x for p, x in zip(market_probs(odds), X)]


def fit_blend(races: list[dict], steps: int = 400, lr: float = 0.5) -> tuple[float, float]:
    """オッズのあるレースで、組み合わせの a, b を決める(2つの特徴 log p_model, log p_market の条件付きロジット)。
    races: [{"p_model": [...], "odds": [...], "winner": 番号}]"""
    data = []
    for r in races:
        pk = market_probs(r["odds"])
        data.append({"X": [[math.log(pm + 1e-12), math.log(x + 1e-12)] for pm, x in zip(r["p_model"], pk)],
                     "order": [r["winner"]]})
    w = [0.5, 0.5]
    for _ in range(steps):
        grad = [0.0, 0.0]
        for r in data:
            _, g = _race_loss_grad(w, r["X"], r["order"], True)
            grad[0] += g[0]
            grad[1] += g[1]
        w = [w[0] - lr * grad[0] / len(data), w[1] - lr * grad[1] / len(data)]
    return round(w[0], 3), round(w[1], 3)


def log_loss(races: list[dict], probs_of) -> float:
    """1着の馬に付けた勝率の -log の平均(小さいほど当てはまりが良い)。"""
    return sum(-math.log(probs_of(r)[r["order"][0]] + 1e-12) for r in races) / max(1, len(races))


def fisher_diag(w: list[float], races: list[dict]) -> list[float]:
    """重みごとの「情報量」(大きいほど、その重みはデータからはっきり決まっている)。
    条件付きロジットでは、各段(1着・2着・3着)で「残っている馬の中での x のばらつき(確率で重みづけ)」を足したもの。
    標準誤差 ≒ 1 / √情報量 。重み ÷ 標準誤差 が大きいほど「たまたま」ではない。"""
    sp = races if races and "rows" in races[0] else _sparse(races)
    n = len(w)
    info = [0.0] * n
    for race in sp:
        rows = race["rows"]
        us = [sum(w[i] * v for i, v in row) for row in rows]
        remaining = list(range(len(rows)))
        for k, winner in enumerate(race["order"]):
            if winner not in remaining or len(remaining) < 2:
                break
            c = STAGE_WEIGHTS[k]
            m = max(us[j] for j in remaining)
            es = [math.exp(max(-50.0, us[j] - m)) for j in remaining]
            z = sum(es)
            mean = [0.0] * n
            sq = [0.0] * n
            for e, j in zip(es, remaining):
                p = e / z
                for i, v in rows[j]:
                    mean[i] += p * v
                    sq[i] += p * v * v
            for i in range(n):
                info[i] += c * (sq[i] - mean[i] ** 2)
            remaining.remove(winner)
    return info
