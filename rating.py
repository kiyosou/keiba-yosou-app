"""レーティング(加点・減点方式)の計算。

合計点 = 能力値 + 当日の加減点(ルールごと) + 手動の加減点

■ 能力値
  過去走1走ごとに「走りの内容点」を出し、直近5走を「前走ほど重く」平均する
  (初期値: 前走35% ・2走前25% ・3走前20% ・4走前12% ・5走前8%。走数が少なければ、ある分で割り直す)。
    走りの内容点 = そのレースのクラスの基礎点 + 時計の補正
    ・クラスの基礎点 … そのクラスを「平均的な勝ちタイムで勝った馬」の点(未勝利40、G1 100 など)
    ・時計の補正 …… 基準タイム(勝ちタイムの平均)より速ければプラス、遅ければマイナス。
                    1600mに換算して1秒あたり time_coef 点(上限 ±time_clip)。馬場状態のぶんは基準タイムを補正してから比べる。
    ・基準タイムが無い条件では、時計の代わりに着順で補正する。

■ 人気と着順の差(大敗)
  着順が「人気 + 6」より悪い走りを大敗とする(例: 2番人気で8着以下、7番人気で13着以下)。
    ・6番人気以下の大敗 … 力負けとみなし、時計のプラスは付けずに -15点。
    ・1〜5番人気の大敗 … 不利や展開のせいかもしれないので「要確認」にする。
        自分で「不利」と判定 → その走は平均に入れない
        自分で「力負け」と判定 → 人気薄の大敗と同じく -15点
        判定するまで → ふつうに計算する

■ 当日の加減点
  ルールごとに「当てはまる度合い x」(当てはまれば1、斤量差のように数で表すものはその数)を出し、
  x × そのルールの点数 を足す。
  → 合計点は「重み × 入力」の和 Σ wᵢxᵢ になっていて、生体情報工学の形式ニューロンの内部状態 u と同じ形。
    だから各ルールの点数(重み)は、結果のデータから学習できる(learning.py)。

このファイルはデータベースに触らない(計算だけ)ので、単体でテストできる。
"""
import math
import re
import unicodedata
from datetime import date as Date

from parsing import infer_class

JRA_VENUES = {"札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉"}

