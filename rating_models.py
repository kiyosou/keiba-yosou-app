"""レーティング(加点・減点方式)で使うテーブル。

create_all は「まだ無いテーブル」しか作らないので、既存の Race / Horse には列を足さず、
別のテーブルとして持たせている。
"""
from sqlmodel import SQLModel, Field
from sqlalchemy import Column, LargeBinary


class RaceInfo(SQLModel, table=True):
    """レースの条件(「3歳以上2勝クラス」「オープン GⅡ」など)。1日分取り込みのときに保存する。"""
    race_id: int = Field(primary_key=True)
    condition: str = ""


class HorseEntry(SQLModel, table=True):
    """出走馬の当日の情報(性齢・斤量・騎手)。"""
    horse_id: int = Field(primary_key=True)
    sex_age: str = ""
    weight: float | None = None
    jockey: str = ""


class HorseLive(SQLModel, table=True):
    """当日に変わる情報(人気・馬体重)。単勝オッズは Horse.odds に入れる。"""
    horse_id: int = Field(primary_key=True)
    popularity: int | None = None
    body_weight: int | None = None
    body_weight_diff: int | None = None
    updated_at: str = ""


class PastRun(SQLModel, table=True):
    """出走馬の過去走(新しい順に run_index = 0, 1, 2 ...)。"""
    id: int | None = Field(default=None, primary_key=True)
    horse_id: int = Field(index=True)
    run_index: int = 0
    date: str = ""
    venue: str = ""
    class_text: str = ""
    finish: str = ""
    field_size: str = ""
    surface: str = ""          # 芝 / ダート / 空(読めないとき)
    distance: int | None = None
    going: str = ""
    time_str: str = ""
    time_seconds: float = 0.0
    corners: str = ""
    final_3f: str = ""
    jockey: str = ""
    weight: float | None = None


class RatingSetting(SQLModel, table=True):
    """クラスの基礎点・時計の換算・加減点ルールの点数。画面から変更できる。"""
    key: str = Field(primary_key=True)
    label: str = ""
    kind: str = "rule"         # base(クラスの基礎点) / param(計算の係数) / rule(加減点)
    value: float = 0.0
    text: str = ""             # 上位騎手の一覧など、文字で持つ設定
    enabled: bool = True
    sort: int = 0
    note: str = ""


class RatingManual(SQLModel, table=True):
    """馬ごとの手動の加減点(パドックの印象などを自分で足し引きする)。"""
    horse_id: int = Field(primary_key=True)
    points: float = 0.0
    note: str = ""


class LearnRun(SQLModel, table=True):
    """結果から加減点を学習した記録。"""
    id: int | None = Field(default=None, primary_key=True)
    created_at: str = ""
    n_races: int = 0
    n_train_races: int = 0
    n_test_races: int = 0
    n_samples: int = 0
    weights_json: str = ""      # 学習した重み {キー: 値}
    suggested_json: str = ""    # 重みを「能力値何点ぶんか」に直した点数 {キー: 点}
    metrics_json: str = ""      # 混同行列・F値など
    params_json: str = ""       # 学習率・正則化などの設定


class PastRunNote(SQLModel, table=True):
    """過去走の人気(PastRun に列を足すと既存のデータベースで使えなくなるので、別のテーブルにする)。"""
    id: int | None = Field(default=None, primary_key=True)
    horse_id: int = Field(index=True)
    run_index: int = 0
    popularity: int | None = None


class RunVerdict(SQLModel, table=True):
    """人気馬(1〜5番人気)が大敗した走りを、自分で見て判定した結果。
    「馬名|日付」をキーにするので、その馬が次に出るレースでも同じ判定が使われる。"""
    key: str = Field(primary_key=True)      # 例: "ローシャムパーク|2025-06-15"
    verdict: str = ""                       # 不利 / 力負け
    note: str = ""


class RaceCourse(SQLModel, table=True):
    """レースの内回り・外回り(「内」「外」、分かれていない競馬場は空)。"""
    race_id: int = Field(primary_key=True)
    inout: str = ""


class RaceTime(SQLModel, table=True):
    """レースの発走時刻(例 "09:50")。JRAの出馬表から取り込む。"""
    race_id: int = Field(primary_key=True)
    post_time: str = ""


class HorseStable(SQLModel, table=True):
    """出走馬の所属(美浦 = 関東馬 / 栗東 = 関西馬)。"""
    horse_id: int = Field(primary_key=True)
    stable: str = ""


