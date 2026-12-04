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