# ---------------------------------------------------------------------------
# 初期設定(画面の「加減点ルール設定」で変更できる)
# (キー, 表示名, 種類, 初期値, 文字の設定, 説明)
# ---------------------------------------------------------------------------
DEFAULT_SETTINGS = [
    # クラスの基礎点(そのクラスを平均的な勝ちタイムで勝ったときの点)
    ("base_shinba", "新馬", "base", 38, "", ""),
    ("base_misho", "未勝利", "base", 40, "", ""),
    ("base_1win", "1勝クラス", "base", 52, "", ""),
    ("base_2win", "2勝クラス", "base", 62, "", ""),
    ("base_3win", "3勝クラス", "base", 72, "", ""),
    ("base_open", "オープン", "base", 80, "", ""),
    ("base_listed", "リステッド", "base", 84, "", ""),
    ("base_g3", "GⅢ", "base", 88, "", ""),
    ("base_g2", "GⅡ", "base", 94, "", ""),
    ("base_g1", "GⅠ", "base", 100, "", ""),
    # 地方・海外の走り(基準タイムが無いので、着順で補正する)
    ("base_jpn1", "地方 JpnⅠ(東京大賞典も)", "base", 96, "", "交流GⅠ。帝王賞・JBC・かしわ記念など"),
    ("base_jpn2", "地方 JpnⅡ", "base", 88, "", "日本テレビ盃・名古屋GP・レディスプレリュードなど"),
    ("base_jpn3", "地方 JpnⅢ", "base", 82, "", "マーキュリーC・ブリーダーズGCなど"),
    ("base_local", "地方の一般戦(C1・B2など)", "base", 42, "", "地方所属のときの走り。未勝利くらいの扱い"),
    ("local_jra_minus", "地方でのJRA交流(○○特別 未勝利など)の差し引き", "base", -4, "",
     "JRAのクラスの点からこれだけ引く(マイナスで書く)"),
    ("base_overseas", "海外(格がわからないレース)", "base", 86, "",
     "海外のGⅠ・GⅡ・GⅢとわかるレースは、JRAの同じ格の点を使う。わからないものはGⅢくらいとみる"),

    # 計算の係数
    ("time_coef", "時計の補正(1600m換算で1秒あたりの点)", "param", 8, "",
     "基準タイムより1秒速いと何点プラスか。距離が長いほど1秒の重みは小さくする(1600m÷距離 を掛ける)"),
    ("time_clip", "時計の補正の上限(±点)", "param", 15, "", "1回だけ時計が良かった・悪かった走で点が動きすぎないようにする"),
    ("recent_weights", "直近の走りの重み(前走から順に%)", "param", 5, "35,25,20,12,8",
     "カンマ区切り。数の個数が「何走前まで見るか」になる。点数の欄は使わない"),
    ("big_loss_margin", "大敗とみなす着順の差(着順 − 人気 がこれ以上)", "param", 6, "",
     "6なら、2番人気で8着以下・7番人気で13着以下が大敗"),
    ("big_loss_pop", "自動で減点する人気(この人気より下の大敗)", "param", 6, "",
     "6なら6番人気以下の大敗を自動で減点。それより上の人気の大敗は「要確認」にする"),
    ("big_loss_penalty", "大敗(力負け)の走りの減点", "param", -15, "", "時計のプラスも付けない"),
    ("margin_coef", "着差の補正(1600m換算で1秒あたりの点)", "param", 10, "",
     "1着との差(勝った馬は2着との差)で内容点を上げ下げする。1200mなら1600/1200倍、2400mなら1600/2400倍"),
    ("margin_knee", "着差の補正を半分にする境目(1600m換算の秒)", "param", 1.0, "",
     "この秒数より大きく負けた分は、1秒あたりの点を半分にする(大敗は最後に流していることも多いので)"),
    ("margin_clip", "着差の補正の上限(±点)", "param", 20, "", "大差がついた1走で点が動きすぎないようにする"),
    ("margin_v2", "(内部用: 着差の補正を強くした印)", "meta", 1, "", ""),
    ("level_coef", "相手関係の補正(好走率が平均より10%高いごとの点)", "param", 2, "",
     "過去走のレースに一緒に出ていた馬が、その後の次走でどれだけ好走したか(3着以内、勝ちは1.5回分、"
     "上のクラスでの好走は1クラスごとに1.5倍)で、その走りの内容点を上げ下げする。平均はクラス別。"
     "今回のレースより前の結果だけを数える"),
    ("level_clip", "相手関係の補正の上限(±点)", "param", 5, "", ""),
    ("beaten_coef", "負かした相手の補正(ふつうより1回多く好走するごとの点)", "param", 0.7, "",
     "過去走で自分より後ろだった馬が、次走で好走した数(勝ちは1.5回分、上のクラスは重く)が、"
     "「負かした頭数 × クラスの平均」よりどれだけ多いか"),
    ("beaten_clip", "負かした相手の補正の上限(±点)", "param", 3, "", ""),
    ("jockey_min_rate", "上位騎手の最低ライン(芝・ダート別の3着内率 %)", "param", 30, "",
     "上位騎手のリストの騎手でも、今回の芝・ダートでの3着内率がこれ未満なら上位騎手にしない(30騎乗以上の騎手だけ判定)"),
    ("going_turf_yaya", "芝・稍重のとき基準タイムに足す秒(1000mあたり)", "param", 0.3, "", ""),
    ("going_turf_omo", "芝・重のとき基準タイムに足す秒(1000mあたり)", "param", 0.6, "", ""),
    ("going_turf_furyo", "芝・不良のとき基準タイムに足す秒(1000mあたり)", "param", 1.0, "", ""),
    ("going_dirt_yaya", "ダート・稍重のとき基準タイムに足す秒(1000mあたり)", "param", -0.2, "",
     "ダートは水分を含むと速くなるのでマイナス"),
    ("going_dirt_omo", "ダート・重のとき基準タイムに足す秒(1000mあたり)", "param", -0.4, "", ""),
    ("going_dirt_furyo", "ダート・不良のとき基準タイムに足す秒(1000mあたり)", "param", -0.5, "", ""),

    # 当日の加減点ルール
    ("jockey_top", "上位騎手が続けて騎乗(芝・ダート別)", "rule", 3, "C.ルメール,川田将雅,戸崎圭太,坂井瑠星,横山武史,松山弘平,岩田望来,武豊,R.ムーア,西村淳也,鮫島克駿,菅原明良",
     "ここに書いた騎手(カンマ区切り)の中から、今回の芝・ダートでの3着内率が「上位騎手の最低ライン」以上の騎手だけを上位騎手にする。"
     "騎乗数が少なくて率が出せない騎手(短期免許など)は、そのまま上位騎手にする"),
    ("jockey_change_top", "乗り替わりで上位騎手に", "rule", 4, "", "前走と騎手が違い、今回が上位騎手(「続けて騎乗」とは重ならない)"),
    ("jockey_change", "乗り替わり(上位騎手以外に)", "rule", -2, "", "前走と騎手が違い、今回が上位騎手ではない"),
    ("jockey_rules_v2", "(内部用: 騎手のルールを重ならない形にした印)", "meta", 1, "", ""),
    ("dist_fit", "距離適性(同じ馬場・距離±200mでの好走)", "rule", 3, "",
     "段階的: 3着以内の回数 ÷ (その条件を走った回数 + 1)。1回走って1回好走=0.5、3回中3回=0.75 → × この点"),
    ("dist_change", "前走から距離が400m以上変わる", "rule", -2, "", ""),
    ("course_fit", "コース適性(同じ競馬場・同じ馬場での好走)", "rule", 2, "", "段階的: 3着以内の回数 ÷ (その条件を走った回数 + 1) × この点"),
    ("surface_change", "前走と芝・ダートが違う", "rule", -2, "", ""),
    ("heavy_good", "道悪の日で、道悪での好走", "rule", 3, "", "レースの馬場状態が「重」か「不良」のときだけ。段階的: 3着以内の回数 ÷ (その条件を走った回数 + 1) × この点"),
    ("heavy_bad", "道悪の日で、道悪を2走以上走って全部6着以下", "rule", -3, "", ""),
    ("layoff", "休み明け(前走から12週以上)", "rule", -3, "", ""),
    ("short_rest", "連闘・中1週(前走から9日以内)", "rule", -1, "", ""),
    ("class_up", "昇級初戦(前走より上のクラス)", "rule", -2, "", ""),
    ("weight_diff", "斤量が前走より重い(1kgあたり)", "rule", -1, "", "前走より2kg重ければ 2 × この点"),
    ("solo_front", "単騎逃げ(テンの速い馬が自分だけ)", "rule", 4, "", "このメンバーでテン1位で、2位との差が大きい(楽に逃げられそう)"),
    ("front_crowd", "ハイペース予想で、前に行く馬", "rule", -2, "", "テンの速い馬が3頭以上のレース。前に行く度合い(0〜1) × この点"),
    ("closer_benefit", "ハイペース予想で、後ろから行く馬", "rule", 2, "", "後ろから行く度合い(0〜1) × この点"),
    ("front_course", "前が有利な競馬場で、前に行く馬", "rule", 2, "中山",
     "競馬場はカンマ区切り。「中山」なら芝もダートも、「中山芝」「中山ダ」なら片方だけ"),
    # --- コースの特徴 ---
    ("top3_count", "好走経験(JRA平地の3着以内の回数・最大5)", "rule", 0, "",
     "急坂・反対の回りのような「好走した馬にだけ付くルール」の向きを正しく学習するための目印。"
     "好走経験そのものの分はこのルールが受け持つ。初期値は0点(学習のおすすめを見て決める)"),
    ("same_turn_good", "回り適性(今回と同じ回りでの好走)", "rule", 2, "", "段階的: 3着以内の回数 ÷ (その条件を走った回数 + 1) × この点。右回り: 札幌・函館・福島・中山・京都・阪神・小倉 / 左回り: 東京・新潟・中京"),
    ("first_turn", "今回の回り(右/左)を初めて走る", "rule", -2, "", "JRAの平地を2走以上している馬だけ"),
    ("turn_biased", "3着以内が反対の回りに集中している", "rule", -2, "", "3着以内が2回以上あって、全部が今回と反対の回り"),
    ("flat_to_slope", "今回は急坂のコースで、3着以内が急坂以外だけ", "rule", -2, "", "急坂: 中山・阪神・中京(コースの基本データより)"),
    ("local_only", "今回メイン4場で、好走がローカルに偏っている", "rule", -2, "",
     "直近の5着以内のうち、ローカルの方がメイン4場(東京・中山・阪神・京都)より多い"),
    ("inner_turn_front", "内回りのレースで、前に行く馬", "rule", 1, "", "前に行く度合い(0〜1) × この点"),
    ("outer_turn_closer", "外回りのレースで、後ろから行く馬", "rule", 1, "", "後ろから行く度合い(0〜1) × この点"),
    ("short_corner_inner", "1コーナーまでが短いコースで、内枠(1〜2枠)", "rule", 2,
     "東京芝2000,東京芝1800,中山芝1800,中山芝2500,小倉芝1800,札幌芝1500",
     "コースは「競馬場+芝/ダ+距離」をカンマ区切り。Claudeの案なので、違うと思ったら直してください"),
    ("long_start_closer", "スタートが100m延びたコースで、後ろから行く馬", "rule", 2,
     "中京ダ1900,中京芝2200,阪神芝2200,阪神芝2600", "長い方の距離のコース。差し・追込が決まりやすい"),
    ("turf_start_outer", "芝スタートのダートで、外枠(7〜8枠)", "rule", 2, "",
     "芝スタートのコースはコースの基本データから自動(東京ダ1600・中山ダ1200・京都ダ1400・阪神ダ1400と2000・"
     "中京ダ1400・新潟ダ1200・福島ダ1150)。外枠の方が芝を長く走れて、スタートで前に行きやすい"),
    ("short_straight_front", "直線が短いコース(300m未満)で、前に行く馬", "rule", 0, "",
     "札幌・函館・福島・小倉など。前に行く度合い(0〜1) × この点"),
    ("long_straight_closer", "直線が長いコース(450m以上)で、末脚上位", "rule", 0, "",
     "東京・新潟外回り・阪神外回り。末脚の印(最大5頭)が付いた馬"),
    ("course_style", "コースで有利な脚質(2年分のデータから自動)", "rule", 2, "",
     "競馬場×芝ダ×距離の区分(短距離〜長距離)ごとに、脚質ごとの3着内率を走りの記録から計算しておき、"
     "その馬の脚質の3着内率が4つの脚質の平均より10%高ければ +1 × この点(低ければマイナス)。脚質は直近4走の位置を好走ほど重く見て、メンバーの中で順位を付けたもの"),
    # --- 当日のトラックバイアス(その日の結果から自動で計算、または自分で設定) ---
    ("today_front", "今日の馬場(前・後ろ)", "rule", 3, "",
     "前有利なら逃げ・先行が「強さ(-1〜+1)×この点」上がり、差し・追込が同じだけ下がる。差し有利の日は逆"),
    ("today_inner", "今日の馬場(内・外)", "rule", 2, "",
     "内枠有利なら1〜3枠が上がり、6〜8枠が下がる。外枠有利の日は逆"),
    ("kansai_in_kanto", "関東のレースで、関西馬(栗東所属)", "rule", 2, "東京,中山",
     "対象の競馬場はカンマ区切り。所属が入っている出走表だけ"),
    # --- 展開(テン指数・上がり指数・まくり。過去走のタイム・上がり3F・通過順から計算) ---
    # まだ効くか分からないので 0 点から。学習画面の「オッズより得なルール」で確かめてから点を付ける
    ("pace_nige", "展開: 逃げ候補(このメンバーでテン1位)", "rule", 0, "", "テン指数 = 前半(走破タイム−上がり3F)の速さをコースの平均と比べたもの"),
    ("pace_ten", "展開: テン上位(最大5頭)", "rule", 0, "", ""),
    ("pace_makuri", "展開: まくり候補(4角までに位置を上げる)", "rule", 0, "", "1角→4角で頭数の15%以上位置を上げることが多い馬"),
    ("pace_agari", "展開: 末脚上位3頭", "rule", 0, "", "上がり指数 = 上がり3Fをコースの平均と比べ、ペースで補正したもの"),
    ("pace_high_agari", "展開: ハイペース予想で末脚上位", "rule", 0, "", "テンの速い馬が3頭以上のレース"),
    ("pace_slow_front", "展開: スロー予想で前に行ける馬", "rule", 0, "", "テンの速い馬がいないレースで、1角で前の方にいることが多い馬"),
]

