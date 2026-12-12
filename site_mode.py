"""公開用の「見るだけモード」と、不具合のメール通知。

見るだけモード: 環境変数 READ_ONLY=1 のとき(Render で友達に見せる用)。
  ・データを変える操作(GET以外)は、不具合の報告(/report)以外すべて止める
  ・取り込み・編集・設定・学習・お気に入り・自分の買い目の画面は開けない
  ・ボタンやメニューも隠す(base.html の <body class="read-only"> と style.css)
  ・/docs(全部の操作を試せる画面)も閉じる

メール通知: 次の環境変数があるときだけ送る(無ければ何もしない)。
  MAIL_TO   … 送り先(自分のアドレス)
  SMTP_USER … 送信に使う Gmail のアドレス
  SMTP_PASS … その Gmail の「アプリ パスワード」(普段のパスワードではない)
  SMTP_HOST / SMTP_PORT … 省略すると smtp.gmail.com / 587
"""
import os
import smtplib
import threading
import time
from email.message import EmailMessage

READ_ONLY = os.getenv("READ_ONLY", "") in ("1", "true", "yes")

# 見るだけモードで開けない画面(この文字で始まるURL)
BLOCK_PREFIXES = (
    "/day-import", "/import", "/races/add", "/horses/new", "/horses/export", "/horses/import",
    "/horses/paste-import", "/results/input", "/results/paste", "/standard-times/import",
    "/rating/settings", "/rating/learn", "/favorites", "/mybets", "/dev",
    "/docs", "/redoc", "/openapi.json",
)
ALLOW_POST = ("/report",)


def blocked(method: str, path: str, query: str = "") -> bool:
    """見るだけモードで止める操作なら True。"""
    if not READ_ONLY:
        return False
    if method not in ("GET", "HEAD"):
        return not path.startswith(ALLOW_POST)
    if path.endswith("/edit") or path.startswith(BLOCK_PREFIXES):
        return True
    if path.startswith("/results/stats") and "src=me" in query:   # 自分の買い目の成績
        return True
    return False


# ---------------------------------------------------------------------------
# メール
# ---------------------------------------------------------------------------
_last_sent: dict = {}          # 同じ不具合を何通も送らないための記録 {キー: 送った時刻}
_sent_today = {"day": "", "n": 0}
SAME_KEY_GAP = 30 * 60         # 同じ不具合は30分に1通まで
MAX_PER_DAY = 30               # 1日に送る上限


def mail_ready() -> bool:
    return bool(os.getenv("MAIL_TO") and os.getenv("SMTP_USER") and os.getenv("SMTP_PASS"))


def _send(subject: str, body: str):
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = os.getenv("SMTP_USER")
        msg["To"] = os.getenv("MAIL_TO")
        msg.set_content(body)
        host = os.getenv("SMTP_HOST", "smtp.gmail.com")
        port = int(os.getenv("SMTP_PORT", "587"))
        with smtplib.SMTP(host, port, timeout=20) as s:
            s.starttls()
            s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASS"))
            s.send_message(msg)
    except Exception as e:      # メールが送れなくてもアプリは止めない
        print(f"[メール] 送れませんでした: {e}")


def notify(subject: str, body: str, key: str = "") -> bool:
    """メールを送る(裏で送るので画面は待たせない)。送らなかったときは False。"""
    if not mail_ready():
        return False
    now = time.time()
    today = time.strftime("%Y-%m-%d")
    if _sent_today["day"] != today:
        _sent_today.update(day=today, n=0)
    if _sent_today["n"] >= MAX_PER_DAY:
        return False
    if key and now - _last_sent.get(key, 0) < SAME_KEY_GAP:
        return False
    if key:
        _last_sent[key] = now
    _sent_today["n"] += 1
    where = "公開版(見るだけ)" if READ_ONLY else "自分用"
    threading.Thread(target=_send, args=(f"[競馬予想アプリ・{where}] {subject}", body), daemon=True).start()
    return True


# 不具合の報告フォームの連続送信よけ {IP: [送った時刻, ...]}
_reports: dict = {}


def report_allowed(ip: str) -> bool:
    now = time.time()
    lst = [t for t in _reports.get(ip, []) if now - t < 3600]
    if len(lst) >= 5:            # 1時間に5回まで
        _reports[ip] = lst
        return False
    lst.append(now)
    _reports[ip] = lst
    return True
