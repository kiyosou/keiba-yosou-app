"""JRAの出馬表(枠順つき)を、自動で取り込むための部分。

JRAのホームページは、ブラウザ以外からの読み込みを断る(403)。そのため、
  1) Claude が Claudeアプリのブラウザで tools/jra_shutuba.js を動かして、出馬表とオッズを集める
  2) 集めたものを「データ/出走表/出走表_YYYYMMDD_JRA.txt」に保存する
  3) ここ(取り込み画面の「保存したJRAの出馬表を取り込む」)で、そのファイルを上書きで取り込む
という流れにしている。3) は手でボタンを押しても、Claude が押してもよい。
・枠順(馬番)が無いあいだは取り込まない(馬番が無いと、オッズや結果をつなげられないので)。
"""
import os
from pathlib import Path


def data_dir() -> Path:
    """データのフォルダ。環境変数 KEIBA_DATA_DIR があればそれ。
    無ければ keiba-app の2つ上のフォルダの「競馬/データ」(…/python/keiba-app → …/競馬/データ)。"""
    env = os.environ.get("KEIBA_DATA_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent.parent / "競馬" / "データ"


def jra_file(date: str) -> Path:
    return data_dir() / "出走表" / f"出走表_{date.replace('-', '')}_JRA.txt"


def run_jra_entries(job: dict, session, days: list, date: str):
    """取り込みの裏の処理: 保存してあるJRAの出馬表のファイルを読んで、いつもの出走表の取り込み(上書き)。"""
    from import_common import parse_sources
    from routers.import_entries import run_entries
    path = jra_file(date)
    job["day_label"] = f"{date} JRAの出馬表"
    if not path.exists():
        raise RuntimeError(f"{path} がありません。先にJRAの出馬表を集めて保存してください")
    text = path.read_text(encoding="utf-8")
    parsed, errors = parse_sources([(path.name, text)])
    no_num = sum(1 for d in parsed for r in d["races"] for h in r["horses"] if not h.get("umaban"))
    if not parsed or not any(d["races"] for d in parsed):
        raise RuntimeError(f"{path.name} にレースがありません")
    if no_num:
        raise RuntimeError(f"{date} は枠順がまだ出ていません(馬番の無い馬が{no_num}頭)。"
                           "枠順はふつうレース前日の10時すぎ(GIは金曜9時すぎ)に出ます")
    job["errors"] += errors
    job["total_horses"] = sum(len(r["horses"]) for d in parsed for r in d["races"]) + sum(len(d["odds"]) for d in parsed)
    job["total_races"] = sum(len(d["races"]) for d in parsed)
    n_odds = len({(d["venue"], o["race"]) for d in parsed for o in d["odds"]})
    job["groups"].append({"day_label": "JRAの出馬表", "results": [{
        "race_id": None, "label": "取り込んだファイル",
        "status": f"{path.name}: {'・'.join(d['venue'] for d in parsed)} {job['total_races']}レース(オッズあり {n_odds}レース)",
        "horses": []}]})
    run_entries(job, session, parsed, True)


def jra_result_file(date: str) -> Path:
    return data_dir() / "結果つき過去レース" / f"結果_{date.replace('-', '')}_JRA.txt"


def run_jra_results(job: dict, session, days: list, date: str):
    """保存してあるJRAの結果・払戻金のファイル(Claude がJRAのレース結果から作ったもの)を、いつもの結果の取り込みに渡す。"""
    from import_common import parse_sources
    from routers.import_results import run_results
    path = jra_result_file(date)
    job["day_label"] = f"{date} JRAの結果"
    if not path.exists():
        raise RuntimeError(f"{path} がありません。先にJRAの結果を集めて保存してください")
    parsed, errors = parse_sources([(path.name, path.read_text(encoding="utf-8"))])
    use = [d for d in parsed if d["finishes"] or d["payouts"]]
    if not use:
        raise RuntimeError(f"{path.name} に結果がありません")
    job["errors"] += errors
    job["total_horses"] = sum(len(d["finishes"]) for d in use)
    job["total_races"] = len({(d["venue"], f["race"]) for d in use for f in d["finishes"]})
    run_results(job, session, use)


def run_jra_day(job: dict, session, days: list, date: str):
    """過去の開催をまとめて入れるとき: 保存した出走表を取り込んでから、同じ日の結果を取り込む。"""
    run_jra_entries(job, session, days, date)
    session.commit()
    job["done_horses"] = job["done_races"] = 0
    run_jra_results(job, session, days, date)


def merge_by_day(texts: list[str]) -> str:
    """いくつかの月ごとのファイル(出走表とオッズ、結果と払戻 など)を、1日・1競馬場ごとに1つにまとめる。"""
    from import_common import split_days
    order, groups = [], {}
    for text in texts:
        for chunk in split_days(text):
            lines = chunk.splitlines()
            d = next((l.strip() for l in lines if l.strip().startswith("D|")), None)
            if not d:
                continue
            if d not in groups:
                groups[d] = [d]
                order.append(d)
            groups[d] += [l for l in lines if l.strip() and not l.startswith("#") and not l.strip().startswith("D|")]
    return "\n\n".join("\n".join(groups[d]) for d in order) + "\n"


def run_jra_month(job: dict, session, days: list, ym: str, paths: dict):
    """過去の開催を1か月まとめて入れる: 月ごとの出走表+オッズを取り込んでから、結果+払戻を取り込む。"""
    from import_common import parse_sources
    from routers.import_entries import run_entries
    from routers.import_results import run_results
    read = lambda k: paths[k].read_text(encoding="utf-8")
    job["day_label"] = f"{ym[:4]}年{int(ym[4:])}月(JRAの過去のレース結果)"
    parsed, errors = parse_sources([(f"出走表_{ym}", merge_by_day([read("出走表"), read("オッズ")]))])
    if not parsed:
        raise RuntimeError(f"出走表_{ym}.txt にレースがありません")
    job["errors"] += errors
    job["total_horses"] = sum(len(r["horses"]) for d in parsed for r in d["races"]) + sum(len(d["odds"]) for d in parsed)
    job["total_races"] = sum(len(d["races"]) for d in parsed)
    run_entries(job, session, parsed, True)
    session.commit()
    if job.get("cancel"):
        return
    parsed, errors = parse_sources([(f"結果_{ym}", merge_by_day([read("結果"), read("払戻")]))])
    use = [d for d in parsed if d["finishes"] or d["payouts"]]
    job["errors"] += errors
    job["done_horses"] = job["done_races"] = 0
    job["total_horses"] = sum(len(d["finishes"]) for d in use)
    run_results(job, session, use)
