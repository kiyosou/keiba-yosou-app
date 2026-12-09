"""「日にち・場を選択」の画面(月ごとに、日付の行に競馬場のボタンを並べる)に使うデータを作る。"""
from datetime import date as _date

WEEK = "月火水木金土日"


def picker_months(pairs) -> list[dict]:
    """(日付, 競馬場) の組から、月ごと・日付ごとの一覧を作る(古い月→新しい月、月の中は日付順)。"""
    by_day: dict[str, set] = {}
    for d, v in pairs:
        if d and v:
            by_day.setdefault(d, set()).add(v)
    months: dict[str, list] = {}
    for d in sorted(by_day):
        try:
            y, m, dd = (int(x) for x in d.split("-"))
            label = f"{m}/{dd}({WEEK[_date(y, m, dd).weekday()]})"
        except ValueError:
            label = d
        months.setdefault(d[:7], []).append({"date": d, "label": label, "venues": sorted(by_day[d])})
    return [{"key": k, "label": f"{k[:4]}年{int(k[5:7])}月", "days": v} for k, v in sorted(months.items())]


def day_label(d: str) -> str:
    try:
        y, m, dd = (int(x) for x in d.split("-"))
        return f"{m}/{dd}({WEEK[_date(y, m, dd).weekday()]})"
    except (ValueError, AttributeError):
        return d or ""
