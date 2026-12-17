// ダウンロードのフォルダに来た過去の開催(tools/jra_past.js が保存した JRA過去_YYYYMM.txt)を、古い月から1か月ずつ取り込み続ける。
// 使い方: アプリの取り込み画面(http://127.0.0.1:8000/day-import)のタブで実行する。
// 進み具合は window.__inbox で見られる。window.__inbox.stop = true で止まる。
// 新しいファイルが来なくなって IDLE_MIN 分たったら自動で止まる(1か月分を集めるのに20〜30分かかる)。
(async (IDLE_MIN) => {
  const S = window.__inbox = {done: [], failed: [], log: [], state: 'running', stop: false, current: ''};
  const log = m => { S.log.push(new Date().toLocaleTimeString('ja-JP') + ' ' + m); if (S.log.length > 300) S.log.shift(); };
  const sleep = ms => new Promise(r => { const w = new Worker(URL.createObjectURL(new Blob(['setTimeout(()=>postMessage(1),' + ms + ')']))); w.onmessage = () => { w.terminate(); r(); }; });
  let idleSince = Date.now();
  while (!S.stop) {
    let j;
    try { j = await (await fetch('/day-import/jra-inbox', {method: 'POST'})).json(); }
    catch (e) { log('アプリにつながらない ' + e); await sleep(15000); continue; }
    if (j.error) log(j.error);
    if (!j.job_id) {
      S.current = j.busy ? 'ほかの取り込みが動いているので待っています' : '次のファイルを待っています';
      if (!j.busy && Date.now() - idleSince > IDLE_MIN * 60000) break;
      await sleep(10000); continue;
    }
    idleSince = Date.now(); S.current = j.month + ' を取り込んでいます(待ち ' + j.waiting + 'か月)';
    for (;;) {
      await sleep(4000);
      let st; try { st = await (await fetch('/day-import/jra-job/' + j.job_id)).json(); } catch (e) { continue; }
      if (st.state === 'running') continue;
      if (st.state === 'done') { S.done.push(j.month); log(`${j.month}: 完了 ${st.races}R${st.errors.length ? ' 注意: ' + st.errors.join(' / ') : ''}`); }
      else { S.failed.push(j.month); log(`${j.month}: 失敗 ${st.message}`); }
      break;
    }
    idleSince = Date.now();
  }
  S.state = S.stop ? 'stopped' : 'idle-finished'; S.current = '';
  log(`終わり: 完了 ${S.done.length}日 / 失敗 ${S.failed.length}日`);
})(60)