RULE_KEYS = [s[0] for s in DEFAULT_SETTINGS if s[2] == "rule"]

# ルールの種類(設定・学習の画面で見出しごとにまとめる。ゆくゆくは「展開重視」のように種類ごとに使う・使わないを選ぶ土台)
RULE_GROUPS = [
    ("騎手", ["jockey_top", "jockey_change_top", "jockey_change"]),
    ("ローテーション", ["layoff", "short_rest", "class_up", "weight_diff", "dist_change", "surface_change"]),
    ("馬場", ["today_front", "today_inner", "heavy_good", "heavy_bad", "front_course"]),
    ("コース", ["short_corner_inner", "turf_start_outer", "inner_turn_front", "outer_turn_closer",
               "short_straight_front", "long_straight_closer", "long_start_closer", "course_style"]),
    ("展開", ["solo_front", "front_crowd", "closer_benefit", "pace_nige", "pace_ten", "pace_makuri",
             "pace_agari", "pace_high_agari", "pace_slow_front"]),
    ("適性・実績", ["dist_fit", "course_fit", "same_turn_good", "first_turn", "turn_biased", "flat_to_slope",
                  "local_only", "top3_count"]),
    ("その他", ["kansai_in_kanto"]),
]
GROUP_OF = {k: g for g, keys in RULE_GROUPS for k in keys}


def group_rules(items: list, key=lambda it: it["key"]) -> list:
    """ルールの一覧を [(種類, [ルール…]), …] に分ける(種類の順、種類の中は RULE_GROUPS の順)。
    どの種類にも入っていないルールは「その他」に入れる。"""
    order = {k: i for i, (_, keys) in enumerate(RULE_GROUPS) for k in keys}
    out = {g: [] for g, _ in RULE_GROUPS}
    for it in sorted(items, key=lambda it: order.get(key(it), 10 ** 6)):
        out[GROUP_OF.get(key(it), "その他")].append(it)
    return [(g, out[g]) for g, _ in RULE_GROUPS if out[g]]
OLD_JOCKEY_TEXT = "C.ルメール,川田将雅,戸崎圭太,坂井瑠星,横山武史,松山弘平,岩田望来,武豊,R.ムーア,西村淳也,鮫島克駿,菅原明良"   # 前の初期値(これのままなら「自動」に切りかえる)


def settings_to_dict(rows) -> dict:
    """RatingSetting の行(または初期設定)を {キー: {"value":..,"text":..,"enabled":..,"label":..}} にする。"""
    result = {}
    for key, label, kind, value, text, note in DEFAULT_SETTINGS:
        result[key] = {"label": label, "kind": kind, "value": float(value), "text": text, "enabled": True, "note": note}
    for r in rows or []:
        if r.key in result:
            result[r.key].update({"value": float(r.value), "text": r.text, "enabled": bool(r.enabled)})
    return result


# ---------------------------------------------------------------------------
# クラス
# ---------------------------------------------------------------------------
CLASS_RANK = {"shinba": 0, "misho": 0, "1win": 1, "2win": 2, "3win": 3,
              "open": 4, "listed": 4, "g3": 4, "g2": 4, "g1": 4}


