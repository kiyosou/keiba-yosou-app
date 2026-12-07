from fastapi.templating import Jinja2Templates

from waku import pick_waku

templates = Jinja2Templates(directory="templates")
# どの画面からでも枠番を出せるようにする(馬番の色分けに使う)
templates.env.globals["pick_waku"] = pick_waku
