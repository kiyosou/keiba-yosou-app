// JRAのレース結果(着順・タイム・通過順・上がり・人気・馬体重)と払戻金を集めて、結果のファイルの形(D/F/W行)にする。
// 使い方: Claudeアプリのブラウザで https://www.jra.go.jp/JRADB/accessS.html を開き、最後の行の DATE を日付(YYYY-MM-DD)にして実行する。
// 結果が出ているレースだけが入る(途中の時間に動かすと、終わったレースの分だけになる)。
// 戻り値: {venues, races, f, w, data: gzip+base64 のテキスト, hashes: 500文字ごとのハッシュ}。1回ごとに0.7秒待つ。
(async (DATE) => {
  const VEN = {'01':'札幌','02':'函館','03':'福島','04':'新潟','05':'東京','06':'中山','07':'中京','08':'京都','09':'阪神','10':'小倉'};
  const sleep = ms => new Promise(r => { const w = new Worker(URL.createObjectURL(new Blob(['setTimeout(()=>postMessage(1),' + ms + ')']))); w.onmessage = () => { w.terminate(); r(); }; });
  const fetchPage = async (c) => { await sleep(700); const r = await fetch('/JRADB/accessS.html', {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: 'cname=' + encodeURIComponent(c)}); return new TextDecoder('shift_jis').decode(await r.arrayBuffer()); };
  const names = (h, p) => [...new Set([...h.matchAll(new RegExp(p + '\\w+/\\w+', 'g'))].map(x => x[0]))];
  const T = s => (s || '').trim().replace(/\s+/g, ' ');
  const ymd = DATE.replace(/-/g, '');
  const top = await fetchPage('pw01sli00/AF');
  const days = names(top, 'pw01srl').filter(c => c.split('/')[0].slice(-8) === ymd);
  const lines = []; let nRaces = 0, nF = 0, nW = 0; const venues = [];
  for (const dc of days) {
    const venue = VEN[dc.slice(9, 11)] || dc.slice(9, 11); venues.push(venue);
    const lst = await fetchPage(dc);
    const races = names(lst, 'pw01sde').filter(c => c.split('/')[0].slice(-8) === ymd).map(c => [parseInt(c.split('/')[0].slice(-10, -8)), c]).sort((a, b) => a[0] - b[0]);
    lines.push(`# ${DATE} ${venue} 結果・払戻金(JRAのレース結果から自動で作成)`, `D|${DATE}|${venue}`, '');
    for (const [no, rc] of races) {
      const d = new DOMParser().parseFromString(await fetchPage(rc), 'text/html'); nRaces++;
      for (const tr of d.querySelectorAll('table tbody tr')) {
        if (!tr.querySelector('td.horse')) continue;
        const g = c => T(tr.querySelector('td.' + c)?.textContent);
        const num = g('num').replace(/\D/g, ''); if (!num) continue;
        const hw = g('h_weight').match(/(\d+)\(([-+]?\d+|前計不)\)/);
        lines.push(`F|${no}|${num}|${g('place')}|${g('time')}|${g('corner').replace(/\s+/g, '-')}|${g('f_time')}|${g('pop').replace(/\D/g, '')}|${hw ? hw[1] : ''}|${hw && /\d/.test(hw[2]) ? hw[2] : ''}`); nF++;
      }
      for (const li of d.querySelectorAll('.refund_area li')) {
        const kind = T(li.querySelector('dt')?.textContent); if (!kind) continue;
        for (const line of li.querySelectorAll('div.line')) {
          const combo = T(line.querySelector('.num')?.textContent).replace(/\s/g, '');
          const yen = T(line.querySelector('.yen')?.textContent).replace(/[^\d]/g, '');
          const pop = T(line.querySelector('.pop')?.textContent).replace(/[^\d]/g, '');
          if (combo && yen) { lines.push(`W|${no}|${kind}|${combo}|${yen}|${pop}`); nW++; }
        }
      }
      lines.push('');
    }
  }
  const txt = lines.join('\n') + '\n';
  const buf = await new Response(new Blob([txt]).stream().pipeThrough(new CompressionStream('gzip'))).arrayBuffer();
  let b = ''; const u = new Uint8Array(buf); for (let i = 0; i < u.length; i++) b += String.fromCharCode(u[i]);
  const data = btoa(b); const hashes = [];
  for (let i = 0; i < data.length; i += 500) { let a = 0; for (const ch of data.slice(i, i + 500)) a = (a * 31 + ch.charCodeAt(0)) >>> 0; hashes.push(a); }
  return {venues, races: nRaces, f: nF, w: nW, data, hashes};
})('DATE')
