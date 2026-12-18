import io
import re
import threading
import unicodedata
from fastapi import APIRouter, Request, Form, UploadFile, File
from fastapi.responses import RedirectResponse
from openpyxl import load_workbook

from sqlmodel import Session, select
from database import engine
from models import StandardTime
from analysis_models import StandardTimeExtra
from templates import templates
from parsing import time_str_to_seconds

router = APIRouter()

VENUES = ["札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉"]

# 進捗状況を保存する場所(シンプルにメモリ上で管理)
import_progress = {"total": 0, "done": 0, "finished": False, "imported_count": 0, "error": ""}


def find_header_index(header_row, *candidates):
    wanted = [unicodedata.normalize("NFKC", c).strip() for c in candidates]
    for idx, cell in enumerate(header_row):
        if cell is None:
            continue
        cell_str = unicodedata.normalize("NFKC", str(cell)).strip()
        if cell_str in wanted:
            return idx
    return None


def run_import(venue: str, content: bytes):
    try:
        workbook = load_workbook(io.BytesIO(content), data_only=True)

        total_rows = 0
        valid_sheets = []
        for sheet_name in workbook.sheetnames:
            if sheet_name.startswith("芝") or sheet_name.startswith("ダ"):
                rest = sheet_name[1:]
                if not re.match(r"^(\d+)(外|内)?$", rest):
                    continue
                sheet = workbook[sheet_name]
                valid_sheets.append(sheet_name)
                total_rows += sum(1 for row in sheet.iter_rows(min_row=2, values_only=True) if row and row[0])

        import_progress["total"] = total_rows
        import_progress["done"] = 0
        import_progress["finished"] = False
        import_progress["imported_count"] = 0
        import_progress["error"] = ""
        print(f"[基準タイム取り込み] 開始: 全{total_rows}件")

        new_records = []
        new_extras = []

        with Session(engine) as session:
            # 既存データを先にまとめて削除(1件ずつの確認をなくす)
            existing_all = session.exec(
                select(StandardTime).where(StandardTime.venue == venue)
            ).all()
            for ex in existing_all:
                session.delete(ex)
            existing_extra = session.exec(
                select(StandardTimeExtra).where(StandardTimeExtra.venue == venue)
            ).all()
            for ex in existing_extra:
                session.delete(ex)
            session.commit()
            print(f"[基準タイム取り込み] 既存{len(existing_all)}件を削除しました")

            for sheet_name in valid_sheets:
                sheet = workbook[sheet_name]
                surface = "芝" if sheet_name.startswith("芝") else "ダート"
                rest = sheet_name[1:]
                m = re.match(r"^(\d+)(外|内)?$", rest)
                if not m:
                    continue
                distance = int(m.group(1))
                course_type = m.group(2) or ""

                rows_iter = sheet.iter_rows(min_row=1, values_only=True)
                header_row = next(rows_iter, None)
                if not header_row:
                    continue

                idx_race_count = find_header_index(header_row, "レース数")
                idx_winner_time = find_header_index(header_row, "1着タイム")
                idx_top3_avg = find_header_index(header_row, "1～3着平均", "1〜3着平均", "連対平均")
                idx_all_avg = find_header_index(header_row, "全馬平均")
                idx_rpci = find_header_index(header_row, "RPCI")
                idx_pci3 = find_header_index(header_row, "PCI3")
                idx_ave3f = find_header_index(header_row, "Ave-3F")
                idx_lap_avg = find_header_index(header_row, "ラップタイム平均")

                if None in (idx_race_count, idx_winner_time, idx_pci3):
                    print(f"[基準タイム取り込み] シート'{sheet_name}'で必要な見出しが見つからずスキップしました")
                    continue

                seen = set()        # このシートで読んだ (年齢, クラス)。2回目からは別の表なので読まない
                for row in rows_iter:
                    if not row or not row[0]:
                        continue
                    age, race_class = row[0], row[1]
                    age = unicodedata.normalize("NFKC", str(age)).strip() if age else age
                    race_class = unicodedata.normalize("NFKC", str(race_class)).strip() if race_class else race_class
                    if not age or not race_class or age == "年齢" or (age, race_class) in seen:
                        import_progress["done"] += 1
                        continue
                    seen.add((age, race_class))

                    race_count = row[idx_race_count] or 0
                    winner_time = str(row[idx_winner_time]) if row[idx_winner_time] else ""
                    top3_avg_time = str(row[idx_top3_avg]) if idx_top3_avg is not None and row[idx_top3_avg] else ""
                    all_avg_time = str(row[idx_all_avg]) if idx_all_avg is not None and row[idx_all_avg] else ""
                    rpci = row[idx_rpci] if idx_rpci is not None else 0
                    pci3 = row[idx_pci3] or 0
                    ave_3f = row[idx_ave3f] if idx_ave3f is not None else 0
                    lap_avg = str(row[idx_lap_avg]) if idx_lap_avg is not None and row[idx_lap_avg] else ""

                    new_records.append(StandardTime(
                        venue=venue, surface=surface, distance=distance, course_type=course_type,
                        age=age, race_class=race_class,
                        race_count=int(race_count) if race_count else 0,
                        winner_time=winner_time,
                        winner_time_seconds=time_str_to_seconds(winner_time),
                        top3_avg_time=top3_avg_time,
                        top3_avg_seconds=time_str_to_seconds(top3_avg_time),
                        rpci=float(rpci) if rpci else 0.0,
                        pci3=float(pci3) if pci3 else 0.0,
                        ave_3f=float(ave_3f) if ave_3f else 0.0,
                    ))
                    new_extras.append(StandardTimeExtra(
                        venue=venue, surface=surface, distance=distance, course_type=course_type,
                        age=age, race_class=race_class,
                        all_avg_seconds=time_str_to_seconds(all_avg_time),
                        lap_avg=lap_avg,
                    ))
                    import_progress["done"] += 1
                    if import_progress["done"] % 20 == 0:
                        print(f"[基準タイム取り込み] {import_progress['done']}/{total_rows}件 読み込み済み")

            # 距離が長いほど遅いはず。長い距離のほうが速い・遅すぎる(200mあたり9〜16秒の外)ところは、シート名の間違いかもしれない
            warnings = _order_warnings(new_records)
            import_progress["warnings"] = warnings
            for w in warnings:
                print(f"[基準タイム取り込み] 注意: {w}")

            # ここでまとめて保存する
            print(f"[基準タイム取り込み] {len(new_records)}件をまとめて保存しています...")
            session.bulk_save_objects(new_records)
            session.bulk_save_objects(new_extras)
            session.commit()

        import_progress["imported_count"] = len(new_records)
        import_progress["finished"] = True
        print(f"[基準タイム取り込み] 完了: {len(new_records)}件")
        import app_cache
        app_cache.clear("standard")     # 新しい基準タイムを読み直させる

    except Exception as e:
        import traceback
        traceback.print_exc()
        import_progress["error"] = str(e)
        import_progress["finished"] = True