def class_key(text: str) -> str:
    """「アルゼンチン GⅡ」「2勝クラス」などから、クラスのキー(g2 / 2win など)を決める。"""
    # NFKC で「GⅡ」は「GII」になる。III → II → I の順に調べる
    t = unicodedata.normalize("NFKC", text or "")
    if re.search(r"GIII|G3", t):
        return "g3"
    if re.search(r"GII|G2", t):
        return "g2"
    if re.search(r"GI|G1", t):
        return "g1"
    if re.search(r"(^|\s)L($|\s)|リステッド", t):
        return "listed"
    if "新馬" in t:
        return "shinba"
    if "未勝利" in t:
        return "misho"
    if "1勝" in t or "500万" in t:
        return "1win"
    if "2勝" in t or "1000万" in t:
        return "2win"
    if "3勝" in t or "1600万" in t:
        return "3win"
    return "open"


def class_points(text: str, s: dict) -> float:
    return s["base_" + class_key(text)]["value"]


def is_jump(run: dict) -> bool:
    text = run.get("class_text", "")
    return ("障害" in text or "J･G" in text or "J・G" in text or "ジャンプ" in text
            or str(run.get("final_3f", "")).startswith("1F"))


def is_flat_jra(run: dict) -> bool:
    return run.get("venue") in JRA_VENUES and not is_jump(run)


# 地方の競馬場(出走表の略し方も入れる)
LOCAL_VENUES = {"帯広", "門別", "盛岡", "水沢", "浦和", "船橋", "大井", "川崎", "金沢", "笠松",
                "名古", "名古屋", "園田", "姫路", "高知", "佐賀"}

# 地方の交流重賞(出走表では名前が途中で切れて、格が書いていないことがあるので、名前の頭で探す)
JPN_RACES = {
    "jpn1": ["川崎記念", "かしわ記念", "さきたま杯", "帝王賞", "ジャパンD", "ジャパンダート", "南部杯", "MCS南部",
             "マイルチャンピオンシップ南部", "JBC", "全日本2歳", "東京大賞典", "羽田盃", "東京ダービー"],
    "jpn2": ["東京盃", "日本テレビ", "レディスプレ", "エンプレス", "ダイオライト", "名古屋GP", "名古屋グランプリ",
             "浦和記念", "関東オークス", "兵庫チャンピオン", "兵庫ジュニア", "京浜盃", "不来方賞"],
    "jpn3": ["TCK女王", "佐賀記念", "兵庫女王", "黒船賞", "マリーン", "かきつばた", "東京スプリント", "北海道スプリント",
             "名古屋大賞典", "スパーキングレディ", "マーキュリー", "クラスター", "ブリーダーズ", "サマーチャンピオン",
             "白山大賞典", "兵庫ゴールド", "北海道2歳優", "エーデルワイス", "クイーン賞", "雲取賞"],
}


def run_kind(run: dict) -> str:
    """"jra" / "local"(地方) / "overseas"(海外) / ""(わからない)"""
    venue = run.get("venue", "")
    if venue in JRA_VENUES:
        return "jra"
    if venue in LOCAL_VENUES:
        return "local"
    return "overseas" if venue else ""


def jpn_grade(text: str) -> str:
    """地方の交流重賞の格(jpn1 / jpn2 / jpn3)。一般戦なら ""。"""
    t = unicodedata.normalize("NFKC", text or "")
    if re.search(r"JpnIII|Jpn3", t):
        return "jpn3"
    if re.search(r"JpnII|Jpn2", t):
        return "jpn2"
    if re.search(r"JpnI|Jpn1|GI(?!I)|G1", t):
        return "jpn1"      # 地方で「GⅠ」と書いてあるのは東京大賞典
    for grade, names in JPN_RACES.items():
        if any(t.startswith(unicodedata.normalize("NFKC", n)) for n in names):
            return grade
    return ""


# 海外の主なレース(出走表では名前が途中で切れて、格が書いていないので、名前の頭で探す)
OVERSEAS_RACES = {
    "g1": ["キングジョー", "英チャ", "凱旋門", "香港ヴァーズ", "香港C", "香港カップ", "香港マイル", "香港スプリント",
           "QE2世", "クイーンエリザベス2世", "Cマイル", "チャンピオンズマイル", "英インター", "インターナショナル",
           "ヨークシャO", "ヨークシャーオークス", "プリンスW", "プリンスオブウェールズ", "コロネショ", "コロネーション",
           "サンクル", "ジャック・ル", "ジャックル", "オイロパ", "バーデン大賞", "BC", "ブリーダーズC",
           "ドバイWC", "ドバイワールド", "ドバイシーマ", "ドバイターフ", "ドバイゴールデン", "サウジC", "サウジカップ",
           "コックスプレ", "メルボルンC", "エクリプス", "愛チャンピオン", "愛ダービー", "愛オークス", "英ダービー",
           "英オークス", "英2000", "英1000", "仏ダービー", "ジョッケクルブ", "ディアヌ", "パリ大賞", "ゴールドC",
           "アスコットゴールド", "ムーラン", "ヴェルメイユ", "オペラ賞", "イスパーン", "ガネー", "ロッキンジ",
           "クイーンアン", "セントジェームズ", "サセックス", "ジュライC", "ナンソープ", "アベイ", "フォレ賞",
           "チリダービー", "智セントレジ", "グランクリテ", "Lアメリ", "ラテンアメリカ", "ペガサスWC", "ペガサスワールド"],
    "g2": ["ハードウィ", "シャンテ大賞", "シャンティイ大賞", "フォワ賞", "ニエル賞", "ドラール", "UAEダービー",
           "UAダービー", "ネオム", "1351ターフ", "コリアC", "コリアカップ", "コリアスプリント"],
    "g3": ["ブリガディア", "バリーローン"],
}


def overseas_grade(text: str) -> str:
    """海外のレースの格(g1 / g2 / g3)。わからなければ ""。"""
    key = class_key(text)
    if key in ("g1", "g2", "g3", "listed") and re.search(r"G|リステッド|(^|\s)L($|\s)",
                                                         unicodedata.normalize("NFKC", text or "")):
        return key
    t = unicodedata.normalize("NFKC", text or "")
    for grade, names in OVERSEAS_RACES.items():
        if any(t.startswith(unicodedata.normalize("NFKC", n)) for n in names):
            return grade
    return ""


JRA_CLASS_WORDS = ("新馬", "未勝利", "1勝", "2勝", "3勝", "500万", "1000万", "1600万")


