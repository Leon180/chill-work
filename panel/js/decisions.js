/* 決策收件匣的前端（後端見 panel_decisions.py；決定見 docs/adr/0021）。
 *
 * Leon 2026-09-22：「需要我回覆的可以做成像是信箱那樣……讓我直接在那邊回覆，不用切來切去」。
 * 所以它是 segmented 的一顆（跟「訊息」同一種：換掉舞台那一格，**不是覆蓋層**——
 * 右欄終端、待處理橫條原封不動），左邊是列表、右邊是閱讀窗格。
 *
 * ## 這支檔案只打三條端點
 *   GET  /api/decisions
 *   POST /api/decisions/<id>/answer    {choice, text, also_session}
 *   POST /api/decisions/<id>/withdraw  {reason}
 *   GET  /api/mail                      （報告清單：沒有決策連到的報告列成「只有報告」）
 * 報告的閱讀與段落評論交給 js/mail.js（PanelMail.mount）。Leon 2026-10-14：「報告和決策應該要一起」——
 * 決策連得到報告（伺服器附 d.mail）就把報告畫在問題下面；送出回覆時段落評論一起帶上（body.review）。
 * **請求裡沒有收件人**：送給誰由伺服器決定（現任 orchestrator；勾選時加上這一則登記的來源 session）。
 *
 * ## 渲染（照 PANEL-XSS-AUDIT.md 的做法）
 *   - 問題全文走 panel.html 的 `md()`：先 `esc()` 再把固定幾種形狀換成固定標籤，連結只認 https?:。
 *     程式碼區塊（```）整段 `esc()` 後放進 <pre>。`md` 不在（例如單獨載入這支）就整段當純文字。
 *   - 其他欄位一律 `esc()`；相關連結只有 http(s) 會變成 <a data-external>，路徑畫成 <code>。
 *   - id 只接受 12 碼十六進位才拿去組 URL 或放進 data-*。
 */