def _order_warnings(records) -> list[str]:
    """同じ馬場・年齢・クラスで距離の順に並べて、タイムの伸び方が不自然なところを返す。
    (レース数が3未満の条件は、たまたまのことが多いので見ない)"""
    groups = {}
    for r in records:
        if r.winner_time_seconds and r.race_count >= 3:
            groups.setdefault((r.surface, r.course_type, r.age, r.race_class), []).append(r)
    out = []
    for (surface, ctype, age, cls), rows in groups.items():
        rows.sort(key=lambda r: r.distance)
        for a, b in zip(rows, rows[1:]):
            if b.distance == a.distance:
                continue
            per200 = (b.winner_time_seconds - a.winner_time_seconds) / (b.distance - a.distance) * 200
            if not 9 <= per200 <= 16:
                out.append(f"{surface}{a.distance}{ctype}→{surface}{b.distance}{ctype}({age}{cls}): "
                           f"{a.winner_time}→{b.winner_time}。シートの距離が入れ替わっていないか確認してください")
    return out


@router.get("/standard-times/import")
def standard_time_import_page(request: Request):
    return templates.TemplateResponse("standard_time_import.html", {
        "request": request, "venues": VENUES,
    })


@router.post("/standard-times/import")
async def standard_time_import(venue: str = Form(...), file: UploadFile = File(...)):
    content = await file.read()
    import_progress.update({"total": 0, "done": 0, "finished": False, "imported_count": 0, "error": "", "warnings": []})
    thread = threading.Thread(target=run_import, args=(venue, content))
    thread.start()
    return RedirectResponse(url="/standard-times/import/progress", status_code=303)


@router.post("/standard-times/import-saved")
def standard_time_import_saved(venue: str = Form(...)):
    """「データ/基準タイム」に置いてある、その競馬場のExcel(名前が競馬場名で始まるもの)を取り込む。"""
    from jra_fetch import data_dir
    folder = data_dir() / "基準タイム"
    files = sorted(folder.glob(f"{venue}*.xlsx")) if venue in VENUES else []
    if not files:
        return RedirectResponse(url="/standard-times/import?error=" + venue + "のExcelが見つかりません", status_code=303)
    content = files[0].read_bytes()
    import_progress.update({"total": 0, "done": 0, "finished": False, "imported_count": 0, "error": "", "warnings": []})
    threading.Thread(target=run_import, args=(venue, content)).start()
    return RedirectResponse(url="/standard-times/import/progress", status_code=303)


@router.get("/standard-times/import/progress")
def import_progress_page(request: Request):
    return templates.TemplateResponse("standard_time_progress.html", {"request": request})


@router.get("/standard-times/import/status")
def import_status():
    return import_progress


AGE_ORDER = ["2歳", "3歳", "古馬", "全"]
CLASS_ORDER = ["新馬", "未勝利", "500万", "1000万", "1600万", "OPEN", "平均等"]


def sort_key(t):
    age = unicodedata.normalize("NFKC", t.age or "").strip()
    race_class = unicodedata.normalize("NFKC", t.race_class or "").strip()
    age_index = AGE_ORDER.index(age) if age in AGE_ORDER else len(AGE_ORDER)
    class_index = CLASS_ORDER.index(race_class) if race_class in CLASS_ORDER else len(CLASS_ORDER)
    return (t.venue, t.surface, t.distance, t.course_type, age_index, class_index)


@router.get("/standard-times")
def standard_times_list(request: Request, venue: str = "", distance: str = ""):
    with Session(engine) as session:
        times = session.exec(select(StandardTime)).all()

    all_venues = sorted(set(t.venue for t in times))
    all_distances = sorted(set(t.distance for t in times))

    filtered = times
    if venue:
        filtered = [t for t in filtered if t.venue == venue]
    if distance:
        filtered = [t for t in filtered if t.distance == int(distance)]

    times_sorted = sorted(filtered, key=sort_key)

    return templates.TemplateResponse("standard_times.html", {
        "request": request, "times": times_sorted,
        "venues": all_venues, "distances": all_distances,
        "selected_venue": venue, "selected_distance": distance,
    })