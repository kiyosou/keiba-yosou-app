from fastapi.templating import Jinja2Templates

from waku import pick_waku

templates = Jinja2Templates(directory="templates")
# どの画面からでも枠番を出せるようにする(馬番の色分けに使う)
templates.env.globals["pick_waku"] = pick_waku

# レースの格付け(GI・GII・GIII・リステッド)の印
from race_class import grade_of, GRADE_RE  # noqa: E402
templates.env.globals["grade_of"] = grade_of
templates.env.globals["strip_grade"] = lambda name: GRADE_RE.sub("", name or "")

# 見るだけモード(公開用)かどうか。base.html で <body class="read-only"> にして、ボタンなどを隠す
import site_mode  # noqa: E402
templates.env.globals["read_only"] = site_mode.READ_ONLY
templates.env.globals["mail_ready"] = site_mode.mail_ready   # メールの設定があるときだけ「不具合を報告する」を出す

# CSS を書き換えたら、ブラウザに古い CSS を使わせないため、ファイルの更新時刻を ?v= に付ける
import os  # noqa: E402


def static_v(path: str) -> str:
    try:
        return str(int(os.path.getmtime(os.path.join("static", path))))
    except OSError:
        return "0"


templates.env.globals["static_v"] = static_v
