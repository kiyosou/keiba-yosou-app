"""AIの予想(レーティングの順位)を、その時点のまま残しておくための関数。

・結果を取り込んだあとに、まだ記録の無いレースの順位を、その時点の設定で計算して保存する。
・あとからルールの点数や学習を変えても、記録した順位は変わらない。
  → 結果一覧の「AI(予想を固定)」の回収率は、記録した順位と、今の買い方(単勝○位・馬連○位―○位)で計算する。
・記録が無いレース(この機能を入れる前のレース)は、「AI(今の設定)」のほうだけで数える。
"""
import json
from datetime import datetime

from sqlmodel import select

from models import Race
from rating_models import AiSnapshot


def load_snapshots(session, race_ids=None) -> dict:
    """{race_id: [{"rank", "umaban", "name", "total"}, ...]}"""
    q = select(AiSnapshot)
    if race_ids is not None:
        if not race_ids:
            return {}
        q = q.where(AiSnapshot.race_id.in_(list(race_ids)))
    return {s.race_id: json.loads(s.ranking_json or "[]") for s in session.exec(q).all()}


def make_snapshots(session, race_ids: list[int]) -> int:
    """まだ記録の無いレースの順位を、今の設定で計算して保存する。保存した数を返す。"""
    from routers.rating import (ensure_settings, load_standard_table, load_verdicts, rate_race,
                                unrated_race_ids, RaceData)
    have = set(load_snapshots(session, race_ids))
    skip = unrated_race_ids(session)
    targets = [rid for rid in dict.fromkeys(race_ids) if rid not in have and rid not in skip]
    if not targets:
        return 0
    races = session.exec(select(Race).where(Race.id.in_(targets))).all()
    s = ensure_settings(session)
    table = load_standard_table(session)
    verdicts = load_verdicts(session)
    data = RaceData(session, races)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    saved = 0
    for race in races:
        rated = rate_race(session, race, s, table, verdicts, data=data)
        if not rated:
            continue
        ranking = [{"rank": i + 1, "umaban": r["horse"].umaban, "name": r["horse"].name, "total": r["total"]}
                   for i, r in enumerate(rated)]
        session.add(AiSnapshot(race_id=race.id, created_at=now, ranking_json=json.dumps(ranking, ensure_ascii=False)))
        saved += 1
    session.commit()
    return saved