def nonjra_base(run: dict, s: dict) -> tuple[float, str]:
    """地方・海外の走りの基礎点と、その説明。"""
    text = run.get("class_text", "")
    if run_kind(run) == "local":
        g = jpn_grade(text)
        if g:
            return s["base_" + g]["value"], {"jpn1": "JpnⅠ", "jpn2": "JpnⅡ", "jpn3": "JpnⅢ"}[g]
        t = unicodedata.normalize("NFKC", text)
        if any(w in t for w in JRA_CLASS_WORDS):
            return class_points(text, s) + s["local_jra_minus"]["value"], "地方でのJRA交流"
        return s["base_local"]["value"], "地方の一般戦"
    g = overseas_grade(text)
    if g:
        return s["base_" + g]["value"], "海外" + {"g1": "GⅠ", "g2": "GⅡ", "g3": "GⅢ", "listed": "L"}[g]
    return s["base_overseas"]["value"], "海外"


def class_rank_of_run(run: dict) -> int:
    """昇級の判定に使うクラスの順位(0=新馬・未勝利 〜 4=オープン以上)。"""
    kind = run_kind(run)
    text = run.get("class_text", "")
    if kind == "local":
        if jpn_grade(text):
            return 4
        t = unicodedata.normalize("NFKC", text)
        if any(w in t for w in JRA_CLASS_WORDS):
            return CLASS_RANK[class_key(text)]
        return 1      # 地方の一般戦は 1勝クラスくらいとみる
    return CLASS_RANK[class_key(text)]


def is_flat_run(run: dict) -> bool:
    """障害以外の走り(JRA・地方・海外)。"""
    return bool(run.get("venue")) and not is_jump(run)


def finish_number(run: dict):
    f = str(run.get("finish", "")).strip()
    return int(f) if f.isdigit() else None


def _parse_date(text: str):
    try:
        y, m, d = (int(x) for x in text.split("-"))
        return Date(y, m, d)
    except (ValueError, AttributeError):
        return None


def age_number(sex_age: str):
    m = re.search(r"(\d+)", sex_age or "")
    return int(m.group(1)) if m else None


def age_category(age: int | None) -> str:
    if age == 2:
        return "2歳"
    if age == 3:
        return "3歳"
    return "古馬"


# ---------------------------------------------------------------------------
# 能力値
# ---------------------------------------------------------------------------
FINISH_POINTS = [(1, 0), (2, -2), (3, -3), (5, -5), (9, -8)]  # (この着順まで, 点)。それより下は -12


def finish_adjust(finish: int) -> float:
    for limit, pts in FINISH_POINTS:
        if finish <= limit:
            return pts
    return -12


def going_adjust_seconds(surface: str, going: str, distance: int, s: dict) -> float:
    g = (going or "").split("/")[0]
    kind = "turf" if surface == "芝" else "dirt"
    key = {"稍重": "yaya", "重": "omo", "不良": "furyo"}.get(g)
    if not key:
        return 0.0
    return s[f"going_{kind}_{key}"]["value"] * distance / 1000


def margin_adjust(run: dict, s: dict) -> tuple[float, str]:
    """着差の補正。margin = 自分のタイム - 1着のタイム(秒)。勝った馬は「- 2着との差」(マイナス)。
    1600m換算で1秒あたり margin_coef 点(margin_knee 秒より大きく負けた分は半分)。上限 ±margin_clip。
    着差が分からない走り(出走表の過去走だけ)は0。"""
    m = run.get("margin")
    if m is None or "margin_coef" not in s or not s["margin_coef"]["enabled"]:
        return 0.0, ""
    dist = run.get("distance") or 1600
    m16 = m * 1600 / dist                                   # 1600m換算の秒
    knee = s["margin_knee"]["value"] if "margin_knee" in s else 99
    if m16 > knee:
        m16 = knee + (m16 - knee) / 2                       # 境目より大きく負けた分は半分
    pts = -s["margin_coef"]["value"] * m16
    clip = s["margin_clip"]["value"]
    pts = round(max(-clip, min(clip, pts)), 1)
    if m < 0:
        return pts, f" ／ {-m:.1f}秒ちぎって勝ち({pts:+.1f})"
    if m == 0 and str(run.get("finish", "")).strip() in ("1", "１"):
        return pts, " ／ 2着と同タイムで勝ち"
    return pts, f" ／ 1着から{m:.1f}秒差({pts:+.1f})"


def run_performance(run: dict, standard_table: dict, horse_age_now: int | None,
                    race_year: int | None, s: dict) -> dict | None:
    """過去走1走の「走りの内容点」。使えない走(障害・中止など)は None。
    地方・海外は基準タイムが無いので、格の点 + 着順の補正で出す。"""
    if not is_flat_run(run):
        return None
    finish = finish_number(run)
    if finish is None:
        return None
    if run_kind(run) != "jra":
        base, label = nonjra_base(run, s)
        pts = finish_adjust(finish)
        m_pts, m_how = margin_adjust(run, s)
        pts += m_pts
        loss = big_loss_status(run, s)
        penalty = 0.0
        exclude = False
        how = f"{label} {finish}着" + m_how
        if loss in ("auto", "chikara"):
            pts = min(pts, 0.0)
            penalty = s["big_loss_penalty"]["value"]
            how += " ／ 大敗(人気薄)" if loss == "auto" else " ／ 大敗(力負けと判定)"
        elif loss == "furi":
            exclude = True
            how += " ／ 大敗(不利と判定→平均に入れない)"
        elif loss == "check":
            how += " ／ 人気馬の大敗(要確認)"
        return {"points": round(base + pts + penalty, 1), "base": base, "adjust": round(pts + penalty, 1),
                "how": how, "run": run, "loss": loss, "exclude": exclude, "used": False, "weight": 0}

    base = class_points(run["class_text"], s)
    ckey = class_key(run["class_text"])

    # そのレースのときの年齢で基準タイムを探す(JRAは1月1日に1歳とる)
    run_date = _parse_date(run.get("date", ""))
    age_then = horse_age_now
    if horse_age_now and race_year and run_date:
        age_then = horse_age_now - (race_year - run_date.year)
    std_class = infer_class(run["class_text"]) if ckey not in ("open", "listed", "g3", "g2", "g1") else "OPEN"
    standard = None
    if run.get("surface") and run.get("distance"):
        standard = standard_table.get((run["venue"], run["surface"], run["distance"],
                                       age_category(age_then), std_class))

    if standard and run.get("time_seconds"):
        adj = going_adjust_seconds(run["surface"], run.get("going", ""), run["distance"], s)
        diff = (standard + adj) - run["time_seconds"]   # プラス = 基準より速い
        pts = s["time_coef"]["value"] * diff * 1600 / run["distance"]
        clip = s["time_clip"]["value"]
        pts = round(max(-clip, min(clip, pts)), 1)
        how = f"基準比 {diff:+.1f}秒"
    else:
        pts = finish_adjust(finish)
        how = f"{finish}着(基準タイムなし)"
    m_pts, m_how = margin_adjust(run, s)
    pts += m_pts
    how += m_how

    # 相手関係(一緒に走った馬のその後の成績)
    lv = run.get("level")
    if lv:
        from race_level import level_points
        l_pts = level_points(lv, s)
        if l_pts:
            pts += l_pts
            up = f"・上のクラスで勝ち{lv['up_wins']}頭" if lv.get("up_wins") else ""
            how += f" ／ 相手関係: 次走{lv['n']}頭で好走{lv['good']:g}回分{up}({l_pts:+.1f})"
        from race_level import beaten_points
        b_pts = beaten_points(lv, s)
        if b_pts:
            pts += b_pts
            how += (f" ／ 負かした相手: {lv['beaten_n']}頭が次走で好走{lv['beaten_good']:g}回分"
                    f"(ふつう{lv['beaten_expect']:g})({b_pts:+.1f})")

    # 人気と着順の差
    loss = big_loss_status(run, s)
    penalty = 0.0
    exclude = False
    if loss in ("auto", "chikara"):
        # 力負け: 時計のプラスは付けず、減点する
        pts = min(pts, 0.0)
        penalty = s["big_loss_penalty"]["value"]
        how += " ／ 大敗(人気薄)" if loss == "auto" else " ／ 大敗(力負けと判定)"
    elif loss == "furi":
        exclude = True
        how += " ／ 大敗(不利と判定→平均に入れない)"
    elif loss == "check":
        how += " ／ 人気馬の大敗(要確認)"
    return {"points": round(base + pts + penalty, 1), "base": base, "adjust": round(pts + penalty, 1),
            "how": how, "run": run, "loss": loss, "exclude": exclude, "used": False, "weight": 0}


