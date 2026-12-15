// JRAの単勝オッズだけを集めて、O行(O|レース番号|馬番|単勝|人気||)にする。出走表のファイルのオッズを差し替えるのに使う。
// 使い方: https://www.jra.go.jp/JRADB/accessD.html を開き、最後の行の DATE を日付(YYYY-MM-DD)にして実行する。
// 戻り値: {races, data: gzip+base64(「V|競馬場」の行のあとにその場のO行), hashes}。1回ごとに0.7秒待つ。
(async (DATE) => {
  const VEN = {'01':'札幌','02':'函館','03':'福島','04':'新潟','05':'東京','06':'中山','07':'中京','08':'京都','09':'阪神','10':'小倉'};
  const sleep = ms => new Promise(r => { const w = new Worker(URL.createObjectURL(new Blob(['setTimeout(()=>postMessage(1),' + ms + ')']))); w.onmessage = () => { w.terminate(); r(); }; });
  const fetchPage = async (page, c) => { await sleep(700); const r = await fetch('/JRADB/' + page, {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: 'cname=' + encodeURIComponent(c)}); return new TextDecoder('shift_jis').decode(await r.arrayBuffer()); };
  const names = (h, p) => [...new Set([...h.matchAll(new RegExp(p + '\\w+/\\w+', 'g'))].map(x => x[0]))];
  const T = s => (s || '').trim().replace(/\s+/g, ' ');
  const ymd = DATE.replace(/-/g, '');
  const top = await fetchPage('accessD.html', 'pw01dli00/F3');
  const lines = []; let n = 0;
  for (const dc of names(top, 'pw01drl').filter(c => c.split('/')[0].slice(-8) === ymd)) {
    lines.push('V|' + (VEN[dc.slice(9, 11)] || dc.slice(9, 11)));
    const lst = await fetchPage('accessD.html', dc);
    for (const rc of names(lst, 'pw01dde').filter(c => c.split('/')[0].slice(-8) === ymd)) {
      const no = parseInt(rc.split('/')[0].slice(-10, -8));
      const oc = names(await fetchPage('accessD.html', rc), 'pw151ou')[0]; if (!oc) continue;
      const o = new DOMParser().parseFromString(await fetchPage('accessO.html', oc), 'text/html'); const od = [];
      for (const tr of o.querySelectorAll('table tbody tr')) { const k = T(tr.querySelector('td.num')?.textContent).replace(/\D/g, ''); const t = T(tr.querySelector('td.odds_tan')?.textContent); if (k && /^\d+(\.\d+)?$/.test(t)) od.push([k, parseFloat(t)]); }
      od.forEach(([k, t]) => lines.push(`O|${no}|${k}|${t}|${1 + od.filter(x => x[1] < t).length}||`)); if (od.length) n++;
    }
  }
  const buf = await new Response(new Blob([lines.join('\n')]).stream().pipeThrough(new CompressionStream('gzip'))).arrayBuffer();
  let b = ''; const u = new Uint8Array(buf); for (let i = 0; i < u.length; i++) b += String.fromCharCode(u[i]);
  const data = btoa(b); const hashes = [];
  for (let i = 0; i < data.length; i += 500) { let a = 0; for (const ch of data.slice(i, i + 500)) a = (a * 31 + ch.charCodeAt(0)) >>> 0; hashes.push(a); }
  return {races: n, data, hashes};
})('DATE')
