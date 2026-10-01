/* 第 (a) 層：session 狀態 → 抽象動作。
 *
 * 這一層**不知道角色長什麼樣，也不知道舞台上有什麼**。
 * 沒有 SVG、沒有座標、沒有檔名、沒有 DOM。整個檔案是純函式。
 *
 * 為什麼要單獨一層：原本 render() 裡寫的是 `k.pose==='hand'` 就當成在等你回話，
 * 於是「後端怎麼講」與「畫面怎麼畫」黏在一起——後端多一個狀態，
 * 就要在畫圖的程式碼裡找地方塞。
 */
(function (global) {
  'use strict';

  /* 內建的動作詞彙。**這不是封閉集合**——擺設可以在 relations 裡宣告任何動作名
   * （例如 'scratching'），第 (b) 層認不得就退回預設姿勢。
   * 列在這裡的是「程式自己會產生的」那些，方便對照與避免打錯字。 */
  var ACTIONS = {
    // 意圖：只有這七個由 session 狀態直接決定
    ASKING: 'asking',       // 有問題要問你
    BLOCKED: 'blocked',     // 卡權限，要你核可
    SLEEPING: 'sleeping',   // 被停下
    WORKING: 'working',     // 正在跑
    IDLE: 'idle',           // 活著但沒事做（目前後端不會產生，留給未來）
    /* 交件待看：state 是 done、但**還沒有人看過**。刻意不叫 'done'——
     * done 只代表 agent loop 正常結束，不代表做完了（panel.py 的 docstring ③
     * 有實測案例）。這個字要讀成「它不動了，等你看」。 */
    DELIVERED: 'delivered',
    /* 已結案：人按過「標記結案」。這是整個族群裡**唯一由人決定**的一群，
     * 其餘六個都是從 session 狀態算出來的。 */
    ARCHIVED: 'archived',
    // 活動：由第 (c) 層的「牠去用了哪個擺設」決定，不是狀態決定
    DRINKING: 'drinking',
    EATING: 'eating',
    PLAYING: 'playing',
    GROOMING: 'grooming'
  };

  /* 後端 pose → 意圖。後端的 pose 名稱是它自己的詞彙（typing/hand/sign/sleep），
   * **這張對照表是唯一知道那些字串的地方**。後端改字，只改這裡。 */
  var POSE_TO_INTENT = {
    sign: ACTIONS.BLOCKED,
    hand: ACTIONS.ASKING,
    sleep: ACTIONS.SLEEPING,
    typing: ACTIONS.WORKING,
    deliver: ACTIONS.DELIVERED,
    archive: ACTIONS.ARCHIVED
  };

  /* 族群：**「這個場景顯示哪一群」的那個「群」**。後端在每個 row 上直接給
   * `group`（panel.py 的 GROUPS），這裡只列出前端認得的名字，用途是讓
   * scene.json 裡寫錯的族群名在載入時就被抓出來，而不是變成一個空場景。
   *
   * ⚠️ 這**不是** pose，也不是 intent。同一個族群可以有兩種 pose——
   * 被 --wake 喚起中的 session 在 registry 裡是 stopped，但它其實在跑，
   * 後端把它算進 working 這一群、pose 給 typing。族群講的是「跟你的關係」。 */
  var GROUPS = ['working', 'waiting', 'stopped', 'delivered', 'closed'];

  /** session 狀態 → 抽象意圖。純函式。 */
  function actionForSession(session) {
    if (!session) return ACTIONS.IDLE;
    return POSE_TO_INTENT[session.pose] || ACTIONS.IDLE;
  }

  /* 「在等你回話」是**動作的性質**，不是位置的性質。
   * 版面之所以把牠們放到沙發旁，是因為這個判斷為真，不是反過來。 */
  var HUMAN_WAITING = [ACTIONS.ASKING, ACTIONS.BLOCKED];
  function needsHuman(action) { return HUMAN_WAITING.indexOf(action) >= 0; }
  function isResting(action) { return action === ACTIONS.SLEEPING; }

  /* WORKING 是意圖不是最終動作：牠在跑，但畫面上要讓牠「在做某件事」。
   * 做什麼由第 (c) 層決定（牠走去用了哪個擺設）。 */
  function isBusyIntent(action) { return action === ACTIONS.WORKING || action === ACTIONS.IDLE; }

  /* 訊息怎麼送到牠手上，也是狀態衍生的（原本散在 render 附近的 route()）。
   * 放這裡是因為它跟畫面無關，跟「牠現在是什麼狀態」有關。 */
  function deliveryFor(session) {
    return (session && session.pose === 'typing') ? 'tell' : 'wake';
  }

  /* 身分雜湊。位置（第 c 層）與毛色（第 b 層）都必須**跨輪詢穩定**，
   * 否則每 4 秒一次的 render 會讓貓瞬移、換色。兩層都要用，所以放在最底層。 */
  function stableHash(str) {
    var h = 0, s = String(str || '');
    for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return h;
  }

  /* 「交件待看」也在等人，但等的是**看**不是**回話**——送訊息過去不是下一步，
   * 看完按「標記結案」才是。所以它不進 needsHuman（那一群會被排到沙發旁邊、
   * 常駐名牌、加光暈），而是有自己的位置與標記。兩件事都是「等你」，
   * 但你要做的動作不同，混在一起就等於沒有分。 */
  function isDelivered(action) { return action === ACTIONS.DELIVERED; }
  function isArchived(action) { return action === ACTIONS.ARCHIVED; }

  global.Actions = {
    ACTIONS: ACTIONS,
    GROUPS: GROUPS,
    isDelivered: isDelivered,
    isArchived: isArchived,
    actionForSession: actionForSession,
    needsHuman: needsHuman,
    isResting: isResting,
    isBusyIntent: isBusyIntent,
    deliveryFor: deliveryFor,
    stableHash: stableHash
  };
})(window);
