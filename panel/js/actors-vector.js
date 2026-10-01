/* 第 (b) 層的一半：**內建的向量角色**。
 *
 * 為什麼還留著向量角色，明明主要路徑是圖檔：
 *  1. 圖檔角色沒宣告某個動作時要有東西可以退（`fallback: 'vector:…'`），
 *     不然新增一個擺設就開天窗。
 *  2. 毛色。向量角色吃 coat 參數，八隻並排時**一眼分得出誰是誰**；
 *     圖檔角色做不到這件事，只能靠疊項圈（見 appearance.js）。
 *
 * 角色定義的形狀（圖檔角色用同一組欄位，只是 kind 不同）：
 *   { id, label, kind:'vector', size:{w,h}, coats:[{b,e}],
 *     poses:{ <action>:fn(coat)->svg內容, default:fn },
 *     anims:{ <action>:'css class', default:'css class' } }
 */
(function (global) {
  'use strict';

  var REGISTRY = {};
  function register(def) { REGISTRY[def.id] = def; return def; }
  function get(id) { return REGISTRY[id] || null; }
  function list() { return Object.keys(REGISTRY).map(function (k) { return REGISTRY[k]; }); }

  /* 每個動作該配哪個 CSS 動畫。動畫本體定義在 panel.html，
   * 這裡只寫名字——角色挑動畫，不自己實作動畫。 */
  var CAT_ANIMS = {
    asking: 'perk', blocked: 'perk', sleeping: 'sleepy',
    drinking: 'drink', eating: 'eat', playing: 'play', grooming: 'groom',
    scratching: 'scratch',
    'default': 'walk'
  };
  /* 這隻角色**視覺上真的畫得不一樣**的動作（不含只有動畫不同的）。
   * World.indistinctActions() 用它來警告「你新增了一個互動，但看的人分不出來」。
   * 寫得誠實一點比寫得好看重要——列了卻畫得一樣，警告就永遠不會響。 */
  var CLASSIC_DISTINCT = ['asking', 'blocked', 'sleeping'];
  var SOFT_DISTINCT = ['asking', 'blocked', 'sleeping', 'drinking', 'eating', 'playing',
    'grooming', 'sniffing'];
  /* 粗線條狗自己畫得出來的動作。垂耳是它最大的剪影變數，所以耳朵一動就算「看得出來」。 */
  var PUP_DISTINCT = ['asking', 'blocked', 'sleeping', 'drinking', 'eating', 'playing',
    'grooming', 'sniffing'];

  // ---------------------------------------------------------------- classic-cat

  var INK = '#3b2f2a';

  /* 表情分四種。原本只有「睜眼／閉眼」兩種，四隻不同狀態的貓長得一模一樣，
   * 於是狀態完全靠泡泡文字傳達——那正是最容易被忽略的地方。 */
  function classicFace(action, ink) {
    var INK = ink || '#3b2f2a';
    if (action === 'sleeping') {
      return '<path d="M41 46 q4.5 -4.5 9 0 M50 46 q4.5 -4.5 9 0" stroke="' + INK + '" stroke-width="2.6" fill="none" stroke-linecap="round"/>'
        + '<path d="M46 55 q4 3.5 8 0" stroke="' + INK + '" stroke-width="2.4" fill="none" stroke-linecap="round"/>'
        + '<text class="zzz" x="76" y="28" font-size="15">z</text>';
    }
    if (action === 'asking') {
      // 等你回話：眼睛放大、嘴巴張開＝有話要說
      return '<circle cx="43" cy="45" r="3.6" fill="' + INK + '"/><circle cx="57" cy="45" r="3.6" fill="' + INK + '"/>'
        + '<circle cx="44.2" cy="43.8" r="1.2" fill="#fff"/><circle cx="58.2" cy="43.8" r="1.2" fill="#fff"/>'
        + '<ellipse cx="50" cy="55" rx="3.4" ry="2.8" fill="' + INK + '"/>';
    }
    if (action === 'blocked') {
      // 卡權限：眉毛下壓＋嘴巴壓成一條線＝困擾，與「有問題想問」要看得出差別
      return '<path d="M39 40 l7 3 M61 40 l-7 3" stroke="' + INK + '" stroke-width="2.4" stroke-linecap="round"/>'
        + '<circle cx="43" cy="46" r="2.7" fill="' + INK + '"/><circle cx="57" cy="46" r="2.7" fill="' + INK + '"/>'
        + '<path d="M45 56 q5 -2.5 10 0" stroke="' + INK + '" stroke-width="2.4" fill="none" stroke-linecap="round"/>';
    }
    // 其餘（工作中、喝水、吃飯、玩、舔毛）：專注的小點眼＋微笑
    return '<circle cx="43" cy="45" r="2.7" fill="' + INK + '"/><circle cx="57" cy="45" r="2.7" fill="' + INK + '"/>'
      + '<path d="M47 53 q3 3 6 0" stroke="' + INK + '" stroke-width="2.6" fill="none" stroke-linecap="round"/>';
  }

  function classicBody(action, coat) {
    var wag = (action === 'working' || action === 'asking' || action === 'blocked') ? 'tail' : '';
    /* 沒有舉手的分支了。原本 asking 會畫一隻抬起來的手；拿掉之後
     * 「在等你回話」改由 ❓＋放大眼張嘴＋泡泡分色＋perk 動畫＋光暈承擔。 */
    return '<path class="' + wag + '" d="M76 66 q14 -2 10 -16" stroke="' + INK + '" stroke-width="4" fill="none" stroke-linecap="round"/>'
      + '<ellipse cx="50" cy="64" rx="25" ry="20" fill="' + coat.b + '" stroke="' + INK + '" stroke-width="4"/>'
      + '<circle cx="32" cy="72" r="5" fill="' + coat.b + '" stroke="' + INK + '" stroke-width="3.4"/>'
      + '<circle cx="68" cy="72" r="5" fill="' + coat.b + '" stroke="' + INK + '" stroke-width="3.4"/>'
      // 耳朵：圓角三角形＋內耳，比銳角三角形柔和
      + '<path d="M34 44 Q28 28 33 27 Q40 30 45 38 Z" fill="' + coat.b + '" stroke="' + INK + '" stroke-width="4" stroke-linejoin="round"/>'
      + '<path d="M66 44 Q72 28 67 27 Q60 30 55 38 Z" fill="' + coat.b + '" stroke="' + INK + '" stroke-width="4" stroke-linejoin="round"/>'
      + '<path d="M35 40 Q33 33 35.5 32 Q39 34 41.5 38 Z" fill="' + coat.e + '"/>'
      + '<path d="M65 40 Q67 33 64.5 32 Q61 34 58.5 38 Z" fill="' + coat.e + '"/>'
      + '<circle cx="50" cy="46" r="19" fill="' + coat.b + '" stroke="' + INK + '" stroke-width="4"/>'
      + classicFace(action)
      + '<circle cx="36" cy="52" r="3.4" fill="#ffb3ac" opacity=".9"/>'
      + '<circle cx="64" cy="52" r="3.4" fill="#ffb3ac" opacity=".9"/>';
  }

  register({
    id: 'classic-cat',
    label: '原本的貓',
    kind: 'vector',
    size: { w: 66, h: 60 },
    viewBox: '0 0 100 95',
    /* 毛色屬於角色。**這不只是美術，是唯一能一眼分辨誰是誰的東西**——
     * 第一版全部是白貓，8 隻並排時只能靠讀名牌，而名牌只在 hover 時顯示。
     * 第一版六個顏色全是「很淺的米白」，preview_eval 讀 fill 確實各不相同，
     * 但畫面上看起來一模一樣。「資料上不同」不等於「看得出來不同」。 */
    coats: [
      { b: '#ffffff', e: '#ffc9c2' },  // 白
      { b: '#ffd08a', e: '#f0a25c' },  // 薑黃
      { b: '#c3bab2', e: '#a2968c' },  // 灰
      { b: '#ffc2cb', e: '#f2949f' },  // 粉
      { b: '#a9c8d4', e: '#84a8b7' },  // 藍灰
      { b: '#cfe0a8', e: '#adc47e' }   // 抹茶
    ],
    anims: CAT_ANIMS,
    distinct: CLASSIC_DISTINCT,
    poses: { 'default': classicBody }
  });

  // ------------------------------------------------------------------ soft-cat
  /* 「同一種可愛感」的形狀語彙：頭極大、身體極小、四肢短到近乎不存在、
   * 線條細而均勻（1.8，不是粗黑邊）、五官集中在臉的下半部、
   * 眼睛是小圓點、嘴巴是小小的 w、整體偏白偏柔。
   *
   * **刻意不照抄任何特定角色**：不用原作的臉部比例、招牌髮型與耳型；
   * 保留貓耳與尾巴（原作角色沒有）；保留多色毛色（原作是白的）——
   * 而毛色是這個面板唯一「一眼分得出誰是誰」的欄位，不能為了像而放棄。 */

  var SOFT_INK = '#7d6c62';   // 細線用暖灰褐，不是黑
  var SW = 1.8;               // 線寬統一

  function softEyes(r, cy) {
    return '<circle cx="41" cy="' + cy + '" r="' + r + '" fill="' + SOFT_INK + '"/>'
      + '<circle cx="59" cy="' + cy + '" r="' + r + '" fill="' + SOFT_INK + '"/>';
  }
  // 小小的 w 嘴。五官集中在臉的下半部，所以 y 壓到 60 附近。
  function softMouthW(y) {
    return '<path d="M45 ' + y + ' q2.6 3 5 0 q2.4 3 5 0" stroke="' + SOFT_INK
      + '" stroke-width="' + SW + '" fill="none" stroke-linecap="round" stroke-linejoin="round"/>';
  }

  function softFace(action) {
    if (action === 'sleeping') {
      return '<path d="M37 54 q4 -4 8 0 M55 54 q4 -4 8 0" stroke="' + SOFT_INK
        + '" stroke-width="' + SW + '" fill="none" stroke-linecap="round"/>'
        + softMouthW(61)
        + '<text class="zzz" x="78" y="24" font-size="13" fill="' + SOFT_INK + '">z</text>';
    }
    if (action === 'asking') {
      // 有話要說：點眼略大＋圓圓的小張嘴。沒有舉手。
      return softEyes(3.4, 53)
        + '<ellipse cx="50" cy="62" rx="2.8" ry="3.2" fill="' + SOFT_INK + '"/>';
    }
    if (action === 'blocked') {
      // 困擾：眉毛下壓＋嘴壓成一條線。與「有問題想問」要看得出差別。
      return '<path d="M36 46 l6 2.4 M64 46 l-6 2.4" stroke="' + SOFT_INK
        + '" stroke-width="' + SW + '" stroke-linecap="round"/>'
        + softEyes(2.6, 54)
        + '<path d="M44 62 h12" stroke="' + SOFT_INK + '" stroke-width="' + SW + '" stroke-linecap="round"/>';
    }
    if (action === 'drinking' || action === 'eating') {
      return '<path d="M37 53 q4 3.5 8 0 M55 53 q4 3.5 8 0" stroke="' + SOFT_INK
        + '" stroke-width="' + SW + '" fill="none" stroke-linecap="round"/>'
        + '<ellipse cx="50" cy="61" rx="3.2" ry="2.6" fill="' + SOFT_INK + '"/>';
    }
    if (action === 'playing') {
      return softEyes(2.8, 52)
        + '<path d="M44 60 q6 5.5 12 0 z" fill="' + SOFT_INK + '" opacity=".85"/>';
    }
    if (action === 'sniffing') {
      /* 湊近聞。第一版沒有這個分支，房間截圖裡兩隻 sniffing 跟工作中的貓長得一模一樣
       * ——而 World.indistinctActions() 也確實在對照表底下把 sniffing 報出來了。
       * 光靠「瞇眼」不夠：在真實尺寸下瞇眼跟點眼只差幾個像素。
       * 所以照 sleeping 的 z 那一招，在臉外面加一個小記號（三顆氣味點）。 */
      return '<path d="M37 52 q4 3.5 8 0 M55 52 q4 3.5 8 0" stroke="' + SOFT_INK
        + '" stroke-width="' + SW + '" fill="none" stroke-linecap="round"/>'
        + '<ellipse cx="50" cy="60" rx="2.6" ry="2" fill="' + SOFT_INK + '"/>'
        + '<circle cx="73" cy="62" r="2.2" fill="' + SOFT_INK + '" opacity=".55"/>'
        + '<circle cx="80" cy="58" r="1.6" fill="' + SOFT_INK + '" opacity=".4"/>'
        + '<circle cx="86" cy="55" r="1.1" fill="' + SOFT_INK + '" opacity=".28"/>';
    }
    if (action === 'grooming') {
      // 舔毛：點眼＋伸出來的小舌頭。原本只有 groom 動畫在動，靜態截圖裡分不出來。
      return softEyes(2.8, 53)
        + '<path d="M45 60 q2.6 3 5 0 q2.4 3 5 0" stroke="' + SOFT_INK
        + '" stroke-width="' + SW + '" fill="none" stroke-linecap="round" stroke-linejoin="round"/>'
        + '<path d="M47.5 62 q2.5 5 5 0 z" fill="#f08c9a"/>';
    }
    return softEyes(2.8, 53) + softMouthW(61);
  }

  function softBody(action, coat) {
    var wag = (action === 'working' || action === 'asking' || action === 'blocked') ? 'tail' : '';
    return ''
      /* 尾巴：細細一條，跟線寬一致。
         transform-origin 要就地覆寫——全域的 .tail 是 8px 8px（照 classic-cat 的
         尾巴根部訂的），套到這隻身上尾巴會繞著頭頂轉。 */
      + '<path class="' + wag + '" style="transform-origin:78px 80px" '
      + 'd="M78 80 q13 -1 10 -13" stroke="' + SOFT_INK
      + '" stroke-width="' + SW + '" fill="none" stroke-linecap="round"/>'
      // 身體極小：只露出一小塊在大頭下面
      + '<ellipse cx="50" cy="80" rx="16" ry="12" fill="' + coat.b + '" stroke="' + SOFT_INK
      + '" stroke-width="' + SW + '"/>'
      /* 胸前圍兜，用強調色 coat.e。
       * 加這一塊的理由不是好看：第一版全身只有 coat.b 一個顏色在說話，
       * coat.e 只用在兩個被腮紅蓋掉一半的小內耳上——**截圖上等於沒畫**。
       * 而 coat.e 是身分色的另一半。圍兜在頭底下那條唯一露得出身體的縫裡，
       * 是這個「頭極大身體極小」的比例下，唯一放得下第二個顏色的地方。 */
      + '<ellipse cx="50" cy="77" rx="9.5" ry="7.5" fill="' + coat.e + '" stroke="' + SOFT_INK
      + '" stroke-width="' + SW + '"/>'
      // 四肢短到近乎不存在：兩個小圓當手、兩個小橢圓當腳
      + '<circle cx="33" cy="80" r="4.2" fill="' + coat.b + '" stroke="' + SOFT_INK + '" stroke-width="' + SW + '"/>'
      + '<circle cx="67" cy="80" r="4.2" fill="' + coat.b + '" stroke="' + SOFT_INK + '" stroke-width="' + SW + '"/>'
      + '<ellipse cx="42" cy="90" rx="5.4" ry="3.6" fill="' + coat.b + '" stroke="' + SOFT_INK + '" stroke-width="' + SW + '"/>'
      + '<ellipse cx="58" cy="90" rx="5.4" ry="3.6" fill="' + coat.b + '" stroke="' + SOFT_INK + '" stroke-width="' + SW + '"/>'
      // 耳朵：圓圓的小突起，不是銳角三角形
      + '<path d="M30 30 q-3 -13 6 -12 q4 3 6 9 Z" fill="' + coat.b + '" stroke="' + SOFT_INK
      + '" stroke-width="' + SW + '" stroke-linejoin="round"/>'
      + '<path d="M70 30 q3 -13 -6 -12 q-4 3 -6 9 Z" fill="' + coat.b + '" stroke="' + SOFT_INK
      + '" stroke-width="' + SW + '" stroke-linejoin="round"/>'
      /* 內耳放大一號。原本的三角形小到只有幾個像素，而它用的是強調色——
       * 縮圖下看不到的顏色不算顏色。 */
      + '<path d="M31.6 28 q-2 -9.5 5 -9 q3 2.4 4.4 6.8 Z" fill="' + coat.e + '"/>'
      + '<path d="M68.4 28 q2 -9.5 -5 -9 q-3 2.4 -4.4 6.8 Z" fill="' + coat.e + '"/>'
      // 頭極大
      + '<circle cx="50" cy="44" r="27" fill="' + coat.b + '" stroke="' + SOFT_INK + '" stroke-width="' + SW + '"/>'
      + softFace(action)
      // 腮紅：淡，跟細線一起維持「偏白偏柔」
      + '<ellipse cx="31" cy="57" rx="4.6" ry="3" fill="#ffb9b0" opacity=".55"/>'
      + '<ellipse cx="69" cy="57" rx="4.6" ry="3" fill="#ffb9b0" opacity=".55"/>';
  }

  register({
    id: 'soft-cat',
    label: '軟軟貓（頭大身小）',
    kind: 'vector',
    size: { w: 66, h: 62 },
    viewBox: '0 0 100 98',
    /* 偏白偏柔，但彼此仍有明確色相差距——**柔和不等於分不出來**。
     * 第一版照「偏白」直接調成 #fffdfa / #dcd6d0 / #dcead9 那種淡度，
     * 截圖之後五隻排在一起像同一隻——正是這個 repo 上一輪踩過的
     * 「資料上不同、畫面上一模一樣」。所以彩度往回加，只保留低對比的細線
     * 與淡腮紅來維持柔的感覺。 */
    coats: [
      { b: '#ffffff', e: '#ffc2b8' },  // 白
      { b: '#ffcf8f', e: '#ee9f55' },  // 奶油橘
      { b: '#c8c0b8', e: '#a0958b' },  // 灰
      { b: '#ffbccb', e: '#f28ba0' },  // 粉
      { b: '#a7cade', e: '#77a6bf' },  // 水藍
      { b: '#c2debb', e: '#93bd8a' }   // 抹茶
    ],
    anims: CAT_ANIMS,
    distinct: SOFT_DISTINCT,
    poses: { 'default': softBody }
  });

  // ------------------------------------------------------------------ bold-pup
  /* 第三種畫風，刻意跟 soft-cat 站在對立面：
   *   soft-cat            bold-pup
   *   線寬 1.8 暖灰褐  →  線寬 3.4 深棕黑（粗線條）
   *   立起的尖貓耳     →  垂下來的長狗耳
   *   沒有吻部         →  一整塊吻部，而且吻部用強調色
   *   偏白偏柔低彩度   →  粗黑邊撐得住的高彩度
   * 換句話說它不是「同一隻貓換顏色」——**物種與畫風都不同**，
   * 這正是這一輪要證明的事：這條縫換得掉的不只是配色。
   *
   * 著作權：這是「短腿垂耳狗」這個通用形象，不取材自任何特定作品的角色設計。
   *
   * 「在等你回話」用**垂耳立起來**：耳朵是這隻角色最大的剪影變數，
   * 立起來在縮圖尺寸下一眼就看得到，而且它不是舉手——舉起來的手會蓋掉表情，
   * 那正是這個面板刻意避開的做法（見 classicBody 的註解）。 */

  var PUP_INK = '#43342c';
  var PSW = 3.4;                 // 粗線條：soft-cat 是 1.8

  /* 耳朵三態。垂→立是這隻角色唯一大到能在縮圖辨識的形狀變化，
   * 所以四種狀態裡最重要的那一個（asking）拿去用。 */
  function pupEar(mode, coat) {
    var f = ' fill="' + coat.b + '" stroke="' + PUP_INK + '" stroke-width="' + PSW
      + '" stroke-linejoin="round"';
    if (mode === 'up') {
      /* 豎起來的耳朵是**往外攤平**，不是往上戳。
       * 試過往上戳兩次（第一版 tip 到 y≈5、第二版 y≈16），放大看都是兔子不是狗——
       * 圓頭上兩根朝上的尖角，這個組合的第一印象就是兔。
       * 攤成短而寬的翼形之後，剪影跟垂下來那版差得更多（長條直的 → 短條橫的），
       * 而且還是狗。 */
      return '<path d="M31 26 Q18 20 10 22 Q6 26 13 30 Q22 34 34 36 Z"' + f + '/>'
        + '<path d="M69 26 Q82 20 90 22 Q94 26 87 30 Q78 34 66 36 Z"' + f + '/>'
        // 內耳補一塊強調色：多一個讓 coat.e 露臉的地方
        + '<path d="M31 28 Q21 24 15 25 Q13 27 18 29 Q25 32 32 33 Z" fill="' + coat.e + '"/>'
        + '<path d="M69 28 Q79 24 85 25 Q87 27 82 29 Q75 32 68 33 Z" fill="' + coat.e + '"/>';
    }
    if (mode === 'limp') {   // 洩了氣：起點下移、整片往外攤開
      return '<path d="M33 40 Q17 48 13 63 Q11 72 21 70 Q33 66 36 50 Z"' + f + '/>'
        + '<path d="M67 40 Q83 48 87 63 Q89 72 79 70 Q67 66 64 50 Z"' + f + '/>';
    }
    return '<path d="M31 28 Q15 32 15 48 Q15 68 26 68 Q37 66 36 46 Q35 32 31 28 Z"' + f + '/>'
      + '<path d="M69 28 Q85 32 85 48 Q85 68 74 68 Q63 66 64 46 Q65 32 69 28 Z"' + f + '/>';
  }

  function pupEyes(r, cy) {
    return '<circle cx="41" cy="' + cy + '" r="' + r + '" fill="' + PUP_INK + '"/>'
      + '<circle cx="59" cy="' + cy + '" r="' + r + '" fill="' + PUP_INK + '"/>'
      + '<circle cx="42.3" cy="' + (cy - 1.2) + '" r="' + (r / 3) + '" fill="#fff"/>'
      + '<circle cx="60.3" cy="' + (cy - 1.2) + '" r="' + (r / 3) + '" fill="#fff"/>';
  }
  function pupEyesShut(cy) {
    return '<path d="M36 ' + cy + ' q5 -5 10 0 M54 ' + cy + ' q5 -5 10 0" stroke="' + PUP_INK
      + '" stroke-width="2.8" fill="none" stroke-linecap="round"/>';
  }
  function pupNose() {
    return '<path d="M44.6 47.5 q5.4 -3.4 10.8 0 q-2.4 6.4 -5.4 6.4 q-3 0 -5.4 -6.4 Z" fill="'
      + PUP_INK + '"/>';
  }
  /* 狗的「3」字嘴，不是貓的小 w——同一個位置，不同物種的講法。 */
  function pupSmile() {
    return '<path d="M50 54 v2.5 M50 56.5 q-5.5 5 -10 .5 M50 56.5 q5.5 5 10 .5" stroke="'
      + PUP_INK + '" stroke-width="2.6" fill="none" stroke-linecap="round"/>';
  }
  function pupTongue() {
    return '<path d="M45.5 58.5 q4.5 9 9 0 Z" fill="#ef8a94" stroke="' + PUP_INK
      + '" stroke-width="2" stroke-linejoin="round"/>';
  }

  function pupFace(action, coat) {
    var muzzle = '<ellipse cx="50" cy="55" rx="14.5" ry="10.5" fill="' + coat.e
      + '" stroke="' + PUP_INK + '" stroke-width="' + PSW + '"/>';
    if (action === 'sleeping') {
      return muzzle + pupEyesShut(38) + pupNose()
        + '<path d="M42 58 q8 4 16 0" stroke="' + PUP_INK
        + '" stroke-width="2.6" fill="none" stroke-linecap="round"/>'
        + '<text class="zzz" x="80" y="22" font-size="15" fill="' + PUP_INK + '">z</text>';
    }
    if (action === 'asking') {
      // 耳朵已經立起來了，表情就負責「有話要說」：放大的眼＋張開的圓嘴。
      return muzzle + pupEyes(4.4, 37) + pupNose()
        + '<ellipse cx="50" cy="59" rx="4" ry="4.6" fill="' + PUP_INK + '"/>';
    }
    if (action === 'blocked') {
      // 卡住：眉壓下來＋嘴抿成一條線。與 asking 的差別要在剪影（耳朵）之外也成立。
      return muzzle
        + '<path d="M34 29 l8.5 4.5 M66 29 l-8.5 4.5" stroke="' + PUP_INK
        + '" stroke-width="3" stroke-linecap="round"/>'
        + pupEyes(3, 39) + pupNose()
        + '<path d="M42 59 h16" stroke="' + PUP_INK
        + '" stroke-width="2.8" stroke-linecap="round"/>';
    }
    if (action === 'drinking' || action === 'eating') {
      return muzzle + pupEyesShut(38) + pupNose() + pupTongue();
    }
    if (action === 'playing') {
      return muzzle + pupEyes(3.4, 37) + pupNose() + pupSmile() + pupTongue();
    }
    if (action === 'grooming') {
      return muzzle + pupEyes(3.2, 38) + pupNose()
        + '<path d="M50 54 v2.5 M50 56.5 q-5.5 5 -10 .5" stroke="' + PUP_INK
        + '" stroke-width="2.6" fill="none" stroke-linecap="round"/>'
        + '<path d="M56 57 q7 3 5 8 Z" fill="#ef8a94" stroke="' + PUP_INK
        + '" stroke-width="2" stroke-linejoin="round"/>';
    }
    if (action === 'sniffing') {
      /* 狗最該會的一件事。氣味點跟 soft-cat 用同一招——
       * 在臉外面加一個小記號，因為瞇眼在縮圖下跟點眼分不出來。 */
      return muzzle + pupEyesShut(38) + pupNose()
        + '<path d="M42 58 q8 4 16 0" stroke="' + PUP_INK
        + '" stroke-width="2.6" fill="none" stroke-linecap="round"/>'
        + '<circle cx="76" cy="58" r="2.6" fill="' + PUP_INK + '" opacity=".5"/>'
        + '<circle cx="84" cy="53" r="1.9" fill="' + PUP_INK + '" opacity=".35"/>'
        + '<circle cx="90" cy="49" r="1.3" fill="' + PUP_INK + '" opacity=".24"/>';
    }
    // 工作中／發呆：點眼＋「3」字嘴＋吐出來的小舌頭
    return muzzle + pupEyes(3.2, 38) + pupNose() + pupSmile() + pupTongue();
  }

  function pupBody(action, coat) {
    var ear = action === 'asking' ? 'up' : (action === 'blocked' ? 'limp' : 'down');
    var wag = (action === 'working' || action === 'asking' || action === 'playing') ? 'tail' : '';
    var f = ' fill="' + coat.b + '" stroke="' + PUP_INK + '" stroke-width="' + PSW + '"';
    return ''
      /* 尾巴：短而粗，跟輪廓同一個線寬。transform-origin 一定要就地覆寫——
         全域 .tail 是 8px 8px（照 classic-cat 訂的），套上來會繞著頭頂轉。 */
      + '<path class="' + wag + '" style="transform-origin:79px 78px" '
      + 'd="M79 78 q14 0 11 -14" stroke="' + PUP_INK + '" stroke-width="4.6" fill="none"'
      + ' stroke-linecap="round"/>'
      + '<ellipse cx="50" cy="82" rx="19" ry="14"' + f + '/>'
      + '<ellipse cx="36" cy="93" rx="7.5" ry="4.4"' + f + '/>'
      + '<ellipse cx="64" cy="93" rx="7.5" ry="4.4"' + f + '/>'
      + pupEar(ear, coat)
      + '<ellipse cx="50" cy="44" rx="26" ry="23"' + f + '/>'
      + pupFace(action, coat);
  }

  register({
    id: 'bold-pup',
    label: '粗線條狗（垂耳）',
    kind: 'vector',
    size: { w: 66, h: 62 },
    viewBox: '0 0 100 98',
    /* 高彩度。soft-cat 必須偏白偏柔所以彩度受限，而粗黑邊撐得住重顏色——
     * 既然撐得住就用滿，因為毛色是這個面板唯一「一眼分得出誰是誰」的東西。
     * 六個色相刻意拉開（奶油／橘／棕／藍／綠／紫），不是六階同一個色相——
     * 上一輪就是六個「很淺的米白」，資料上不同、畫面上一模一樣。 */
    coats: [
      { b: '#f7e7cd', e: '#fffbf3' },  // 奶油白
      { b: '#e79a3c', e: '#ffdfae' },  // 柴犬橘
      { b: '#8a6249', e: '#e3c6ad' },  // 巧克力棕
      { b: '#6d9ac6', e: '#d3e5f5' },  // 藍
      { b: '#7cab72', e: '#daeed2' },  // 苔綠
      { b: '#a98cc6', e: '#e8dcf5' }   // 藕紫
    ],
    anims: CAT_ANIMS,
    distinct: PUP_DISTINCT,
    poses: { 'default': pupBody }
  });

  function neoBody(action, coat) {
    var low = action === 'eating' || action === 'drinking';
    var art = '<g stroke="#171917" stroke-width="4" stroke-linejoin="round">'
      + '<path d="M72 74 Q95 72 86 48" fill="none" stroke-linecap="round"/>'
      + '<path d="M29 56 Q20 83 32 85 H69 Q79 74 69 56Z" fill="' + coat.b + '"/>'
      + '<path d="M26 38 L24 12 L44 28 M57 28 L77 12 L75 39" fill="' + coat.b + '"/>'
      + '<path d="M28 30 L28 21 L38 29 M64 29 L73 21 L72 32" stroke="none" fill="' + coat.e + '"/>'
      + '<rect x="24" y="29" width="52" height="36" rx="11" fill="' + coat.b + '"/>'
      + '<path d="M29 80 H41 M58 80 H71 M37 66 V77 M64 66 V77" fill="none" stroke-linecap="round"/>'
      + '</g>' + classicFace(action, '#171917');
    if (low) art += '<ellipse cx="50" cy="83" rx="20" ry="7" fill="' + coat.e + '" stroke="#171917" stroke-width="3"/>';
    if (action === 'working') art += '<path d="M32 68 H69 L64 84 H28Z" fill="' + coat.e + '" stroke="#171917" stroke-width="3"/><circle cx="48" cy="75" r="3" fill="#171917"/>';
    return art;
  }
  register({
    id:'neo-cat', label:'粗框工作貓', kind:'vector', size:{w:70,h:66}, viewBox:'0 0 100 95',
    coats:[{b:'#ffffff',e:'#d4f547'},{b:'#ff907e',e:'#ffffff'},{b:'#a9d9ef',e:'#ffffff'},
      {b:'#d4f547',e:'#ffffff'},{b:'#b9bcb4',e:'#ff907e'},{b:'#ffd16c',e:'#ffffff'}],
    anims:CAT_ANIMS, distinct:['asking','blocked','sleeping','working','eating','drinking'],
    poses:{'default':neoBody}
  });
  function pocketBody(action, coat) {
    var resting = action === 'sleeping' || action === 'archived' || action === 'basking';
    var eating = action === 'eating' || action === 'drinking';
    var art = '<g stroke="#615459" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">'
      + '<ellipse cx="37" cy="83" rx="8" ry="5" fill="' + coat.b + '"/>'
      + '<ellipse cx="63" cy="83" rx="8" ry="5" fill="' + coat.b + '"/>'
      + '<path d="M20 53 Q13 42 21 32 Q26 18 43 17 Q41 11 46 12 L49 16 Q54 8 56 17 Q74 17 81 35 Q87 45 80 58 Q86 66 79 72 Q81 80 69 81 Q61 87 50 82 Q38 87 30 81 Q18 83 20 73 Q10 67 20 53Z" fill="' + coat.b + '"/>'
      + '<ellipse cx="31" cy="53" rx="6" ry="4" stroke="none" fill="#f4b4bf"/>'
      + '<ellipse cx="69" cy="53" rx="6" ry="4" stroke="none" fill="#f4b4bf"/>';
    if (resting) {
      art += '<path d="M37 46 Q41 50 45 46 M55 46 Q59 50 63 46" fill="none"/>'
        + '<path d="M46 55 Q50 59 54 55" fill="none"/>';
    } else {
      art += '<ellipse cx="41" cy="45" rx="2.5" ry="3" fill="#51464d" stroke="none"/>'
        + '<ellipse cx="59" cy="45" rx="2.5" ry="3" fill="#51464d" stroke="none"/>';
      if (action === 'blocked') art += '<path d="M36 38 L44 36 M56 36 L64 38 M46 57 Q50 53 54 57" fill="none"/>';
      else if (action === 'asking') art += '<ellipse cx="50" cy="55" rx="3.5" ry="4" fill="#e7a0ac" stroke-width="1.5"/>';
      else if (action === 'playing') art += '<path d="M45 52 Q50 63 55 52Z" fill="#e7a0ac" stroke-width="1.5"/>';
      else art += '<path d="M44 53 Q47 58 50 54 Q53 58 56 53" fill="none" stroke-width="1.6"/>';
    }
    if (action === 'working') {
      art += '<path d="M30 64 H71 L67 81 H33Z" fill="' + coat.e + '"/>'
        + '<path d="M29 82 H72" fill="none"/><path d="M49 71 Q51 68 54 71 Q55 73 51 76 Q46 73 49 71Z" fill="#fff" stroke="none"/>'
        + '<ellipse cx="30" cy="69" rx="5" ry="7" fill="' + coat.b + '"/><ellipse cx="72" cy="69" rx="5" ry="7" fill="' + coat.b + '"/>';
    } else if (eating) {
      art += '<path d="M34 72 Q50 69 67 72 Q64 86 50 84 Q37 84 34 72Z" fill="' + coat.e + '"/>'
        + '<ellipse cx="50" cy="72" rx="16" ry="4" fill="#fff7e7"/><circle cx="48" cy="64" r="8" fill="#ecd4a3" stroke-width="1.5"/>'
        + '<path d="M46 61 L47 62 M51 65 L52 66" stroke-width="1.5"/>'
        + '<ellipse cx="37" cy="64" rx="6" ry="5" fill="' + coat.b + '"/><ellipse cx="61" cy="65" rx="6" ry="5" fill="' + coat.b + '"/>';
    } else if (action === 'delivered') {
      art += '<rect x="33" y="62" width="35" height="22" rx="3" fill="#fff9f4"/>'
        + '<path d="M35 64 L50 74 L66 64" fill="none" stroke="#c39eac" stroke-width="1.5"/>'
        + '<ellipse cx="30" cy="70" rx="6" ry="5" fill="' + coat.b + '"/><ellipse cx="71" cy="70" rx="6" ry="5" fill="' + coat.b + '"/>';
    } else if (action === 'playing') {
      art += '<path d="M21 56 Q5 47 11 41 Q17 39 24 47 M78 55 Q94 47 89 40 Q83 39 77 46" fill="' + coat.b + '"/>';
    } else if (action === 'asking' || action === 'blocked') {
      art += '<ellipse cx="43" cy="68" rx="6" ry="5" fill="' + coat.b + '"/><ellipse cx="56" cy="68" rx="6" ry="5" fill="' + coat.b + '"/>';
    } else {
      art += '<path d="M22 58 Q12 58 17 66 Q21 69 25 66 M78 58 Q88 58 83 66 Q79 69 75 66" fill="' + coat.b + '"/>';
    }
    // A small colored badge keeps identity visible without changing the soft face.
    art += '<circle cx="68" cy="29" r="4" fill="' + coat.e + '" stroke="none"/></g>';
    return art;
  }
  register({
    id:'pocket-chibi', label:'21 / 口袋小夥伴', kind:'vector', size:{w:76,h:72}, viewBox:'0 0 100 95',
    coats:[{b:'#fffdfb',e:'#d9a3b8'},{b:'#fbedef',e:'#ba8ca0'},{b:'#eaf3f8',e:'#88afcc'},
      {b:'#edf4ea',e:'#98b79c'},{b:'#f2ecf8',e:'#b09fc6'},{b:'#fff5dd',e:'#cfb57f'}],
    anims:{default:'pocket-breathe',working:'pocket-breathe',asking:'pocket-shy',blocked:'pocket-shy',
      sleeping:'pocket-sleep',archived:'pocket-sleep',basking:'pocket-sleep',eating:'pocket-nibble',
      drinking:'pocket-nibble',playing:'pocket-bounce',delivered:'pocket-offer',sniffing:'sniff',grooming:'pocket-breathe'},
    distinct:['asking','blocked','sleeping','archived','working','eating','drinking','playing','delivered','basking'],
    poses:{default:pocketBody}
  });
  global.VectorActors = { register: register, get: get, list: list, ANIMS: CAT_ANIMS };
})(window);