(function (global) {
  'use strict';

  var esc = global.PanelEscape.esc;
  var POLL_MS = 10000;
  var MAX_TEXT = 4000;
  var ID_RE = /^[0-9a-f]{12}$/;
  var MAIL_RE = /^[0-9a-f]{16}$/;
  var MAIL_MAX = 30;          // 每一組報告最多列幾封（新的在前）
  /* 報告生命週期（orch_mail.py）：沒掛在決策上的報告照狀態分組。待看的展開，已轉述／已結束預設收起來。
   * attached 但這裡找不到那則決策（決策被 prune 了）＝當成已結束。 */
  var MAIL_GROUPS = [{key: 'delivered', label: '待看的報告', fold: false},
                     {key: 'relayed', label: '已轉述（不需決策）', fold: true},
                     {key: 'closed', label: '已結束的報告', fold: true}];
  var MAIL_LABEL = {delivered: '待看', relayed: '已轉述', attached: '掛在決策', closed: '已結束'};

  var TOKEN = '';
  var DATA = [];              // /api/decisions 的最後一份（伺服器已排好序）
  var MAILS = [];             // 沒有決策連到的報告（/api/mail 扣掉 d.mail）
  var LOAD_ERR = '';
  var CUR = '';               // 閱讀窗格正在看哪一則（12 碼＝決策；16 碼＝只有報告）
  var READ_KEY = '';          // 閱讀窗格上次畫的是哪個版本（不變就不重畫，免得吃掉打到一半的字）
  var DRAFT = {id: '', choice: '', text: '', also: false};
  var MSG = {text: '', bad: false};
  var BUSY = false;
  var NAMES = {};             // session id → 名字（panel.html 每次重畫時餵進來）
  var timer = null;

  var CSS = [
    '.dec-view{grid-area:main;display:none;min-width:0;min-height:0}',
    'body[data-view="decisions"] .dec-view{display:grid;grid-template-columns:340px minmax(0,1fr)}',
    'body[data-view="decisions"] .focus-view,body[data-view="decisions"] .list-view{display:none}',
    '.dec-list{border-right:1px solid var(--line);overflow:auto;min-height:0;padding:14px 12px;background:var(--surface)}',
    '.dec-list h2{font-size:16px;margin:4px 4px 10px}',
    '.dec-sec{font-size:11px;color:var(--subtle);margin:12px 4px 6px;letter-spacing:.04em}',
    '.dec-item{display:block;width:100%;text-align:left;border:1px solid var(--line-soft);border-radius:6px;',
    '  background:var(--card);color:var(--text);padding:9px 10px;margin:0 0 6px;cursor:pointer;font:inherit}',
    '.dec-item:hover{background:var(--row-hover);border-color:var(--row-hover-line)}',
    '.dec-item[aria-current="true"]{border-color:var(--accent);box-shadow:inset 3px 0 0 var(--accent)}',
    '.dec-item.urgent{box-shadow:inset 3px 0 0 var(--danger)}',
    '.dec-item.closed{opacity:.72}',
    '.dec-l1{display:flex;gap:6px;align-items:baseline}',
    '.dec-l1 b{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13px}',
    '.dec-age{font-size:11px;color:var(--subtle);white-space:nowrap}',
    '.dec-l2,.dec-l3{display:block;font-size:11.5px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin-top:2px}',
    '.dec-tag{font-size:10.5px;border-radius:3px;padding:0 5px;border:1px solid var(--line);white-space:nowrap}',
    '.dec-tag.urgent{background:var(--danger-soft);border-color:var(--danger);color:var(--danger)}',
    '.dec-tag.answered{background:var(--accent-soft);border-color:var(--accent-line)}',
    '.dec-read{overflow:auto;min-height:0;padding:20px 26px}',
    '.dec-read h2{font-size:17px;margin:6px 0 6px;overflow-wrap:anywhere}',
    '.dec-meta{font-size:12px;color:var(--subtle);display:flex;gap:8px;flex-wrap:wrap;align-items:center}',
    '.dec-q{margin:14px 0;padding:12px 14px;border:1px solid var(--line-soft);border-radius:6px;background:var(--card);',
    '  font-size:13.5px;line-height:1.7;overflow-wrap:anywhere}',
    '.dec-q pre{white-space:pre-wrap;background:var(--sunken);padding:8px;border-radius:4px;font-size:12px}',
    '.dec-links{font-size:12px;margin:0 0 12px}',
    '.dec-links li{overflow-wrap:anywhere}',
    '.dec-opts{display:flex;flex-direction:column;gap:6px;margin:10px 0}',
    '.dec-opt{text-align:left;border:1px solid var(--line);border-radius:6px;background:var(--surface);color:var(--text);',
    '  padding:9px 12px;font:inherit;cursor:pointer;display:flex;gap:8px;align-items:baseline}',
    '.dec-opt[aria-pressed="true"]{border-color:var(--accent);background:var(--selected-bg);color:var(--selected-fg)}',
    '.dec-opt code{font-size:11px;color:var(--subtle)}',
    '.dec-rec{font-size:10.5px;border:1px solid var(--accent-line);background:var(--accent-soft);border-radius:3px;padding:0 5px}',
    '.dec-form label{display:block;font-size:12px;color:var(--subtle);margin:10px 0 4px}',
    '.dec-form textarea{width:100%;min-height:90px;box-sizing:border-box;border:1px solid var(--line);border-radius:6px;',
    '  background:var(--surface);color:var(--text);padding:8px;font:inherit;font-size:13px}',
    '.dec-bytes{font-size:11px;color:var(--subtle)}',
    '.dec-bytes.bad,.dec-msg.bad{color:var(--danger)}',
    '.dec-also{display:flex;gap:6px;align-items:center;font-size:12.5px;margin:10px 0}',
    '.dec-to{font-size:12px;color:var(--muted);margin:6px 0 12px}',
    '.dec-actions{display:flex;gap:10px;flex-wrap:wrap}',
    '.dec-send{background:var(--accent);color:var(--on-accent);border:1px solid var(--accent);border-radius:6px;padding:8px 16px;font-weight:700;cursor:pointer}',
    '.dec-send:disabled{opacity:.45;cursor:not-allowed}',
    '.dec-ghost{background:transparent;border:1px solid var(--line);color:var(--text);border-radius:6px;padding:8px 14px;cursor:pointer}',
    '.dec-answer{border:1px solid var(--accent-line);background:var(--accent-soft);border-radius:6px;padding:10px 14px;font-size:13px}',
    '.dec-answer .dec-atext{white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0}',
    '.dec-answer ul{margin:6px 0 0;padding-left:18px;font-size:12px}',
    '.dec-msg{font-size:12.5px;margin:10px 0;overflow-wrap:anywhere}',
    '.dec-empty{color:var(--subtle);font-size:13px;padding:30px 10px;text-align:center}',
    '.dec-back{display:none}',
    '.nav-count.urgent{background:var(--danger);color:var(--on-ink)}',
    '@media (max-width:760px){',
    '  body[data-view="decisions"] .dec-view{display:block}',
    '  body[data-view="decisions"][data-dec="read"] .dec-list{display:none}',
    '  body[data-view="decisions"]:not([data-dec="read"]) .dec-read{display:none}',
    '  .dec-back{display:inline-block}',
    '}'
  ].join('\n');

  /* ── 小工具 ─────────────────────────────────────────────── */
  function $(id) { return document.getElementById(id); }
  function bytes(text) { return new TextEncoder().encode(text).length; }
  function find(id) { return DATA.find(function (d) { return d.id === id; }) || null; }
  function findMail(id) { return MAILS.find(function (m) { return m.id === id; }) || null; }
  function hasMail() { return !!global.PanelMail; }
  function openItems() { return DATA.filter(function (d) { return d.status === 'open'; }); }

  function ago(iso) {
    var t = Date.parse(iso || '');
    if (!isFinite(t)) return '';
    var s = Math.max(0, Math.round((Date.now() - t) / 1000));
    if (s < 90) return '剛剛';
    if (s < 5400) return Math.round(s / 60) + ' 分鐘';
    if (s < 172800) return Math.round(s / 3600) + ' 小時';
    return Math.round(s / 86400) + ' 天';
  }
  function when(iso) { return String(iso || '').replace('T', ' ').slice(0, 16); }
  function who(sid) {
    if (!sid) return 'orchestrator 自己';
    return NAMES[sid] ? NAMES[sid] + '（' + sid + '）' : sid;
  }
  /* 一行摘要：問題的第一個非空行，去掉 markdown 的前綴符號。只拿來當純文字（esc 過才進 DOM）。 */
  function summary(q) {
    var line = String(q || '').split('\n').map(function (l) { return l.trim(); })
      .filter(function (l) { return l && l.indexOf('```') !== 0; })[0] || '';
    return line.replace(/^(#{1,6}\s+|[-*>]\s+|\d+[.)]\s+)/, '').replace(/[`*]/g, '').slice(0, 120);
  }
  function renderQuestion(text) {
    var md = typeof global.md === 'function' ? global.md : null;
    return String(text).split('```').map(function (seg, i) {
      if (i % 2 === 1) {
        var nl = seg.indexOf('\n');
        return '<pre>' + esc(nl >= 0 ? seg.slice(nl + 1) : seg) + '</pre>';
      }
      return md ? md(seg) : '<div style="white-space:pre-wrap">' + esc(seg) + '</div>';
    }).join('');
  }
  function linkHtml(link) {
    if (/^https?:\/\//i.test(link)) {
      return '<a href="' + esc(link) + '" target="_blank" rel="noopener noreferrer" data-external>' + esc(link) + '</a>';
    }
    return '<code>' + esc(link) + '</code>';
  }

  /* ── 列表 ─────────────────────────────────────────────── */
  function itemHtml(d) {
    var tags = (d.urgency === 'urgent' && d.status === 'open' ? '<span class="dec-tag urgent">緊急</span>' : '')
      + (d.status === 'answered' ? '<span class="dec-tag answered">已回覆</span>' : '')
      + (d.status === 'withdrawn' ? '<span class="dec-tag">已撤回</span>' : '')
      + (d.mail ? '<span class="dec-tag">有報告</span>' : '');
    var age = d.status === 'open' ? '等 ' + ago(d.created_at) : when((d.answer || {}).at || d.withdrawn_at);
    return '<button type="button" class="dec-item' + (d.status === 'open' ? '' : ' closed')
      + (d.urgency === 'urgent' && d.status === 'open' ? ' urgent' : '') + '" data-dec-open="' + esc(d.id)
      + '" aria-current="' + (d.id === CUR) + '">'
      + '<span class="dec-l1">' + tags + '<b>' + esc(d.title) + '</b><span class="dec-age">' + esc(age) + '</span></span>'
      + '<span class="dec-l2">' + esc(who(d.session)) + (d.ref ? ' · ' + esc(d.ref) : '') + '</span>'
      + '<span class="dec-l3">' + esc(summary(d.question)) + '</span></button>';
  }

  function mailItemHtml(m) {
    return '<button type="button" class="dec-item' + (m.reviews ? ' closed' : '') + '" data-dec-open="' + esc(m.id)
      + '" aria-current="' + (m.id === CUR) + '">'
      + '<span class="dec-l1">' + (m.reviews ? '<span class="dec-tag answered">已評論</span>' : '')
      + '<b>' + esc(m.description || m.id) + '</b><span class="dec-age">' + esc(when(m.created_at)) + '</span></span>'
      + '<span class="dec-l2">' + esc(who(m.from)) + (m.ref ? ' · ' + esc(m.ref) : '') + '</span>'
      + '<span class="dec-l3">' + esc(m.tldr || '') + '</span></button>';
  }

  function mailGroup(m) { return m.state === 'relayed' ? 'relayed' : (m.state === 'delivered' || !m.state ? 'delivered' : 'closed'); }

  function mailGroupsHtml(host) {
    if (!MAILS.length) return '';
    var cur = findMail(CUR);
    return '<div class="dec-sec">只有報告（' + MAILS.length + '）</div>' + MAIL_GROUPS.map(function (g) {
      var rows = MAILS.filter(function (m) { return mailGroup(m) === g.key; });
      if (!rows.length) return '';
      var items = rows.slice(0, MAIL_MAX).map(mailItemHtml).join('')
        + (rows.length > MAIL_MAX ? '<p class="dec-meta">還有 ' + (rows.length - MAIL_MAX) + ' 封較舊的沒列出</p>' : '');
      var title = esc(g.label) + '（' + rows.length + '）';
      if (!g.fold) return '<div class="dec-sec" data-mail-group="' + g.key + '">' + title + '</div>' + items;
      var prev = host.querySelector('details[data-mail-group="' + g.key + '"]');
      var open = prev ? prev.open : !!(cur && mailGroup(cur) === g.key);
      return '<details class="dec-mails" data-mail-group="' + g.key + '"' + (open ? ' open' : '') + '><summary class="dec-sec">'
        + title + '</summary>' + items + '</details>';
    }).join('');
  }

  function renderList() {
    var host = $('dec-list');
    if (!host) return;
    var open = openItems(), closed = DATA.filter(function (d) { return d.status !== 'open'; });
    var ae = document.activeElement, focus = ae && host.contains(ae) && ae.dataset ? ae.dataset.decOpen : '';
    var fold = host.querySelector('details.dec-closed');
    var foldOpen = fold ? fold.open : (find(CUR) && find(CUR).status !== 'open');
    host.innerHTML = '<h2>決策收件匣</h2>'
      + (LOAD_ERR ? '<p class="dec-msg bad" role="alert">' + esc(LOAD_ERR) + '</p>' : '')
      + '<div class="dec-sec">未回覆（' + open.length + '）</div>'
      + (open.length ? open.map(itemHtml).join('') : '<p class="dec-empty">沒有在等你決定的事。</p>')
      + (closed.length ? '<details class="dec-closed"' + (foldOpen ? ' open' : '')
        + '><summary class="dec-sec">已結束（' + closed.length + '）</summary>' + closed.map(itemHtml).join('') + '</details>' : '')
      + mailGroupsHtml(host);
    /* 每 10 秒重畫一次列表：焦點在某一則上時要放回去，不然鍵盤使用者每 10 秒被踢回頁首 */
    if (focus && (ID_RE.test(focus) || MAIL_RE.test(focus))) {
      var back = host.querySelector('[data-dec-open="' + focus + '"]');
      if (back) back.focus({preventScroll: true});
    }
  }

  /* ── 閱讀窗格 ───────────────────────────────────────────── */
  function formHtml(d) {
    if (DRAFT.id !== d.id) DRAFT = {id: d.id, choice: '', text: '', also: false};
    var opts = d.options.map(function (o) {
      return '<button type="button" class="dec-opt" data-dec-choice="' + esc(o.key) + '" aria-pressed="' + (DRAFT.choice === o.key) + '">'
        + '<code>' + esc(o.key) + '</code><span>' + esc(o.text) + '</span>'
        + (o.key === d.recommend ? '<span class="dec-rec">orchestrator 建議</span>' : '') + '</button>';
    }).join('');
    return '<div class="dec-form">'
      + (opts ? '<div class="dec-opts" role="group" aria-label="選項">' + opts + '</div>' : '')
      + '<label for="dec-text">' + (opts ? '補充（可選）' : '你的回覆') + '</label>'
      + '<textarea id="dec-text" placeholder="寫給 orchestrator 的話"></textarea>'
      + '<span class="dec-bytes" id="dec-bytes"></span>'
      + (d.session ? '<label class="dec-also"><input type="checkbox" id="dec-also"' + (DRAFT.also ? ' checked' : '') + '>'
        + ' 同時直接送給來源 session ' + esc(who(d.session)) + '</label>' : '')
      + '<p class="dec-to" id="dec-to"></p>'
      + '<div class="dec-actions"><button type="button" class="dec-send" data-dec-send>送出回覆</button>'
      + '<button type="button" class="dec-ghost" data-dec-withdraw>撤回這一則（不回覆）</button></div></div>';
  }

  function answerHtml(d) {
    var a = d.answer || {}, opt = d.options.find(function (o) { return o.key === a.choice; });
    return '<div class="dec-answer"><b>你的回覆</b>（' + esc(when(a.at)) + '）'
      + (a.choice ? '<div>選擇：<code>' + esc(a.choice) + '</code> ' + esc(opt ? opt.text : '') + '</div>' : '')
      + (a.text ? '<div class="dec-atext">' + esc(a.text) + '</div>' : '')
      + '<ul>' + (a.delivered || []).map(function (x) {
        return '<li>' + esc(x.to === 'orchestrator' ? 'orchestrator ' + x.id : '來源 session ' + who(x.id)) + '：'
          + (x.ok ? '已投遞' : '失敗——' + esc(x.message)) + '</li>';
      }).join('') + '</ul></div>';
  }

  function readHtml(d) {
    var status = {open: '未回覆', answered: '已回覆', withdrawn: '已撤回'}[d.status];
    return '<button type="button" class="dec-ghost dec-back" data-dec-back>← 收件匣</button>'
      + '<h2>' + esc(d.title) + '</h2>'
      + '<div class="dec-meta"><span class="dec-tag' + (d.status === 'answered' ? ' answered' : '') + '">' + esc(status) + '</span>'
      + (d.urgency === 'urgent' ? '<span class="dec-tag urgent">緊急</span>' : '')
      + '<span>來源：' + esc(who(d.session)) + '</span>' + (d.ref ? '<span>單號／PR：' + esc(d.ref) + '</span>' : '')
      + '<span>建立 ' + esc(when(d.created_at)) + (d.status === 'open' ? '（已等 ' + esc(ago(d.created_at)) + '）' : '') + '</span></div>'
      + '<div class="dec-q">' + renderQuestion(d.question) + '</div>'
      + (d.links.length ? '<ul class="dec-links" aria-label="相關連結">' + d.links.map(function (l) {
        return '<li>' + linkHtml(l) + '</li>'; }).join('') + '</ul>' : '')
      + (d.mail ? '<div id="dec-report"></div>' : '<p class="dec-meta">沒有報告</p>')
      + (d.status === 'open' ? formHtml(d) : '')
      + (d.status === 'answered' ? answerHtml(d)
        + '<div class="dec-actions" style="margin-top:10px"><button type="button" class="dec-ghost" data-dec-withdraw>撤回這個回覆</button></div>' : '')
      + (d.status === 'withdrawn' ? (d.answer ? answerHtml(d) : '') + '<p class="dec-msg">已於 ' + esc(when(d.withdrawn_at))
        + ' 撤回' + (d.withdrawn_by === 'cli' ? '（orchestrator 撤回）' : '') + (d.withdraw_reason ? '：' + esc(d.withdraw_reason) : '') + '</p>' : '')
      + '<p class="dec-msg' + (MSG.bad ? ' bad' : '') + '" id="dec-msg" role="status">' + esc(MSG.text) + '</p>';
  }

  function renderRead(force) {
    var host = $('dec-read');
    if (!host) return;
    var d = find(CUR);
    var key = d ? d.id + '|' + d.status + '|' + ((d.answer || {}).at || '') + '|' + (d.mail || '') + '|' + (NAMES[d.session] || '')
      : CUR + '|' + DATA.length + '|' + MAILS.length + '|' + ((findMail(CUR) || {}).state || '');
    if (!force && key === READ_KEY) return;
    READ_KEY = key;
    var m = d ? null : findMail(CUR);
    if (m) {
      host.innerHTML = '<button type="button" class="dec-ghost dec-back" data-dec-back>← 收件匣</button>'
        + '<h2>' + esc(m.description || m.id) + '</h2><div class="dec-meta"><span class="dec-tag">只有報告</span>'
        + '<span class="dec-tag">' + esc(MAIL_LABEL[m.state] || '待看') + '</span>'
        + '<span>來源：' + esc(who(m.from)) + '</span></div>'
        + '<div class="dec-actions" style="margin:10px 0">' + ['delivered', 'relayed', 'closed'].filter(function (k) {
          return k !== mailGroup(m); }).map(function (k) {
          return '<button type="button" class="dec-ghost" data-mail-state="' + k + '">標成' + esc(MAIL_LABEL[k]) + '</button>';
        }).join('') + '</div><p class="dec-msg' + (MSG.bad ? ' bad' : '') + '" id="dec-msg" role="status">' + esc(MSG.text) + '</p>'
        + '<div id="dec-report"></div>';
      if (hasMail()) global.PanelMail.mount($('dec-report'), m.id, 'standalone', loadMails);
      return;
    }
    if (!d) {
      host.innerHTML = '<p class="dec-empty">' + (DATA.length ? '從左邊選一則來看。' : '收件匣是空的。orchestrator 有需要你決定的事時會出現在這裡。') + '</p>';
      return;
    }
    host.innerHTML = readHtml(d);
    if (d.mail && hasMail()) global.PanelMail.mount($('dec-report'), d.mail, d.status === 'open' ? 'embedded' : 'standalone');
    var ta = $('dec-text');
    if (ta) ta.value = DRAFT.text;
    syncForm();
  }

  /* 表單的即時狀態：位元組數、送出鈕能不能按、「會送給誰」。只改這幾個元素，不重畫。 */
  function syncForm() {
    var d = find(CUR), ta = $('dec-text');
    if (!d || !ta) return;
    var n = bytes(DRAFT.text), el = $('dec-bytes');
    el.textContent = n + ' / ' + MAX_TEXT + ' bytes';
    el.className = 'dec-bytes' + (n > MAX_TEXT ? ' bad' : '');
    var btn = document.querySelector('[data-dec-send]');
    btn.disabled = BUSY || n > MAX_TEXT || !(DRAFT.choice || DRAFT.text.trim());
    $('dec-to').textContent = '會送給：現任 orchestrator（由它轉達與執行）'
      + (DRAFT.also && d.session ? '＋來源 session ' + who(d.session) : '');
    document.querySelectorAll('[data-dec-choice]').forEach(function (b) {
      b.setAttribute('aria-pressed', String(b.dataset.decChoice === DRAFT.choice));
    });
  }

  function badge() {
    var open = openItems(), urgent = open.filter(function (d) { return d.urgency === 'urgent'; }).length;
    var el = $('nav-decisions');
    if (el) {
      el.textContent = open.length ? String(open.length) : '–';
      el.title = open.length ? '未回覆 ' + open.length + ' 則' + (urgent ? '（緊急 ' + urgent + '）' : '') : '沒有未回覆的決策';
      el.classList.toggle('urgent', urgent > 0);
    }
    var count = $('decision-count'), chips = $('decision-list');
    if (count) count.textContent = open.length;
    if (chips) {
      chips.innerHTML = open.slice(0, 3).map(function (d) {
        return '<button type="button" class="qchip" data-dec-jump="' + esc(d.id) + '" title="' + esc(summary(d.question)) + '">'
          + '<span class="queue-title">' + (d.urgency === 'urgent' ? '❗' : '') + esc(d.title) + '</span></button>';
      }).join('');
    }
  }

  function render(force) {
    renderList();
    renderRead(force);
    badge();
  }

  /* ── 網路 ─────────────────────────────────────────────── */
  function failText(r, j) {
    return (j.message || j.error || 'HTTP ' + r.status)
      + (r.status === 404 && !j.message ? '（面板後端可能還沒重啟到新版）' : '');
  }

  async function load() {
    try {
      var r = await fetch('/api/decisions');
      var j = await r.json().catch(function () { return {}; });
      if (!r.ok) { LOAD_ERR = '讀不到決策收件匣：' + failText(r, j); render(false); return; }
      DATA = Array.isArray(j.decisions) ? j.decisions.filter(function (d) { return d && ID_RE.test(d.id); }) : [];
      LOAD_ERR = j.error || '';
    } catch (e) {
      LOAD_ERR = '讀不到決策收件匣：' + e.message;
    }
    render(false);
    loadMails();
  }

  /* 報告清單：扣掉已經連到決策的那幾封（它們畫在決策底下）。讀不到不擋決策收件匣。 */
  async function loadMails() {
    if (!hasMail()) return;
    try {
      var linked = {};
      DATA.forEach(function (d) { if (d.mail) linked[d.mail] = true; });
      var got = await global.PanelMail.list();
      // 只列 kind=report：decision／fyi 類的信是通知，不是交付物（決策本身已經在上面）
      MAILS = got.mails.filter(function (m) { return m && MAIL_RE.test(m.id) && m.kind === 'report' && !linked[m.id]; });
      var owner = MAIL_RE.test(CUR) && DATA.find(function (d) { return d.mail === CUR; });   // 深連結指到的報告其實掛在決策下
      if (owner) { CUR = owner.id; render(true); return; }
    } catch (e) {
      MAILS = [];
      LOAD_ERR = LOAD_ERR || '讀不到報告清單：' + e.message;
    }
    render(false);
  }

  async function post(id, action, body) {
    if (!ID_RE.test(id) || BUSY) return;
    BUSY = true; MSG = {text: '送出中…', bad: false}; setMsg(); syncForm();
    try {
      var r = await fetch('/api/decisions/' + id + '/' + action, {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN}, body: JSON.stringify(body)});
      var j = await r.json().catch(function () { return {}; });
      MSG = {text: r.ok ? j.message : failText(r, j), bad: !r.ok};
      if (r.ok && j.decision && ID_RE.test(j.decision.id)) {
        var mail = (find(j.decision.id) || {}).mail;
        DATA = DATA.map(function (d) { return d.id === j.decision.id ? Object.assign({}, j.decision, {mail: mail}) : d; });
        if (action === 'answer') {
          DRAFT = {id: '', choice: '', text: '', also: false};
          if (body.review && hasMail()) global.PanelMail.sent('');
        }
      }
    } catch (e) {
      MSG = {text: '送不出去：' + e.message, bad: true};
    }
    BUSY = false;
    render(true);
    load();
  }

  async function setMailState(mid, state) {
    if (!MAIL_RE.test(mid) || BUSY) return;
    BUSY = true;
    try {
      var r = await fetch('/api/mail/' + mid + '/state', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN}, body: JSON.stringify({state: state})});
      var j = await r.json().catch(function () { return {}; });
      MSG = {text: r.ok ? j.message : failText(r, j), bad: !r.ok};
      if (r.ok) MAILS = MAILS.map(function (m) { return m.id === mid ? Object.assign({}, m, {state: j.state}) : m; });
    } catch (e) {
      MSG = {text: '改不了狀態：' + e.message, bad: true};
    }
    BUSY = false;
    render(true);
  }

  function setMsg() {
    var el = $('dec-msg');
    if (el) { el.textContent = MSG.text; el.className = 'dec-msg' + (MSG.bad ? ' bad' : ''); }
  }

  /* ── 事件（掛在自己的容器上，不碰 document 的按鍵）──────────────── */
  function select(id) {
    if (!ID_RE.test(id) && !MAIL_RE.test(id)) return;
    if (id !== CUR) MSG = {text: '', bad: false};
    CUR = id;
    document.body.dataset.dec = 'read';
    render(true);
    var h = document.querySelector('#dec-read h2');
    if (h) { h.tabIndex = -1; h.focus({preventScroll: true}); }
  }

  async function onClick(e) {
    var t = e.target;
    var open = t.closest('[data-dec-open]');
    if (open) { select(open.dataset.decOpen); return; }
    if (t.closest('[data-dec-back]')) { document.body.dataset.dec = 'list'; return; }
    var ms = t.closest('[data-mail-state]');
    if (ms) { setMailState(CUR, ms.dataset.mailState); return; }
    var c = t.closest('[data-dec-choice]');
    if (c) { DRAFT.choice = DRAFT.choice === c.dataset.decChoice ? '' : c.dataset.decChoice; syncForm(); return; }
    if (t.closest('[data-dec-send]')) {
      var cur = find(CUR), body = {choice: DRAFT.choice, text: DRAFT.text, also_session: !!DRAFT.also};
      var rv = cur && cur.mail && hasMail() ? global.PanelMail.review() : null;
      if (rv && rv.mail === cur.mail && rv.comments.length) body.review = rv;   // 段落評論跟決策一起送
      post(CUR, 'answer', body);
      return;
    }
    if (t.closest('[data-dec-withdraw]')) {
      var d = find(CUR);
      if (!d) return;
      var toSession = ((d.answer || {}).delivered || []).some(function (x) { return x.to === 'session' && x.ok; });
      var ok = await global.PanelConfirm.ask({title: '撤回', confirmLabel: '撤回', danger: true,
        body: d.status === 'answered'
          ? '已送出的回覆收不回來；撤回會再送一則「先不要照那個回覆執行」的通知給 orchestrator'
            + (toSession ? '與來源 session。' : '。')
          : '這一則會標成已撤回，並通知 orchestrator 不要再等答案。'});
      if (ok) post(CUR, 'withdraw', {reason: ''});
    }
  }

  function onInput(e) {
    if (e.target.id === 'dec-text') { DRAFT.text = e.target.value; syncForm(); }
    if (e.target.id === 'dec-also') { DRAFT.also = e.target.checked; syncForm(); }
  }

  function onJump(e) {
    var j = e.target.closest('[data-dec-jump]');
    if (!j) return;
    if (typeof global.setView === 'function') global.setView('decisions');
    select(j.dataset.decJump);
  }

  function init(opts) {
    TOKEN = (opts && opts.token) || '';
    var style = document.createElement('style');
    style.textContent = CSS;
    document.head.appendChild(style);
    var host = $('dec-view');
    if (host) {
      host.innerHTML = '<div class="dec-list" id="dec-list"></div><div class="dec-read" id="dec-read" aria-live="polite"></div>';
      host.addEventListener('click', onClick);
      host.addEventListener('input', onInput);
      host.addEventListener('change', onInput);
    }
    var chips = $('decision-list');
    if (chips) chips.addEventListener('click', onJump);
    render(true);
    load();
    timer = setInterval(load, POLL_MS);
  }

  /* panel.html 每次拿到 /api/state 就餵一次：只拿 id 與名字，不讀別的欄位。 */
  function names(snapshot) {
    var next = {};
    ((snapshot && snapshot.cats) || []).forEach(function (k) { if (k && k.id) next[k.id] = String(k.name || ''); });
    NAMES = next;
    render(false);
  }

  global.PanelDecisions = {init: init, names: names, reload: load, select: select,
    count: function () { return openItems().length; },
    selectMail: function (mid) { if (MAIL_RE.test(String(mid || ''))) { var d = DATA.find(function (x) { return x.mail === mid; }); select(d ? d.id : mid); } }};
})(window);
