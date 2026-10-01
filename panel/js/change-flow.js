/* 變更流向（以 PR 為主體的漏網清單）：A 合進 main 沒進 develop、B 進了 release tag 沒到 test／stg／prod、
 * C 只合了 develop 忘了 main，加上 main → develop 的停留時間。判定在 progress_flow.py。
 *
 * 資料是 GET /api/tasks/progress 的 `flow`（js/progress.js 載入，這裡只讀 TaskProgress.data()）。
 * **不發任何請求、沒有任何按鈕**（「開同步 PR」是第 2 步，另外核可）。外部文字一律 esc()；連結只放行 github.com。
 */
(function(){
  'use strict';
  const esc = window.PanelEscape.esc;
  const safeUrl = u => /^https:\/\/github\.com\//.test(String(u || '')) ? String(u) : '';
  const BADGE = {done: '✅', pending: '⏳', unknown: '❔'};
  const STATE_TEXT = {done: '已含', pending: '不含', unknown: '判定不出'};
  const PR_STATE = {open: '開著', closed: '關了', merged: '已合併'};
  const ENVS = ['test', 'stg', 'prod'];
  const TABLE_NAME = {A: 'A 沒進 develop', B: 'B 沒到環境', C: 'C 忘了 main', '': '—'};

  const CSS = `
  .cf-h{font-size:13px;margin:12px 0 4px;font-weight:700}
  .cf-h .trk-meta{font-weight:400}
  .cf-over{color:var(--bad);font-weight:700}
  .cf-group{margin:4px 0}
  .cf-group>summary{cursor:pointer;font-size:12px;padding:3px 0}
  .cf-title{display:block;max-width:22em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text)}`;

  function injectStyle(){
    if (document.getElementById('change-flow-style')) return;
    const s = document.createElement('style');
    s.id = 'change-flow-style'; s.textContent = CSS;
    document.head.appendChild(s);
  }

  const flow = () => (window.TaskProgress && TaskProgress.data() || {}).flow || null;

  function badge(st){
    st = st || {};
    const state = BADGE[st.state] ? st.state : 'unknown';
    const tip = STATE_TEXT[state] + (st.detail ? '：' + st.detail : '') + (st.reason ? '（' + st.reason + '）' : '');
    return '<span class="tp-badge ' + state + '" data-cf-state="' + state + '" title="' + esc(tip) + '">' + BADGE[state] + '</span>';
  }

  function prCell(r){
    const u = safeUrl(r.url), label = '#' + esc(r.number);
    return (u ? '<a href="' + esc(u) + '" target="_blank" rel="noopener noreferrer" data-external>' + label + '</a>' : label)
      + '<span class="cf-title" title="' + esc(r.title) + '">' + esc(r.title) + '</span>';
  }

  /* 秒數 → 「3 天 4 小時」；over 由伺服器判（只在一定為真時為 true） */
  function dur(s){
    s = Math.max(0, Number(s) || 0);
    const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    return d ? d + ' 天 ' + h + ' 小時' : h ? h + ' 小時 ' + m + ' 分' : m + ' 分';
  }

  function lagCell(lag, prefix){
    if (!lag) return '<span class="trk-meta">判定不出</span>';
    const text = (prefix || '') + dur(lag.lag_s);
    return lag.over ? '<span class="cf-over" data-cf-over title="超過門檻">⚠️ ' + esc(text) + '</span>' : esc(text);
  }

  const table = (heads, rows) => '<div class="tp-scroll"><table class="tp-table"><thead><tr>'
    + heads.map(h => '<th>' + h + '</th>').join('') + '</tr></thead><tbody>' + rows.join('') + '</tbody></table></div>';

  function section(id, title, note, rows, empty, heads){
    return '<h4 class="cf-h" data-cf-section="' + id + '">' + title + ' <span class="trk-meta">（' + rows.length + '）' + note + '</span></h4>'
      + (rows.length ? table(heads, rows) : '<div class="trk-empty">' + empty + '</div>');
  }

  function tableA(f){
    /* mentioned_by：標題提到這支的 develop PR——只是線索（不改 ❔），讓人知道去哪裡核對 */
    const hint = r => (r.mentioned_by || []).length ? '<span class="trk-meta" data-cf-hint title="標題提到這支的已合併 develop PR；只是線索，內容沒驗">線索：'
      + r.mentioned_by.map(n => '#' + esc(n)).join('、') + '</span>' : '';
    const rows = (f.A || []).map(r => '<tr data-cf-pr="' + esc(r.number) + '"><td>' + prCell(r) + '</td><td>' + esc(r.merged_at) + '</td>'
      + '<td>' + lagCell(r.lag) + '</td><td class="tp-stage">' + badge(r.develop) + hint(r) + '</td></tr>');
    return section('A', 'A　合進 main、develop 不含', '', rows, '沒有：範圍內合進 main 的 PR 都已在 develop（或被排除，見下方）。',
      ['PR', 'main 合併', '已經過', 'develop']);
  }

  function arrivalText(a){
    if (!a) return '';
    if (a.kind === 'pr_merged') return esc(a.at) + '（由 #' + esc(a.by) + ' 合進 develop）';
    if (a.kind === 'commit_time') return '<span title="本機 merge 後直接推：這是 commit 時間，實際推上去可能更晚">≥ ' + esc(a.at) + '（commit 時間）</span>';
    return 'main 合併前 develop 已有';
  }

  function tableSlow(f){
    const rows = (f.slow || []).map(r => '<tr data-cf-pr="' + esc(r.number) + '"><td>' + prCell(r) + '</td><td>' + esc(r.merged_at) + '</td>'
      + '<td>' + arrivalText(r.arrival) + '</td><td>' + lagCell(r.lag, r.lag && r.lag.kind === 'commit_time' ? '≥ ' : '') + '</td></tr>');
    return section('slow', '已進 develop，但停留超過門檻', '', rows, '沒有超過門檻的。', ['PR', 'main 合併', '進 develop', '停留']);
  }

  /* B 依 release tag 分組：同一個 tag 的 PR 各環境狀態多半一樣，一組一個摺疊 */
  function tableB(f){
    const groups = {};
    (f.B || []).forEach(r => { (groups[r.release] = groups[r.release] || []).push(r); });
    const tags = Object.keys(groups).sort((a, b) => vkey(b) - vkey(a));
    const body = tags.map(tag => {
      const rows = groups[tag];
      const sum = ENVS.map(e => e + ' ' + rows.filter(r => ((r.envs || {})[e] || {}).state === 'done').length + '/' + rows.length).join('・');
      return '<details class="cf-group" data-cf-tag="' + esc(tag) + '"><summary>' + esc(tag) + ' <span class="trk-meta">' + rows.length + ' 支；' + esc(sum) + '</span></summary>'
        + table(['PR'].concat(ENVS), rows.map(r => '<tr data-cf-pr="' + esc(r.number) + '"><td>' + prCell(r) + '</td>'
          + ENVS.map(e => '<td class="tp-stage" data-cf-env="' + e + '">' + badge((r.envs || {})[e]) + '</td>').join('') + '</tr>')) + '</details>';
    }).join('');
    return '<h4 class="cf-h" data-cf-section="B">B　已進 release tag、test／stg／prod 任一不含 <span class="trk-meta">（' + (f.B || []).length + '）</span></h4>'
      + (tags.length ? body : '<div class="trk-empty">沒有：進了 release tag 的都已在三個環境。</div>');
  }

  function vkey(tag){
    const m = /^v(\d+)\.(\d+)\.(\d+)/.exec(String(tag || ''));
    return m ? (+m[1]) * 1e8 + (+m[2]) * 1e4 + (+m[3]) : 0;
  }

  function tableC(f){
    const rows = (f.C || []).map(r => '<tr data-cf-pr="' + esc(r.number) + '"><td>' + prCell(r) + '</td><td>' + esc(PR_STATE[r.state] || r.state)
      + '</td><td class="trk-meta">' + esc(r.head) + '</td><td class="tp-stage">' + badge(r.develop) + '</td><td class="tp-stage">' + badge(r.main) + '</td></tr>');
    return section('C', 'C　base main 沒合併、develop 已含、main 不含', '「只合了 develop 忘了 main」', rows,
      '沒有。', ['PR', '狀態', 'head', 'develop', 'main']);
  }

  function folded(id, title, rows, heads){
    if (!rows.length) return '';
    return '<details class="cf-group" data-cf-section="' + id + '"><summary>' + title + ' <span class="trk-meta">（' + rows.length + '）</span></summary>'
      + table(heads, rows) + '</details>';
  }

  function others(f){
    const unk = (f.unknown || []).map(r => '<tr data-cf-pr="' + esc(r.number) + '"><td>' + prCell(r) + '</td><td>' + esc(TABLE_NAME[r.table] || r.table)
      + '</td><td>' + esc(r.reason) + '</td></tr>');
    const exc = (f.excluded || []).map(r => '<tr data-cf-pr="' + esc(r.number) + '"><td>' + prCell(r) + '</td><td>' + esc(TABLE_NAME[r.table] || r.table)
      + '</td><td>' + esc(r.rule_text) + '</td></tr>');
    return folded('unknown', '判定不出（不列進上面三張表）', unk, ['PR', '表', '原因'])
      + folded('excluded', '已排除（規則在 progress_flow.EXCLUSIONS）', exc, ['PR', '表', '規則']);
  }

  function envLine(d){
    const e = d.env || {}, envs = e.envs || {};
    const one = n => { const v = envs[n] || {}; return v.version ? n + ' 跑 <b>' + esc(v.version) + '</b>' : '<span class="bad">' + n + ' 讀不到：' + esc(v.error || '?') + '</span>'; };
    return one('test') + '・' + one('stg') + '・' + (e.prod_version ? 'prod 跑 <b>' + esc(e.prod_version) + '</b>' : '<span class="bad">prod 讀不到</span>');
  }

  function panelHtml(){
    injectStyle();
    const d = window.TaskProgress && TaskProgress.data();
    if (!d) return '<div class="trk-empty">載入中…</div>';
    if (!d.enabled) return '<div class="trk-empty">任務追蹤關閉時不算變更流向（零對外呼叫）。</div>';
    const f = d.flow;
    if (!f) return '<div class="trk-empty">還沒有資料（第一輪跑完才有）。</div>';
    const c = f.counts || {};
    const src = (d.sources || {}).flow || {};
    return '<p class="tp-env">最近 <b>' + esc(f.days) + '</b> 天合併的 PR（' + esc(c.merged) + ' 支）＋最近 ' + esc(f.days) + ' 天有更新、base main 沒合併的（' + esc(c.unmerged_main)
      + ' 支）・停留門檻 <b>' + esc(f.lag_hours) + '</b> 小時・算於 ' + esc(f.at || '?') + (src.s != null ? '（' + esc(src.s) + ' 秒）' : '') + '<br>' + envLine(d) + '</p>'
      + (src.error ? '<p class="trk-note bad">變更流向這一輪出錯：' + esc(src.error) + '</p>' : '')
      + '<p class="trk-meta">❔＝判定不出（合併模擬衝突、mirror 缺 commit、環境版本讀不到），滑過看原因；不是「不含」。</p>'
      + tableA(f) + tableSlow(f) + tableC(f) + tableB(f) + others(f);
  }

  function count(){ const f = flow(); return f ? (f.A || []).length + (f.C || []).length : 0; }

  window.ChangeFlow = {panelHtml, count};
})();