class DayBias(SQLModel, table=True):
    """その日・その競馬場・芝/ダートのトラックバイアスを、自分で決めたときの値。
    front: +1 = 前がかなり有利 … -1 = 差しがかなり有利 / inner: +1 = 内枠がかなり有利 … -1 = 外枠がかなり有利
    None は「自動(その日の結果から計算)」。"""
    key: str = Field(primary_key=True)      # 例: "2026-12-06|中山|芝"
    front: float | None = None
    inner: float | None = None


# ---------------------------------------------------------------------------
# 馬の台帳(同じ馬を何度も登録しないための仕組み)
# ---------------------------------------------------------------------------
class HorseMaster(SQLModel, table=True):
    """馬1頭につき1行。レースごとの出走馬(Horse)とは馬名でつながる。"""
    name: str = Field(primary_key=True)
    stable: str = ""            # 美浦 / 栗東
    sex_age: str = ""           # 最後に出走したときの性齢
    updated_at: str = ""


class RunRecord(SQLModel, table=True):
    """1頭の1走につき1行(馬名 + 日付 で1つ)。
    出走表の過去走と、取り込んだ結果の両方から作る。すでにある走りは追加しない。"""
    id: int | None = Field(default=None, primary_key=True)
    horse_name: str = Field(index=True)
    date: str = Field(index=True)
    venue: str = ""
    class_text: str = ""
    finish: str = ""
    field_size: str = ""
    surface: str = ""          # 芝 / ダート / 空
    distance: int | None = None
    going: str = ""
    time_str: str = ""
    time_seconds: float = 0.0
    corners: str = ""
    final_3f: str = ""
    jockey: str = ""
    weight: float | None = None
    popularity: int | None = None
    source: str = ""           # 出走表 / 結果
    style: str = ""            # その走りで実際に走った脚質(4角の位置から。逃げ/先行/差し/追込)


# ---------------------------------------------------------------------------
# 払戻金と、自分の買い目
# ---------------------------------------------------------------------------
class Payout(SQLModel, table=True):
    """レースの払戻金(100円あたり)。結果の取り込み(W行)で入る。"""
    id: int | None = Field(default=None, primary_key=True)
    race_id: int = Field(index=True)
    kind: str = ""             # 単勝 / 複勝 / 枠連 / ワイド / 馬連 / 馬単 / 3連複 / 3連単
    combo: str = ""            # 「11」「11-12」など(馬連・ワイド・3連複は小さい番号から)
    amount: int = 0            # 100円あたりの払戻金
    popularity: int | None = None


class MyBet(SQLModel, table=True):
    """自分で買った(買う)馬券。1点につき1行。"""
    id: int | None = Field(default=None, primary_key=True)
    race_id: int = Field(index=True)
    kind: str = ""             # 単勝 / 馬連
    combo: str = ""            # 単勝「11」、馬連「4-11」(小さい番号から)
    amount: int = 100          # 買った金額(円)
    created_at: str = ""


class RunMargin(SQLModel, table=True):
    """1走の着差(秒)。結果を取り込んだレースだけ(同じレースの全馬のタイムから計算する)。
    margin = 自分のタイム - 1着のタイム。勝った馬は「-(2着のタイム - 自分のタイム)」でマイナスになる。"""
    id: int | None = Field(default=None, primary_key=True)
    horse_name: str = Field(index=True)
    date: str = Field(index=True)
    margin: float = 0.0


# ---------------------------------------------------------------------------
# AIの予想の記録(あとから設定や学習を変えても、回収率が変わらないようにする)
# ---------------------------------------------------------------------------
class AiSnapshot(SQLModel, table=True):
    """結果を取り込んだときに、その時点の設定で出したレーティングの順位を残しておく。
    結果一覧の「AI(予想を固定)」の回収率は、この順位から計算する。"""
    id: int | None = Field(default=None, primary_key=True)
    race_id: int = Field(index=True)
    created_at: str = ""
    ranking_json: str = "[]"   # [{"rank": 1, "umaban": 5, "name": "...", "total": 72.3}, ...]


class CacheBlob(SQLModel, table=True):
    """重い集計(コースの平均・相手関係・コースの脚質など)を、PCで作ったときに置いておく場所。
    Render(見るだけ・メモリ512MB)は、全件から作らずにここから読む。中身は pickle を zlib で縮めたもの。"""
    key: str = Field(primary_key=True)
    updated_at: str = ""
    data: bytes = Field(default=b"", sa_column=Column(LargeBinary))
