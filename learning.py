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


def clogit_loss(w, races, lam):
    total = sum(_race_loss_grad(w, r["X"], r["order"], False)[0] for r in races)
    return total / max(1, len(races)) + lam / 2 * sum(wi * wi for wi in w)


def train_clogit(races: list[dict], lam: float = 0.01, alpha: float = 0.05, beta: float = 0.9,
                 epochs: int = 100, batch_size: int = 16, n_inits: int = 2, seed: int = 0) -> dict:
    """races: [{"X": [[特徴…], …], "order": [1着の馬の番号, 2着, 3着]}, …]
    ミニバッチ勾配降下法 + モーメンタム法(ロジスティック回帰と同じやり方)で w を学習する。"""
    n = len(races[0]["X"][0])
    rng = random.Random(seed)
    best = None
    for init in range(n_inits):
        w = [rng.uniform(-0.05, 0.05) for _ in range(n)]
        v = [0.0] * n
        order = list(range(len(races)))
        for epoch in range(epochs):
            rng.shuffle(order)
            for start in range(0, len(order), batch_size):
                batch = order[start:start + batch_size]
                grad = [0.0] * n
                for d in batch:
                    _, g = _race_loss_grad(w, races[d]["X"], races[d]["order"], True)
                    for i in range(n):
                        grad[i] += g[i]
                for i in range(n):
                    grad[i] = grad[i] / len(batch) + lam * w[i]
                    v[i] = -alpha * grad[i] + beta * v[i]
                    w[i] += v[i]
        final = clogit_loss(w, races, lam)
        if best is None or final < best["loss"]:
            best = {"w": w, "loss": final, "init": init}
    return best


def blend(p_model: list[float], odds: list[float | None], a: float, b: float) -> list[float]:
    """自分のモデルの勝率と、オッズから出る世間の勝率を組み合わせる(Benter の方法)。
    p ∝ p_model^a × p_market^b 。オッズが1頭でも欠けていたら、自分のモデルの勝率をそのまま返す。"""
    if not odds or any(not o or o <= 0 for o in odds):
        return p_model
    inv = [1 / o for o in odds]
    s = sum(inv)
    p_mkt = [x / s for x in inv]
    return softmax([a * math.log(pm + 1e-12) + b * math.log(pk + 1e-12) for pm, pk in zip(p_model, p_mkt)])


def fit_blend(races: list[dict], steps: int = 400, lr: float = 0.5) -> tuple[float, float]:
    """オッズのあるレースで、組み合わせの a, b を決める(2つの特徴 log p_model, log p_market の条件付きロジット)。
    races: [{"p_model": [...], "odds": [...], "winner": 番号}]"""
    data = []
    for r in races:
        inv = [1 / o for o in r["odds"]]
        s = sum(inv)
        data.append({"X": [[math.log(pm + 1e-12), math.log(x / s + 1e-12)] for pm, x in zip(r["p_model"], inv)],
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