def big_loss_status(run: dict, s: dict) -> str:
    """人気と着順の差から、この走りの扱いを決める。
    "" = ふつう / "auto" = 人気薄の大敗(自動で減点) / "check" = 人気馬の大敗(要確認)
    "furi" = 不利と判定済み / "chikara" = 力負けと判定済み"""
    pop = run.get("popularity")
    finish = finish_number(run)
    if not pop or finish is None:
        return ""
    if finish - pop < s["big_loss_margin"]["value"]:
        return ""
    if pop >= s["big_loss_pop"]["value"]:
        return "auto"
    verdict = run.get("verdict", "")
    if verdict == "不利":
        return "furi"
    if verdict == "力負け":
        return "chikara"
    return "check"


def recent_weights(s: dict) -> list[float]:
    """「35,25,20,12,8」→ [35, 25, 20, 12, 8]。読めなければ初期値。"""
    nums = []
    for part in re.split(r"[,、\s]+", s["recent_weights"]["text"] or ""):
        try:
            v = float(part)
        except ValueError:
            continue
        if v > 0:
            nums.append(v)
    return nums or [35, 25, 20, 12, 8]


def ability(runs: list[dict], standard_table: dict, horse_age_now, race_year, race_condition: str,
            s: dict) -> dict:
    """能力値 = 直近の走りの「走りの内容点」を、前走ほど重くして平均したもの。
    「不利」と判定した走りは飛ばして、その次の走りを数える。"""
    weights = recent_weights(s)
    perfs = []      # 画面に出す走り(飛ばした走りも含む)
    counted = []    # 平均に入れる走り
    for run in runs:
        p = run_performance(run, standard_table, horse_age_now, race_year, s)
        if not p:
            continue
        perfs.append(p)
        if p["exclude"]:
            p["weight"] = 0
            continue
        counted.append(p)
        if len(counted) >= len(weights):
            break
    if not counted:
        # 新馬など、使える過去走が無い: 今回のクラスの基礎点 - 8 を仮の値にする
        est = class_points(race_condition, s) - 8
        return {"value": est, "estimated": True, "perfs": perfs, "checks": [p for p in perfs if p["loss"] == "check"]}
    w = weights[:len(counted)]
    total_w = sum(w)
    value = sum(p["points"] * wi for p, wi in zip(counted, w)) / total_w
    for p, wi in zip(counted, w):
        p["weight"] = round(wi / total_w * 100)
        p["used"] = True
    return {"value": round(value, 1), "estimated": False, "perfs": perfs,
            "checks": [p for p in perfs if p["loss"] == "check"]}


# ---------------------------------------------------------------------------
# 当日の加減点(ルールごとの「当てはまる度合い」)
# ---------------------------------------------------------------------------
def _jockey_list(s: dict) -> set:
    return {unicodedata.normalize("NFKC", j).replace(" ", "")
            for j in re.split(r"[,、\n]", s["jockey_top"]["text"]) if j.strip()}


def _norm_name(name: str) -> str:
    return unicodedata.normalize("NFKC", name or "").replace(" ", "").lstrip("▲△☆★◇")


RIGHT_TURN = {"札幌", "函館", "福島", "中山", "京都", "阪神", "小倉"}
LEFT_TURN = {"東京", "新潟", "中京"}
SLOPE_VENUES = {"中山", "阪神", "中京", "東京"}
MAIN_VENUES = {"東京", "中山", "阪神", "京都"}


def turn_of(venue: str) -> str:
    return "右" if venue in RIGHT_TURN else ("左" if venue in LEFT_TURN else "")


def _course_key(venue: str, surface: str, distance) -> str:
    """「中山ダ1200」「東京芝2000」の形にする(設定のコース一覧と比べる用)。"""
    sf = "ダ" if (surface or "").startswith("ダ") else "芝"
    return f"{venue}{sf}{distance}"


def _course_in(race: dict, text: str) -> bool:
    key = _course_key(race.get("venue", ""), race.get("surface", ""), race.get("distance"))
    items = {unicodedata.normalize("NFKC", t).strip().replace("ダート", "ダ").replace("m", "")
             for t in re.split(r"[,、\s]+", text or "") if t.strip()}
    return key in items


def _is_front_course(race: dict, s: dict) -> bool:
    """「前が有利な競馬場」に今回のレースが当てはまるか。設定の例: 中山 / 中山芝 / 中山ダ"""
    venue = race.get("venue", "")
    is_dirt = (race.get("surface") or "").startswith("ダ")
    for item in re.split(r"[,、\s]+", s["front_course"]["text"] or ""):
        item = unicodedata.normalize("NFKC", item).strip()
        if not item or not item.startswith(venue) or not venue:
            continue
        rest = item[len(venue):]
        if rest == "" or (rest.startswith("ダ") and is_dirt) or (rest.startswith("芝") and not is_dirt):
            return True
    return False


