// JRAの出馬表(枠順つき)とオッズを集めて、出走表のファイルの形にする。
// 使い方: Claudeアプリのブラウザで https://www.jra.go.jp/JRADB/accessD.html を開き、
//         この中身の最後の行の DATE を取り込みたい日(YYYY-MM-DD)にして実行する。
// 結果: 'B64START' + gzip+base64 した出走表のテキスト + 'B64END'(Claude がファイルにして「データ/出走表」に保存する)
// JRAに負担をかけないよう、1回ごとに0.8秒待つ。
(async (DATE) => {
  const VEN = {'01':'札幌','02':'函館','03':'福島','04':'新潟','05':'東京','06':'中山','07':'中京','08':'京都','09':'阪神','10':'小倉'};
  const sleep = ms => new Promise(r => { const w = new Worker(URL.createObjectURL(new Blob(['setTimeout(()=>postMessage(1),' + ms + ')']))); w.onmessage = () => { w.terminate(); r(); }; });
  const post = async (page, c) => { await sleep(800); const r = await fetch('/JRADB/' + page, {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: 'cname=' + encodeURIComponent(c)}); return new TextDecoder('shift_jis').decode(await r.arrayBuffer()); };
  const names = (h, p) => [...new Set([...h.matchAll(new RegExp(p + '\\w+/\\w+', 'g'))].map(x => x[0]))];
  const T = s => (s || '').trim().replace(/\s+/g, ' ');
  const ymd = DATE.replace(/-/g, '');
  const top = await post('accessD.html', 'pw01dli00/F3');
  const days = names(top, 'pw01drl').filter(c => c.split('/')[0].slice(-8) === ymd);
  const lines = []; let nRaces = 0, noWaku = 0, oddsRaces = 0; const venues = [];
  for (const dc of days) {
    const venue = VEN[dc.slice(9, 11)] || dc.slice(9, 11); venues.push(venue);
    const lst = await post('accessD.html', dc);
    const races = names(lst, 'pw01dde').map(c => [parseInt(c.split('/')[0].slice(-10, -8)), c]).filter(([n, c]) => c.split('/')[0].slice(-8) === ymd).sort((a, b) => a[0] - b[0]);
    lines.push(`# ${DATE} ${venue} 出走表(JRAの出馬表から自動で作成)`, `D|${DATE}|${venue}`, '');
    const oddsLines = [];
    for (const [no, rc] of races) {
      const h = await post('accessD.html', rc); const d = new DOMParser().parseFromString(h, 'text/html');
      const hd = d.querySelector('.race_header'); const q = s => T(hd?.querySelector(s)?.textContent);
      const cat = q('.cell.category'), cls = q('.cell.class');
      // 重賞・リステッドは名前の後ろに付ける(例: 中日新聞杯 GIII / リゲルステークス リステッド)。アプリはこれで格付けの印を出す
      const gimg = hd?.querySelector('.race_name img[src*="grade"]');
      const galt = (gimg?.alt || '').replace(/Ⅲ/g, 'III').replace(/Ⅱ/g, 'II').replace(/Ⅰ/g, 'I').replace(/\s/g, '');
      const name = (q('.race_name') || (cat + cls).replace(/\s/g, '')) + (galt ? ' ' + galt : '');
      const dist = (q('.race_title').match(/コース：([\d,]+)/) || [])[1]?.replace(/,/g, '') || '';
      const detail = q('.detail'); const surf = /ダート/.test(detail.split('→')[0]) ? 'ダート' : '芝';
      const io = /外/.test(detail) ? '外' : (/内/.test(detail) ? '内' : '');
      const tm = (q('.cell.time').match(/(\d{1,2})時(\d{2})分/) || []);          // 発走時刻(例: 9時50分 → 09:50)
      const postTime = tm[1] ? `${tm[1].padStart(2, '0')}:${tm[2]}` : '';   // 通信用の post() と名前がぶつからないように
      lines.push(`R|${no}|${name}|${T(cat + ' ' + cls)}|${surf}|${dist}||${io}|${postTime}`); nRaces++;
      const rows = [];
      for (const tr of d.querySelectorAll('table tbody tr')) {
        const horse = tr.querySelector('td.horse'); if (!horse) continue;
        const waku = (tr.querySelector('td.waku img')?.alt || T(tr.querySelector('td.waku')?.textContent)).match(/\d+/)?.[0] || '';
        const num = T(tr.querySelector('td.num')?.textContent).replace(/\D/g, '');
        const nm = T(horse.querySelector('.name')?.textContent);
        if (!nm) continue;   // 表の飾りの行(馬名が無い)は飛ばす
        const div = T(horse.querySelector('.division')?.textContent).replace(/[()（）]/g, '');
        const jt = tr.querySelector('td.jockey');
        const age = T(jt?.querySelector('.age')?.textContent).split('/')[0];
        const wt = T(jt?.querySelector('.weight')?.textContent).replace(/[^\d.]/g, '');
        const jk = T(jt?.querySelector('.jockey')?.textContent).replace(/\s/g, '');
        rows.push([parseInt(num || '99'), `H|${waku}|${num}|${nm}|${age}|${wt}|${jk}|${div}`, !num]);
      }
      // 馬番が無い馬: レース全体に馬番が無ければ枠順の発表前。ほかの馬にあれば出走取消なので外す
      const anyNum = rows.some(r => !r[2]);
      if (anyNum) { for (let i = rows.length - 1; i >= 0; i--) if (rows[i][2]) rows.splice(i, 1); }
      else noWaku += rows.length;
      rows.sort((a, b) => a[0] - b[0]).forEach(r => lines.push(r[1])); lines.push('');
      const oc = names(h, 'pw151ou')[0];
      if (oc) {
        const o = new DOMParser().parseFromString(await post('accessO.html', oc), 'text/html'); const od = [];
        for (const tr of o.querySelectorAll('table tbody tr')) { const n = T(tr.querySelector('td.num')?.textContent).replace(/\D/g, ''); const t = T(tr.querySelector('td.odds_tan')?.textContent); if (n && /^\d+(\.\d+)?$/.test(t)) od.push([n, parseFloat(t)]); }
        if (od.length) { oddsRaces++; od.forEach(([n, t]) => oddsLines.push(`O|${no}|${n}|${t}|${1 + od.filter(x => x[1] < t).length}||`)); }
      }
    }
    if (oddsLines.length) lines.push('# オッズ(取り込んだ時点)', ...oddsLines, '');
  }
  const txt = lines.join('\n') + '\n';
  const buf = await new Response(new Blob([txt]).stream().pipeThrough(new CompressionStream('gzip'))).arrayBuffer();
  let b = ''; const u = new Uint8Array(buf); for (let i = 0; i < u.length; i++) b += String.fromCharCode(u[i]);
  return {venues, races: nRaces, no_waku_horses: noWaku, odds_races: oddsRaces, data: 'B64START' + btoa(b) + 'B64END'};
})('DATE')
