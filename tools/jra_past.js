// JRAの「過去のレース結果」から、過去の開催を日ごとにまとめて取り込む。
// 使い方: Claudeアプリのブラウザで https://www.jra.go.jp/JRADB/accessS.html を開き、
//         最後の行の FROM / TO(YYYY-MM-DD)を入れて実行する。
// 1か月分ずつ、今年の分と同じ4つ(出走表 / 結果 / 払戻 / オッズ)の中身を作って、ブラウザのダウンロードとして
// 「JRA過去_YYYYMM.txt」を1つ保存する(保存の確認は1か月に1回)。
// 取り込みはアプリの取り込み画面のタブで tools/jra_inbox.js を動かしておく(アプリが「データ」フォルダの
// 出走表_YYYYMM.txt・結果_YYYYMM.txt・払戻_YYYYMM.txt・オッズ_YYYYMM.txt にして、順に取り込む)。
// 進み具合は window.__past で見られる。window.__past.stop = true で、今の日が終わったら止まる。
// JRAに負担をかけないよう、1回ごとに0.8秒待つ。
(async (FROM, TO) => {
  const S = window.__past = {from: FROM, to: TO, days: [], done: [], failed: [], log: [], state: 'running', stop: false, current: ''};
  const log = m => { S.log.push(new Date().toLocaleTimeString('ja-JP') + ' ' + m); if (S.log.length > 300) S.log.shift(); };
  const VEN = {'01':'札幌','02':'函館','03':'福島','04':'新潟','05':'東京','06':'中山','07':'中京','08':'京都','09':'阪神','10':'小倉'};
  const sleep = ms => new Promise(r => { const w = new Worker(URL.createObjectURL(new Blob(['setTimeout(()=>postMessage(1),' + ms + ')']))); w.onmessage = () => { w.terminate(); r(); }; });
  const get = async (page, c) => {
    for (let i = 0; ; i++) {
      await sleep(800);
      try {
        const r = await fetch('/JRADB/' + page, {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: 'cname=' + encodeURIComponent(c)});
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return new TextDecoder('shift_jis').decode(await r.arrayBuffer());
      } catch (e) { if (i >= 3) throw e; await sleep(5000 * (i + 1)); }
    }
  };
  const names = (h, p) => [...new Set([...h.matchAll(new RegExp(p + '\\w+/\\w+', 'g'))].map(x => x[0]))];
  const T = s => (s || '').trim().replace(/\s+/g, ' ');
  const dateOf = c => c.split('/')[0].slice(-8);
  const iso = ymd => `${ymd.slice(0, 4)}-${ymd.slice(4, 6)}-${ymd.slice(6, 8)}`;

  // 月ごとの一覧の合言葉(objParam)は「過去のレース結果」の画面に書いてある
  const sel = await get('accessS.html', 'pw01skl00999999/B3');
  const objParam = {}; for (const m of sel.matchAll(/objParam\["(\d{4})"\]="(\w{2})"/g)) objParam[m[1]] = m[2];
  const from = FROM.replace(/-/g, ''), to = TO.replace(/-/g, '');
  const dayCodes = {};
  for (let y = +from.slice(0, 4), mo = +from.slice(4, 6); y * 100 + mo <= +to.slice(0, 6); mo === 12 ? (y++, mo = 1) : mo++) {
    const key = String(y).slice(2) + String(mo).padStart(2, '0'); const ck = objParam[key];
    if (!ck) { log(`${y}/${mo}: 月の一覧が見つからない`); continue; }
    const page = await get('accessS.html', `pw01skl10${y}${String(mo).padStart(2, '0')}/${ck}`);
    for (const c of names(page, 'pw01srl')) { const d = dateOf(c); if (d >= from && d <= to) (dayCodes[d] = dayCodes[d] || []).push(c); }
  }
  S.days = Object.keys(dayCodes).sort().map(iso);
  log(`開催日 ${S.days.length}日`);

  // 1日分を集めて、出走表と結果のファイルの中身を作る
  // 1日分を集めて、4つのファイルの中身(その日の分)を作る
  async function collect(ymd) {
    const DATE = iso(ymd); const out = {出走表: [], 結果: [], 払戻: [], オッズ: []}; let nRaces = 0;
    for (const dc of dayCodes[ymd]) {
      const venue = VEN[dc.slice(9, 11)] || dc.slice(9, 11);
      const lst = await get('accessS.html', dc);
      const races = names(lst, 'pw01sde').filter(c => dateOf(c) === ymd).map(c => [parseInt(c.split('/')[0].slice(-10, -8)), c]).sort((a, b) => a[0] - b[0]);
      const E = [`# ${DATE} ${venue} 出走表(JRAの過去のレース結果から作成)`, `D|${DATE}|${venue}`, ''];
      const R = [`# ${DATE} ${venue} レース結果(JRAの過去のレース結果から作成)`, `D|${DATE}|${venue}`];
      const W = [`# ${DATE} ${venue} 払戻金(JRAの過去のレース結果から作成)`, `D|${DATE}|${venue}`];
      const O = [`# ${DATE} ${venue} オッズ・人気・馬体重 (確定オッズ)`, `D|${DATE}|${venue}`];
      for (const [no, rc] of races) {
        try {
          const h = await get('accessS.html', rc); const d = new DOMParser().parseFromString(h, 'text/html');
          const hd = d.querySelector('.race_header'); const q = s => T(hd?.querySelector(s)?.textContent);
          const cat = q('.cell.category'), cls = q('.cell.class');
          const gimg = hd?.querySelector('.race_name img[src*="grade"]');
          const galt = (gimg?.alt || '').replace(/Ⅲ/g, 'III').replace(/Ⅱ/g, 'II').replace(/Ⅰ/g, 'I').replace(/\s/g, '');
          const name = (q('.race_name') || (cat + cls).replace(/\s/g, '')) + (galt ? ' ' + galt : '');
          const dist = (q('.race_title').match(/コース：([\d,]+)/) || [])[1]?.replace(/,/g, '') || '';
          const detail = q('.detail'); const surf = /ダート/.test(detail.split('→')[0]) ? 'ダート' : '芝';
          const io = /外/.test(detail) ? '外' : (/内/.test(detail) ? '内' : '');
          const baba = T(hd?.querySelector('.cell.baba li:not(.weather) .txt')?.textContent);
          const tm = (q('.cell.time').match(/(\d{1,2})時(\d{2})分/) || []);
          const postTime = tm[1] ? `${tm[1].padStart(2, '0')}:${tm[2]}` : '';
          const H = [], F = [], info = {};
          for (const tr of d.querySelectorAll('table tbody tr')) {
            const horse = tr.querySelector('td.horse'); if (!horse) continue;
            const g = c => T(tr.querySelector('td.' + c)?.textContent);
            const num = g('num').replace(/\D/g, ''); const nm = T(horse.textContent); const place = g('place');
            if (!num || !nm || /取消|除外/.test(place)) continue;     // 走っていない馬は入れない
            const waku = (tr.querySelector('td.waku img')?.alt || g('waku')).match(/\d+/)?.[0] || '';
            H.push([+num, `H|${waku}|${num}|${nm}|${g('age')}|${g('weight').replace(/[^\d.]/g, '')}|${g('jockey').replace(/\s/g, '')}|`]);
            const hw = g('h_weight').match(/(\d+)\(([-+]?\d+|前計不)\)/);
            const bw = hw ? hw[1] : '', diff = hw && /\d/.test(hw[2]) ? hw[2] : '', pop = g('pop').replace(/\D/g, '');
            info[num] = {bw, diff, pop};
            F.push(`F|${no}|${num}|${place}|${g('time')}|${g('corner').replace(/\s+/g, '-')}|${g('f_time')}|${pop}|${bw}|${diff}|${g('margin')}`);
          }
          if (!H.length) { log(`${DATE} ${venue}${no}R: 出走馬が読めない`); continue; }
          E.push(`R|${no}|${name}|${T(cat + ' ' + cls)}|${surf}|${dist}|${baba}|${io}|${postTime}`, ...H.sort((a, b) => a[0] - b[0]).map(x => x[1]), '');
          R.push(...F);
          for (const li of d.querySelectorAll('.refund_area li')) {
            const kind = T(li.querySelector('dt')?.textContent); if (!kind) continue;
            for (const line of li.querySelectorAll('div.line')) {
              const combo = T(line.querySelector('.num')?.textContent).replace(/\s/g, '');
              const yen = T(line.querySelector('.yen')?.textContent).replace(/[^\d]/g, '');
              const pop = T(line.querySelector('.pop')?.textContent).replace(/[^\d]/g, '');
              if (combo && yen) W.push(`W|${no}|${kind}|${combo}|${yen}|${pop}`);
            }
          }
          nRaces++;
          const oc = names(h, 'pw151ou')[0];
          if (oc) {
            const o = new DOMParser().parseFromString(await get('accessO.html', oc), 'text/html'); const od = [];
            for (const tr of o.querySelectorAll('table tbody tr')) { const n = T(tr.querySelector('td.num')?.textContent).replace(/\D/g, ''); const t = T(tr.querySelector('td.odds_tan')?.textContent); if (n && /^\d+(\.\d+)?$/.test(t)) od.push([n, parseFloat(t)]); }
            od.forEach(([n, t]) => { const x = info[n] || {}; O.push(`O|${no}|${n}|${t}|${x.pop || (1 + od.filter(y => y[1] < t).length)}|${x.bw || ''}|${x.diff || ''}`); });
          }
        } catch (e) { log(`${DATE} ${venue}${no}R: ${e}`); }
      }
      out.出走表.push(...E, ''); out.結果.push(...R, ''); out.払戻.push(...W, ''); out.オッズ.push(...O, '');
    }
    return {DATE, out, nRaces};
  }

  const save = (name, text) => {
    const el = document.createElement('a'); el.href = URL.createObjectURL(new Blob([text], {type: 'text/plain'}));
    el.download = name; document.body.appendChild(el); el.click(); el.remove();
    setTimeout(() => URL.revokeObjectURL(el.href), 60000);
  };
  let month = null, acc = null, accDays = 0;
  const flush = () => {
    if (!month || !accDays) return;
    const text = ['出走表', '結果', '払戻', 'オッズ'].map(k => `##FILE ${k}\n` + acc[k].join('\n')).join('\n') + '\n';
    save(`JRA過去_${month}.txt`, text); S.saved = (S.saved || []).concat(month);
    log(`${month}: ${accDays}日分を保存した`);
  };
  for (const DATE of S.days) {
    if (S.stop) break;
    const ym = DATE.slice(0, 7).replace('-', '');
    if (ym !== month) { flush(); month = ym; acc = {出走表: [], 結果: [], 払戻: [], オッズ: []}; accDays = 0; }
    S.current = DATE + ' を集めています';
    try {
      const day = await collect(DATE.replace(/-/g, ''));
      if (!day.nRaces) { S.failed.push(DATE); log(`${DATE}: レースが読めない`); continue; }
      for (const k in acc) acc[k].push(...day.out[k]);
      accDays++; S.done.push(DATE);
    } catch (e) { S.failed.push(DATE); log(`${DATE}: 集められない ${e}`); }
  }
  if (!S.stop) flush();
  S.state = S.stop ? 'stopped' : 'finished'; S.current = '';
  log(`終わり: 集めた ${S.done.length}日 / 失敗 ${S.failed.length}日`);
})('FROM', 'TO')