def rule_features(entry: dict, runs: list[dict], race: dict, field_styles: list[str], s: dict) -> dict:
    """ルールのキー → 当てはまる度合い(0/1 か、斤量差のような数)。"""
    x = {k: 0.0 for k in RULE_KEYS}
    flat = [r for r in runs if is_flat_jra(r) and finish_number(r) is not None]   # JRAの平地(コースの特徴のルール用)
    usable = [r for r in runs if is_flat_run(r) and finish_number(r) is not None]  # 地方・海外も入れた平地
    last = usable[0] if usable else None
    race_date = _parse_date(race.get("date", ""))
    surface = race.get("surface", "")
    distance = race.get("distance") or 0
    going = (race.get("going") or "").split("/")[0]

    tops = _top_jockeys(s, race)
    jockey = _norm_name(entry.get("jockey", ""))
    prev_jockey = _norm_name(runs[0].get("jockey", "")) if runs else ""
    changed = bool(jockey and prev_jockey and prev_jockey != jockey)
    # 騎手の3つのルールは重ならない(1頭はどれか1つだけ): 上位騎手が続けて / 上位騎手に乗り替わり / それ以外に乗り替わり
    if jockey and jockey in tops:
        if changed:
            x["jockey_change_top"] = 1.0
        else:
            x["jockey_top"] = 1.0
    elif changed:
        x["jockey_change"] = 1.0

    def top3(r):
        f = finish_number(r)
        return f is not None and f <= 3

    x["dist_fit"] = fit_score([r for r in usable if r.get("surface") == surface and r.get("distance")
                               and abs(r["distance"] - distance) <= 200], top3)
    x["course_fit"] = fit_score([r for r in flat if r.get("surface") == surface
                                 and r.get("venue") == race.get("venue")], top3)

    if last:
        if last.get("distance") and distance and abs(last["distance"] - distance) >= 400:
            x["dist_change"] = 1.0
        if last.get("surface") and surface and last["surface"] != surface:
            x["surface_change"] = 1.0
        if CLASS_RANK[class_key(race.get("condition", ""))] > class_rank_of_run(last):
            x["class_up"] = 1.0

    if going in ("重", "不良"):
        heavy = [r for r in usable if (r.get("going") or "").split("/")[0] in ("重", "不良")]
        if any(top3(r) for r in heavy):
            x["heavy_good"] = fit_score(heavy, top3)
        elif len(heavy) >= 2 and all(finish_number(r) >= 6 for r in heavy):
            x["heavy_bad"] = 1.0

    if runs and race_date:
        prev_date = _parse_date(runs[0].get("date", ""))
        if prev_date:
            days = (race_date - prev_date).days
            if days >= 84:
                x["layoff"] = 1.0
            elif 0 < days <= 9:
                x["short_rest"] = 1.0

    if runs and entry.get("weight") and runs[0].get("weight"):
        x["weight_diff"] = max(0.0, float(entry["weight"]) - float(runs[0]["weight"]))

    style = entry.get("running_style", "")
    front, back = front_back(entry, race)
    if front and _is_front_course(race, s):
        x["front_course"] = front

    # --- コースの特徴 ---
    venue = race.get("venue", "")
    turn = turn_of(venue)
    good = [r for r in flat if top3(r)]
    x["top3_count"] = float(min(len(good), 5))
    if turn:
        turns_run = {turn_of(r.get("venue", "")) for r in flat}
        if any(turn_of(r.get("venue", "")) == turn for r in good):
            x["same_turn_good"] = fit_score([r for r in flat if turn_of(r.get("venue", "")) == turn], top3)
        if len(flat) >= 2 and turn not in turns_run:
            x["first_turn"] = 1.0
        if len(good) >= 2 and all(turn_of(r.get("venue", "")) not in ("", turn) for r in good):
            x["turn_biased"] = 1.0
    import course_master as CM
    if CM.is_steep(venue) and good and all(not CM.is_steep(r.get("venue", "")) for r in good):
        x["flat_to_slope"] = 1.0
    if venue in MAIN_VENUES and flat:
        # ローカルで好走していても、メインで通用するとは限らない:
        # 直近の5着以内のうち、ローカルの方がメイン4場より多ければ付ける(5着以内が無ければ付けない)
        recent = flat[:len(recent_weights(s))]
        good5 = [r for r in recent if (finish_number(r) or 99) <= 5]
        n_main5 = sum(1 for r in good5 if r.get("venue") in MAIN_VENUES)
        n_local5 = len(good5) - n_main5
        if n_local5 > n_main5:
            x["local_only"] = 1.0
    info = CM.course_info(venue, race.get("surface", ""), race.get("distance"), race.get("inout", ""))
    if info["inout"] == "内" and front:
        x["inner_turn_front"] = front
    if info["inout"] == "外" and back:
        x["outer_turn_closer"] = back
    if info["straight"] and info["straight"] < CM.SHORT_STRAIGHT and front:
        x["short_straight_front"] = front
    if info["straight"] and info["straight"] >= CM.LONG_STRAIGHT:
        mark = (race.get("pace") or {}).get("marks", {}).get(entry.get("name", ""), {})
        if mark.get("agari_rank"):
            x["long_straight_closer"] = 1.0
    waku = entry.get("waku") or 0
    if waku and waku <= 2 and _course_in(race, s["short_corner_inner"]["text"]):
        x["short_corner_inner"] = 1.0
    if waku >= 7 and (info["turf_start"] or _course_in(race, s["turf_start_outer"]["text"])):
        x["turf_start_outer"] = 1.0
    if back and _course_in(race, s["long_start_closer"]["text"]):
        x["long_start_closer"] = back
    bf = race.get("bias_front") or 0.0
    if bf and (front or back):
        # 前有利(bf>0)なら前に行く度合いのぶん上がり、後ろから行く度合いのぶん下がる
        x["today_front"] = round(bf * (front - back), 2)
    bi = race.get("bias_inner") or 0.0
    if bi and waku:
        if waku <= 3:
            x["today_inner"] = round(bi, 2)
        elif waku >= 6:
            x["today_inner"] = round(-bi, 2)
    kanto = {t.strip() for t in re.split(r"[,、\s]+", s["kansai_in_kanto"]["text"] or "") if t.strip()}
    if entry.get("stable") == "栗東" and venue in kanto:
        x["kansai_in_kanto"] = 1.0
    if race.get("course_style"):
        import course_style as CS
        x["course_style"] = CS.advantage(race["course_style"], venue, race.get("surface", ""),
                                         race.get("distance"), style)
    if race.get("pace"):
        from pace import pace_features
        x.update(pace_features(entry.get("name", ""), race["pace"]))
    pace = race.get("pace") or {}
    kind = pace.get("kind", "")
    if pace.get("profiles"):
        # テン指数から出した展開の予想を使う
        mark = pace.get("marks", {}).get(entry.get("name", ""), {})
        if mark.get("nige") and kind == "solo":
            x["solo_front"] = 1.0
        if kind == "high":
            x["front_crowd"] = front
            x["closer_benefit"] = back
    else:
        # 展開の指数が無いとき(手元で試すときなど)は、前の脚質の数え方
        n_front = sum(1 for st in field_styles if st == "逃げ")
        if style == "逃げ" and n_front == 1:
            x["solo_front"] = 1.0
        if n_front >= 3:
            x["front_crowd"] = front
            x["closer_benefit"] = back
    return x


