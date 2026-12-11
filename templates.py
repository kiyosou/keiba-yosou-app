from fastapi.templating import Jinja2Templates

from waku import pick_waku

templates = Jinja2Templates(directory="templates")
# どの画面からでも枠番を出せるようにする(馬番の色分けに使う)
templates.env.globals["pick_waku"] = pick_waku

# レースの格付け(GI・GII・GIII・リステッド)の印
from race_class import grade_of, GRADE_RE  # noqa: E402
templates.env.globals["grade_of"] = grade_of
templates.env.globals["strip_grade"] = lambda name: GRADE_RE.sub("", name or "")
