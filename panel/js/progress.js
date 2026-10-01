/* 任務進度（以 ClickUp 單為中心）：每張單一列，PR 與五個環境階段的小徽章。
 *
 * 資料來自 GET /api/tasks/progress（唯讀）。這支檔案**不發任何 POST**；同一份回應的 `flow` 由 js/change-flow.js 畫，
 * 只提供 HTML 片段給 js/tracking.js 的「任務進度」分頁與貓的詳細資訊用。
 * 外部文字一律 esc()；連結只放行 app.clickup.com 與 github.com（同 tracking.js）。
 */
(function(){
  'use strict';
  const esc = window.PanelEscape.esc;
  const safeUrl = u => /^https:\/\/(app\.clickup\.com|github\.com)\//.test(String(u || '')) ? String(u) : '';
  const STAGES = [['develop', 'develop'], ['dev', 'dev env'], ['main', 'main'], ['release', 'release'], ['test', 'test'], ['stg', 'stg'], ['prod', 'prod']];
  /* unknown 用 ❔ 而不是半形 '?'：其餘四個都是 emoji（彩色字型），中間夾一個一般文字字型的
     問號，看起來像缺字或破圖——Leon 2026-09-17 就是這樣誤判成「死圖」回報的。語意不變。 */
  const BADGE = {done: '✅', partial: '⏳', pending: '⏳', unknown: '❔', na: '—'};
  const STATE_TEXT = {done: '已到', partial: '部分', pending: '還沒', unknown: '判定不出', na: '不適用'};
  const PR_STATE = {open: '開著', merged: '已合併', closed: '沒合併就關了'};
  const CI_BADGE = {success: '✅', failure: '❌', pending: '⏳'};
  let DATA = null, LOAD_ERR = '', ONLY_NOT_PROD = false;

  const CSS = `
  .tp-env{font-size:12px;color:var(--subtle);margin:6px 0;line-height:1.6}
  .tp-scroll{overflow-x:auto;margin:6px 0}
  .tp-table{border-collapse:collapse;width:100%;font-size:12px}
  .tp-table th,.tp-table td{border-bottom:1px solid var(--line-soft);padding:5px 4px;text-align:left;vertical-align:top}
  .tp-table th{font-size:11px;color:var(--subtle);white-space:nowrap}
  .tp-table td.tp-stage{text-align:center;white-space:nowrap}
  .tp-name{display:block;color:var(--text);max-width:16em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .tp-badge{display:inline-block;min-width:1.4em;font-weight:700}
  .tp-badge.unknown{border:1px dashed var(--ink);border-radius:3px}
  .tp-frac{font-size:10px;color:var(--subtle);display:block}
  .tp-prs{display:flex;flex-direction:column;gap:2px}
  .tp-pr{white-space:nowrap}
  .tp-pr.closed a{text-decoration:line-through}
  .tp-compact{border:1px solid var(--line-soft);border-radius:4px;padding:8px;margin:6px 0;font-size:12px}
  .tp-compact .tp-line{display:flex;gap:8px;flex-wrap:wrap;margin-top:4px}
  .tp-more{font-size:12px;color:var(--warn);margin:6px 0}
  .tp-table tr.tp-hl td{background:var(--warn-soft)}`;

  function injectStyle(){
    if (document.getElementById('progress-style')) return;
    const s = document.createElement('style');
    s.id = 'progress-style'; s.textContent = CSS;
    document.head.appendChild(s);
  }

  async function load(){
    try{
      const r = await fetch('/api/tasks/progress');
      if (!r.ok) throw new Error('HTTP ' + r.status);
      DATA = await r.json(); LOAD_ERR = '';
    }catch(e){ LOAD_ERR = String(e.message || e); }
    return DATA;
  }

  /* 階段徽章：title 放「部分 1/2」與判定不出的原因——原因是外部資料組出來的，照樣跳脫 */
  function badge(st){
    st = st || {};
    const state = BADGE[st.state] ? st.state : 'unknown';
    const frac = st.total > 1 || state === 'partial' ? '<span class="tp-frac">' + esc(st.done) + '/' + esc(st.total) + '</span>' : '';
    const tip = STATE_TEXT[state] + (st.detail ? '：' + st.detail : '') + (st.reason ? '（' + st.reason + '）' : '');
    return '<span class="tp-badge ' + state + '" data-tp-state="' + state + '" title="' + esc(tip) + '">' + BADGE[state] + '</span>' + frac;
  }

  function prLink(pr){
    const u = safeUrl(pr.url), ci = pr.ci || {};
    const label = '#' + esc(pr.number);
    const tip = (PR_STATE[pr.state] || '') + (pr.merged ? '' : '') + ' → ' + (pr.base || '') + '：' + (pr.title || '');
    return '<span class="tp-pr ' + esc(pr.merged ? 'merged' : pr.state) + '" title="' + esc(tip) + '">'
      + (u ? '<a href="' + esc(u) + '" target="_blank" rel="noopener noreferrer" data-external>' + label + '</a>' : label)
      + ' <span class="trk-meta">' + esc(pr.merged ? '已合併' : PR_STATE[pr.state] || '') + '</span>'
      + (CI_BADGE[ci.verdict] ? ' <span title="CI ' + esc(ci.verdict) + (ci.failed && ci.failed.length ? '：' + esc(ci.failed.join('、')) : '') + '">CI' + CI_BADGE[ci.verdict] + '</span>' : '')
      + '</span>';
  }

  function ticketLink(t){
    const u = safeUrl(t.url);
    return u ? '<a href="' + esc(u) + '" target="_blank" rel="noopener noreferrer" data-external>CU-' + esc(t.id) + '</a>' : 'CU-' + esc(t.id);
  }

  function envLine(d){
    const e = d.env || {};
    const prod = e.prod_version ? 'prod 跑 <b>' + esc(e.prod_version) + '</b>（' + esc(e.prod_from) + '）' : '<span class="bad">prod 版本讀不到：' + esc(e.prod_error || '?') + '</span>';
    const envs = e.envs || {};
    const one = n => (envs[n] || {}).version ? n + ' 跑 <b>' + esc(envs[n].version) + '</b>（' + esc(envs[n].from) + '）'
      : '<span class="bad">' + n + ' 版本讀不到：' + esc((envs[n] || {}).error || '?') + '</span>';
    const dev = e.dev_last ? '最近一次 dev 部署 ' + esc(e.dev_last.sha) + '（' + esc(e.dev_last.at) + '）' : 'dev 部署讀不到' + (e.dev_error ? '：' + esc(e.dev_error) : '');
    return '<p class="tp-env">develop ' + esc(e.develop || '?') + '・main ' + esc(e.main || '?') + '<br>' + one('test') + '<br>' + one('stg') + '<br>' + prod + '<br>' + dev
      + '<br>上一輪：' + esc(d.last_round_at || '還沒跑') + (d.last_round_s != null ? '（' + esc(d.last_round_s) + ' 秒）' : '') + '</p>';
  }

  function sourceErrors(d){
    const names = {git: 'git（mirror）', github: 'GitHub PR', github_ci: 'GitHub CI', github_deploys: 'GitHub 部署', github_cd: 'GitHub cd.yml 部署',
      clickup: 'ClickUp', clickup_single: 'ClickUp 單張', kubectl: 'kubectl', flow: '變更流向'};
    return Object.keys(d.sources || {}).filter(k => (d.sources[k] || {}).error)
      .map(k => '<p class="trk-note bad">' + esc(names[k] || k) + '：' + esc(d.sources[k].error) + '</p>').join('');
  }

  function rows(d){
    const list = (d.tickets || []).filter(t => !ONLY_NOT_PROD || ((t.stages || {}).prod || {}).state !== 'done');
    if (!list.length) return '<div class="trk-empty">' + ((d.tickets || []).length ? '全部都已上 prod。' : '還沒有資料（第一輪跑完才有）。') + '</div>';
    return '<div class="tp-scroll"><table class="tp-table"><thead><tr><th>單</th><th>PR</th>'
      + STAGES.map(s => '<th>' + s[1] + '</th>').join('') + '</tr></thead><tbody>'
      + list.map(t => '<tr data-tp-ticket="' + esc(t.id) + '"><td>' + ticketLink(t) + '<span class="tp-name" title="' + esc(t.name) + '">' + esc(t.name) + '</span>'
        + '<span class="trk-meta">' + esc(t.status) + '</span> <button type="button" class="trk-linkbtn" data-trk-task-filter="' + esc(t.id) + '">看動態</button></td><td><div class="tp-prs">'
        + ((t.prs || []).length ? t.prs.map(prLink).join('') : '<span class="trk-meta">還沒發 PR</span>') + '</div></td>'
        + STAGES.map(s => '<td class="tp-stage" data-tp-stage="' + s[0] + '">' + badge((t.stages || {})[s[0]]) + '</td>').join('') + '</tr>').join('')
      + '</tbody></table></div>';
  }

  /* 動態清單的「任務進度」分頁內容 */
  function panelHtml(){
    injectStyle();
    const d = DATA;
    if (!d) return '<div class="trk-empty">' + (LOAD_ERR ? '讀不到 /api/tasks/progress：' + esc(LOAD_ERR) : '載入中…') + '</div>';
    if (d.passive || (d.error && !(d.tickets || []).length && !d.enabled)) return '<p class="trk-note bad">' + esc(d.error) + '</p>';
    if (!d.enabled) return '<div class="trk-empty">任務追蹤關閉時不算任務進度（零對外呼叫）。開啟後每 5 分鐘算一次。</div>';
    return envLine(d) + sourceErrors(d) + (d.error ? '<p class="trk-note bad">上一輪出錯：' + esc(d.error) + '</p>' : '')
      + (d.notes || []).map(n => '<p class="trk-note">⚠️ ' + esc(n) + '</p>').join('')
      + '<label class="trk-meta"><input type="checkbox" data-tp-filter' + (ONLY_NOT_PROD ? ' checked' : '') + '> 只看未上 prod</label>'
      + rows(d) + (d.more ? '<p class="tp-more">還有 ' + esc(d.more) + ' 張沒列（只列更新時間最新的 ' + esc((d.cadence || {}).ticket_cap || 60) + ' 張）</p>' : '');
  }

  /* 貓的詳細資訊：這隻綁定的單有進度資料時，精簡版的同一列 */
  function detailHtml(catId){
    injectStyle();
    const mine = ((DATA && DATA.tickets) || []).filter(t => (t.cats || []).indexOf(catId) >= 0);
    if (!mine.length) return '';
    return mine.map(t => '<div class="tp-compact" data-tp-ticket="' + esc(t.id) + '"><b>任務進度</b> ' + ticketLink(t) + ' <span class="trk-meta">' + esc(t.status) + '</span>'
      + '<div class="tp-line">' + STAGES.map(s => '<span data-tp-stage="' + s[0] + '">' + s[1] + ' ' + badge((t.stages || {})[s[0]]) + '</span>').join('') + '</div>'
      + '<div class="tp-line">' + ((t.prs || []).length ? t.prs.map(prLink).join('') : '<span class="trk-meta">還沒發 PR</span>') + '</div></div>').join('');
  }

  function count(){ return ((DATA && DATA.tickets) || []).length; }
  function data(){ return DATA; }          // js/change-flow.js 讀同一份回應的 flow，不另外發請求
  function has(id){ return ((DATA && DATA.tickets) || []).some(t => t.id === id); }
  function setOnlyNotProd(v){ ONLY_NOT_PROD = !!v; }

  window.TaskProgress = {load, panelHtml, detailHtml, count, has, setOnlyNotProd, data};
})();
