/* 嵌入式終端的純邏輯（不碰 DOM、不碰 xterm），所以 tests/term-proto.cjs 能直接跑。
 *
 * 兩件事：
 *  1. 串流解析：伺服器用 SSE 格式（event:/data:/空行）回輸出，但我們用 fetch 讀，
 *     不用 EventSource——**EventSource 設不了自訂 header**，那 token 就只能放網址，
 *     而網址會進歷史紀錄與記錄檔。
 *  2. 輸入佇列：**同一時間只有一個輸入請求在路上**，其餘累積起來下一趟一起送。
 *     每個請求帶遞增的 seq，伺服器只收「上一個 +1」。按鍵順序錯了就是錯的指令，
 *     所以不是「盡量排好」，是亂序就拒絕、而前端從源頭就不讓它亂。
 */
(function (root) {
  'use strict';

  // 一次請求最多幾個字元。UTF-8 一字最多 4 bytes，4000×4 < 伺服器的 16384 上限。
  var MAX_CHARS = 4000;

  function createSseParser(onEvent) {
    var buf = '';
    return function feed(text) {
      buf += text;
      var cut;
      while ((cut = buf.indexOf('\n\n')) !== -1) {
        var block = buf.slice(0, cut);
        buf = buf.slice(cut + 2);
        var name = 'message', data = [];
        block.split('\n').forEach(function (line) {
          if (!line || line.charAt(0) === ':') return;          // 心跳／註解
          var i = line.indexOf(':');
          var key = i === -1 ? line : line.slice(0, i);
          var val = i === -1 ? '' : line.slice(i + 1).replace(/^ /, '');
          if (key === 'event') name = val;
          else if (key === 'data') data.push(val);
        });
        if (data.length) onEvent(name, data.join('\n'));
      }
    };
  }

  function b64ToBytes(s) {
    var bin = (typeof atob === 'function') ? atob(s) : Buffer.from(s, 'base64').toString('binary');
    var out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  /* send(seq, text) 回 Promise<{ok, message}>。失敗一次就停：
   * 送出去的那一段可能已經寫進 PTY、也可能沒有，**猜錯的代價是重打一次按鍵**
   * （例如核可被送了兩次），所以不重試，交給人決定。 */
  function createInputQueue(send, onFail) {
    var pending = '', inflight = false, seq = 0, broken = false;
    function pump() {
      if (inflight || broken || !pending) return;
      var text = pending.slice(0, MAX_CHARS);
      // 別把 emoji 之類的代理對切成兩半：半個代理對編不成合法 UTF-8
      var last = text.charCodeAt(text.length - 1);
      if (text.length > 1 && last >= 0xD800 && last <= 0xDBFF) text = text.slice(0, -1);
      pending = pending.slice(text.length);
      inflight = true;
      seq += 1;
      Promise.resolve(send(seq, text)).then(function (r) {
        inflight = false;
        if (!r || !r.ok) { broken = true; onFail((r && r.message) || '輸入失敗'); return; }
        pump();
      }, function (err) {
        inflight = false; broken = true; onFail(String(err && err.message || err));
      });
    }
    return {
      push: function (text) { if (!broken) { pending += text; pump(); } },
      state: function () { return {pending: pending.length, inflight: inflight, seq: seq, broken: broken}; }
    };
  }

  root.TermProto = {
    MAX_CHARS: MAX_CHARS,
    createSseParser: createSseParser,
    createInputQueue: createInputQueue,
    b64ToBytes: b64ToBytes
  };
})(typeof window !== 'undefined' ? window : globalThis);