def fit_score(runs: list[dict], good) -> float:
    """適性の段階的な点(0〜1未満): 好走の回数 ÷ (走った回数 + 1)。
    1回走って1回好走=0.5、2回中2回=0.67、3回中3回=0.75、5回中1回=0.17。
    走った回数が少ないほど割り引かれ、何度も好走している馬ほど 1 に近づく。"""
    if not runs:
        return 0.0
    n_good = sum(1 for r in runs if good(r))
    return round(n_good / (len(runs) + 1), 2)


def front_back(entry: dict, race: dict) -> tuple[float, float]:
    """前に行く度合い・後ろから行く度合い(それぞれ 0〜1)。
    直近4走の1コーナーの位置(頭数で割った割合)の平均から出す: 0.1(ほぼ先頭)→前1.0、0.5→どちらも0、0.9→後ろ1.0。
    展開の指数が無ければ、脚質から(逃げ1.0・先行0.6 / 差し0.6・追込1.0)。"""
    prof = (race.get("pace") or {}).get("profiles", {}).get(entry.get("name", ""), {})
    first = prof.get("first")
    if first is not None:
        front = max(0.0, min(1.0, (0.5 - first) / 0.4))
        back = max(0.0, min(1.0, (first - 0.5) / 0.4))
        return round(front, 2), round(back, 2)
    style = entry.get("running_style", "")
    return {"逃げ": (1.0, 0.0), "先行": (0.6, 0.0), "差し": (0.0, 0.6), "追込": (0.0, 1.0)}.get(style, (0.0, 0.0))


def _top_jockeys(s: dict, race: dict) -> set:
    """上位騎手: 設定のリストの騎手のうち、今回の芝・ダートでの3着内率が最低ライン以上の騎手。
    race["jockey_rates"] = {騎手: (3着内率, 騎乗数)}(今回の芝・ダートの分)が無ければ、リストの全員。"""
    names = _jockey_list(s)
    rates = race.get("jockey_rates")
    if rates is None:
        return names
    line = s["jockey_min_rate"]["value"] / 100
    keep = set()
    for n in names:
        rate, rides = rates.get(n, (None, 0))
        if rides < JOCKEY_MIN_RIDES or rate is None or rate >= line:
            keep.add(n)
    return keep


JOCKEY_MIN_RIDES = 30


def rate_horse(entry: dict, runs: list[dict], race: dict, field_styles: list[str],
               standard_table: dict, s: dict, manual: float = 0.0) -> dict:
    """1頭の合計点と内訳。"""
    race_date = _parse_date(race.get("date", ""))
    abil = ability(runs, standard_table, age_number(entry.get("sex_age", "")),
                   race_date.year if race_date else None, race.get("condition", ""), s)
    feats = rule_features(entry, runs, race, field_styles, s)
    items = []
    rule_sum = 0.0
    for key in RULE_KEYS:
        st = s[key]
        if not st["enabled"] or feats[key] == 0 or st["value"] == 0:
            continue
        pts = round(feats[key] * st["value"], 1)
        rule_sum += pts
        items.append({"key": key, "label": st["label"], "x": feats[key], "points": pts})
    total = round(abil["value"] + rule_sum + (manual or 0.0), 1)
    return {"ability": abil, "features": feats, "items": items,
            "rule_sum": round(rule_sum, 1), "manual": manual or 0.0, "total": total}


def model_probability(weights: dict, ability_value: float, feats: dict, race_mean: float = 60.0) -> float:
    """学習した重みで「3着以内に来る確率」を出す(ロジスティック回帰 = シグモイド(Σwx))。
    新しい学習では、能力値を「そのレースの平均との差」で使う。"""
    base = race_mean if weights.get("ability_relative") else 60.0
    u = weights.get("bias", 0.0) + weights.get("ability", 0.0) * (ability_value - base) / 10
    for k, v in feats.items():
        u += weights.get(k, 0.0) * v
    return 1 / (1 + math.exp(-max(-30, min(30, u))))


# ---------------------------------------------------------------------------
# 当日のトラックバイアス
# ---------------------------------------------------------------------------
def track_bias(races: list[dict]) -> dict:
    """その日のレース結果から、前有利か差し有利か・内枠有利か外枠有利かを計算する。
    races: [{"label":.., "results": [{"finish": 1, "corner_last": 3, "waku": 2}, ...]}, ...]
    1〜3着の馬の「4コーナーの位置(先頭0〜最後方1)」と「枠(内0〜外1)」の平均を、真ん中(0.5)と比べる。
    レース数が少ないうちは弱めに出す(4レースで100%)。"""
    pos, wk, used = [], [], []
    for r in races:
        res = r["results"]
        n = sum(1 for x in res if x.get("corner_last"))
        if n < 5:
            continue
        top = [x for x in res if x["finish"] and x["finish"] <= 3]
        p = [(x["corner_last"] - 1) / (n - 1) for x in top if x.get("corner_last")]
        w = [(x["waku"] - 1) / 7 for x in top if x.get("waku")]
        if p:
            pos.append(sum(p) / len(p))
        if w:
            wk.append(sum(w) / len(w))
        used.append({"label": r["label"], "pos": [x.get("corner_last") for x in sorted(top, key=lambda t: t["finish"])], "n": n})
    if not pos:
        return {"front": 0.0, "inner": 0.0, "races": used, "n": 0}
    weight = min(1.0, len(pos) / 4)
    avg_pos = sum(pos) / len(pos)
    avg_wk = sum(wk) / len(wk) if wk else 0.5
    front = max(-1.0, min(1.0, (0.5 - avg_pos) / 0.25)) * weight
    inner = max(-1.0, min(1.0, (0.5 - avg_wk) / 0.25)) * weight
    return {"front": round(front, 2), "inner": round(inner, 2), "races": used, "n": len(pos),
            "avg_pos": round(avg_pos, 2), "avg_waku": round(avg_wk, 2)}


def bias_label(v: float, kind: str) -> str:
    if kind == "front":
        names = ("差しがかなり有利", "差し有利", "フラット", "前有利", "前がかなり有利")
    else:
        names = ("外枠がかなり有利", "外枠有利", "フラット", "内枠有利", "内枠がかなり有利")
    if v <= -0.6:
        return names[0]
    if v <= -0.2:
        return names[1]
    if v < 0.2:
        return names[2]
    if v < 0.6:
        return names[3]
    return names[4]
