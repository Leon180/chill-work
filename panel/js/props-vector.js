/* 擺設的內建向量美術。
 *
 * 跟角色一樣：擺設可以用圖檔（`art:{image:'tower.png'}`），
 * 這裡是給「不想準備圖」的人用的內建款，也是圖檔載不到時的退路。
 *
 * 擺設的 manifest 只寫「擺在哪、長什麼樣、叫什麼名字」，
 * **不宣告它提供什麼互動**——那是 relations 的事（見 stage.js）。
 */
(function (global) {
  'use strict';

  var REGISTRY = {};
  function register(id, fn) { REGISTRY[id] = fn; }
  function get(id) { return REGISTRY[id] || null; }

  /* 沙發＝「你」。沙發在正中央不是裝飾——「離你多近」是這個畫面的主要訊號，
   * 必須有一個明確的「你」當原點。
   * 貓有了毛色、表情、手腳之後，畫面正中央的主角反而是最草的一個，
   * 所以補上坐姿的身體、放在鍵盤上的手、耳朵、腮紅、以及一杯咖啡。
   * 打字的手指動畫（class="keys"）併進來了，原本是外面一個獨立的絕對定位 div。 */
  register('sofa', function () {
    return '<svg width="190" height="112" viewBox="0 0 190 112">'
      + '<rect x="14" y="30" width="162" height="34" rx="12" fill="#8a5c43" stroke="#3b2f2a" stroke-width="3"/>'
      + '<rect x="18" y="52" width="154" height="42" rx="10" fill="#9c6b4f" stroke="#3b2f2a" stroke-width="3"/>'
      + '<rect x="6" y="40" width="26" height="54" rx="9" fill="#8a5c43" stroke="#3b2f2a" stroke-width="3"/>'
      + '<rect x="158" y="40" width="26" height="54" rx="9" fill="#8a5c43" stroke="#3b2f2a" stroke-width="3"/>'
      + '<path d="M76 62 q19 -12 38 0 v18 h-38 Z" fill="#6f8fa8" stroke="#3b2f2a" stroke-width="3" stroke-linejoin="round"/>'
      + '<circle cx="95" cy="36" r="17" fill="#ffd9b8" stroke="#3b2f2a" stroke-width="3"/>'
      + '<path d="M78 32 q4 -16 17 -16 q13 0 17 16 q-8 -7 -17 -7 q-9 0 -17 7Z" fill="#4a3b30" stroke="#3b2f2a" stroke-width="2.5" stroke-linejoin="round"/>'
      + '<circle cx="89" cy="37" r="2.1" fill="#3b2f2a"/><circle cx="101" cy="37" r="2.1" fill="#3b2f2a"/>'
      + '<path d="M92 43 q3 2.5 6 0" stroke="#3b2f2a" stroke-width="2.2" fill="none" stroke-linecap="round"/>'
      + '<circle cx="83" cy="41" r="2.6" fill="#ffb3ac" opacity=".8"/>'
      + '<circle cx="107" cy="41" r="2.6" fill="#ffb3ac" opacity=".8"/>'
      + '<rect x="72" y="66" width="46" height="24" rx="4" fill="#dfe6ea" stroke="#3b2f2a" stroke-width="3"/>'
      + '<rect x="76" y="70" width="38" height="14" rx="2" fill="#8fb8c9"/>'
      + '<circle cx="74" cy="82" r="5" fill="#ffd9b8" stroke="#3b2f2a" stroke-width="2.6"/>'
      + '<circle cx="116" cy="82" r="5" fill="#ffd9b8" stroke="#3b2f2a" stroke-width="2.6"/>'
      + '<g class="keys"><rect x="79" y="58" width="6" height="3" rx="1" fill="#3b2f2a"/>'
      + '<rect x="90" y="58" width="6" height="3" rx="1" fill="#3b2f2a"/>'
      + '<rect x="101" y="58" width="6" height="3" rx="1" fill="#3b2f2a"/></g>'
      + '<rect x="136" y="72" width="16" height="16" rx="3" fill="#fffaf0" stroke="#3b2f2a" stroke-width="2.6"/>'
      + '<path d="M152 76 q7 4 0 8" stroke="#3b2f2a" stroke-width="2.6" fill="none"/>'
      + '<rect x="139" y="75" width="10" height="4" rx="1.5" fill="#7a4a2b"/></svg>';
  });

  register('bowl', function (art) {
    var c = (art && art.color) || '#7fb7d8';
    return '<svg width="44" height="30" viewBox="0 0 44 30">'
      + '<ellipse cx="22" cy="20" rx="17" ry="8" fill="' + c + '" stroke="#3b2f2a" stroke-width="3"/>'
      + '<ellipse cx="22" cy="16" rx="13" ry="5" fill="#fff" opacity=".55"/></svg>';
  });

  register('bed', function () {
    return '<svg width="60" height="34" viewBox="0 0 60 34">'
      + '<ellipse cx="30" cy="22" rx="26" ry="11" fill="#e3c7a0" stroke="#3b2f2a" stroke-width="3"/>'
      + '<ellipse cx="30" cy="19" rx="19" ry="7" fill="#f6e6cd"/></svg>';
  });

  register('tower', function () {
    return '<svg width="54" height="76" viewBox="0 0 54 76">'
      + '<rect x="22" y="26" width="10" height="46" fill="#c9a97f" stroke="#3b2f2a" stroke-width="3"/>'
      + '<ellipse cx="27" cy="24" rx="22" ry="9" fill="#e3c7a0" stroke="#3b2f2a" stroke-width="3"/></svg>';
  });

  /* 抓板。加這一個是為了證明「加設施不用改任何 js」——
   * 它的美術在這裡，位置在 props.json，提供什麼互動在 relations.json，
   * 三個地方都是資料。 */
  register('scratcher', function () {
    return '<svg width="40" height="52" viewBox="0 0 40 52">'
      + '<rect x="9" y="8" width="22" height="40" rx="4" fill="#d9b98c" stroke="#3b2f2a" stroke-width="3"/>'
      + '<path d="M13 14 v28 M20 14 v28 M27 14 v28" stroke="#b8935f" stroke-width="2"/>'
      + '<rect x="5" y="44" width="30" height="6" rx="3" fill="#a97f52" stroke="#3b2f2a" stroke-width="2.6"/></svg>';
  });

  /* 下面三個是為了填右半邊那片空木地板加的。
   * 只有「想用內建向量美術」才需要動到這個檔——自備圖檔的話
   * 加一個擺設是純資料（見 worlds/props/cafe/box.svg 那一筆）。
   * 三個都不宣告自己提供什麼互動，那仍然是 relations 的事。 */

  /* 玩具球。刻意畫得小：它要跟旁邊的貓跳台、抓板在同一區共存，
   * 大一點就會變成那一角的主角，而它其實只是個小玩具。 */
  register('ball', function (art) {
    var c = (art && art.color) || '#e2735f';
    return '<svg width="36" height="36" viewBox="0 0 36 36">'
      + '<circle cx="18" cy="20" r="13" fill="' + c + '" stroke="#3b2f2a" stroke-width="3"/>'
      + '<path d="M6 16 q12 6 24 0 M8 25 q10 5 20 0" stroke="#fff" stroke-width="2.2"'
      + ' fill="none" opacity=".7" stroke-linecap="round"/>'
      + '<path d="M18 7 q5 6 0 13" stroke="#fff" stroke-width="2.2" fill="none"'
      + ' opacity=".7" stroke-linecap="round"/></svg>';
  });

  /* 咖啡機。**這個擺設在 relations 裡沒有 propGives**——它是純裝飾，
   * 沒有任何貓會去用它。刻意的：一間咖啡廳沒有咖啡機說不過去，
   * 但「貓在操作咖啡機」是假訊號。裝飾與家具的差別要看得出來是刻意的，
   * 所以這件事同時寫在這裡、props.json、與報告裡三個地方。 */
  register('coffee', function () {
    return '<svg width="64" height="74" viewBox="0 0 64 74">'
      + '<rect x="6" y="46" width="52" height="24" rx="4" fill="#8a5c43" stroke="#3b2f2a" stroke-width="3"/>'
      + '<rect x="10" y="10" width="44" height="38" rx="5" fill="#cfd6da" stroke="#3b2f2a" stroke-width="3"/>'
      + '<rect x="16" y="16" width="32" height="12" rx="2.5" fill="#6f8fa8" stroke="#3b2f2a" stroke-width="2.4"/>'
      + '<circle cx="21" cy="35" r="3.2" fill="#e2735f" stroke="#3b2f2a" stroke-width="2"/>'
      + '<circle cx="31" cy="35" r="3.2" fill="#f2c14e" stroke="#3b2f2a" stroke-width="2"/>'
      + '<path d="M42 32 v7 h8 v-7" fill="none" stroke="#3b2f2a" stroke-width="2.6" stroke-linecap="round"/>'
      + '<rect x="42" y="41" width="9" height="5" rx="2" fill="#fffaf0" stroke="#3b2f2a" stroke-width="2.2"/>'
      + '</svg>';
  });

  /* 窗台。房間沒有畫牆，所以窗戶要自己把「這裡是牆邊」講出來：
   * 深色窗框 + 窗台板 + 一塊落在地上的光。沒有那塊光的話，
   * 它看起來就只是一塊立在地板中間的板子。 */
  register('window', function () {
    return '<svg width="74" height="96" viewBox="0 0 74 96">'
      + '<path d="M8 62 L2 92 h70 l-6 -30 Z" fill="#fff2c9" opacity=".75"/>'
      + '<rect x="8" y="6" width="58" height="56" rx="4" fill="#bfe0ee" stroke="#3b2f2a" stroke-width="3"/>'
      + '<circle cx="52" cy="20" r="7" fill="#fff6d8" opacity=".9"/>'
      + '<path d="M14 48 q10 -10 20 0 q10 -9 18 0 v10 h-38 Z" fill="#cfe9d8" opacity=".8"/>'
      + '<path d="M37 6 v56 M8 34 h58" stroke="#3b2f2a" stroke-width="3"/>'
      + '<rect x="2" y="60" width="70" height="9" rx="3" fill="#d9b58a" stroke="#3b2f2a" stroke-width="3"/>'
      + '</svg>';
  });

  // Reuse the established furniture silhouettes with the theme's shared palette.
  var neoColors = {
    '#3b2f2a':'#171917','#4a3b30':'#171917','#8a5c43':'#171917','#9c6b4f':'#ff907e',
    '#6f8fa8':'#d4f547','#dfe6ea':'#fff','#8fb8c9':'#a9d9ef','#fffaf0':'#fff',
    '#e3c7a0':'#d4f547','#f6e6cd':'#fff','#c9a97f':'#171917','#d9b98c':'#d4f547',
    '#b8935f':'#171917','#a97f52':'#171917','#bfe0ee':'#a9d9ef','#d9b58a':'#171917',
    '#cfe9d8':'#d4f547','#fff2c9':'#ffffff','#e2735f':'#ff907e'
  };
  ['sofa','bowl','bed','tower','scratcher','ball','window','coffee'].forEach(function(id) {
    register('neo-' + id, function(art) {
      var doc = new DOMParser().parseFromString(get(id)(art), 'image/svg+xml');
      doc.querySelectorAll('*').forEach(function(el) {
        ['fill','stroke'].forEach(function(attr) {
          var color = el.getAttribute(attr);
          if (neoColors[color]) el.setAttribute(attr, neoColors[color]);
        });
        if (el.localName === 'rect' && el.hasAttribute('rx'))
          el.setAttribute('rx', Math.min(Number(el.getAttribute('rx')), 4));
      });
      return new XMLSerializer().serializeToString(doc.documentElement);
    });
  });
  function pocketSvg(w, h, content) {
    return '<svg width="'+w+'" height="'+h+'" viewBox="0 0 '+w+' '+h+'">'
      + '<g stroke="#8c7980" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'+content+'</g></svg>';
  }
  register('pocket-sofa', function() {
    return pocketSvg(190,120,
      '<rect x="16" y="35" width="158" height="68" rx="28" fill="#efcbd5"/>'
      + '<rect x="29" y="64" width="132" height="38" rx="18" fill="#f8e3e8"/>'
      + '<path d="M30 104 V112 M160 104 V112" fill="none" stroke="#ba9b94" stroke-width="6"/>'
      + '<rect x="9" y="55" width="25" height="47" rx="12" fill="#f0d1db"/>'
      + '<rect x="155" y="55" width="25" height="47" rx="12" fill="#f0d1db"/>'
      + '<path d="M73 56 Q95 43 117 56 L120 93 H70Z" fill="#cbdedc"/>'
      + '<circle cx="95" cy="37" r="20" fill="#fff0e4"/>'
      + '<path d="M76 33 Q75 13 95 15 Q116 14 115 34 Q102 21 86 30Z" fill="#8a7775"/>'
      + '<path d="M86 38 H87 M103 38 H104 M91 46 Q95 49 99 46" fill="none" stroke="#69575e" stroke-width="2"/>'
      + '<ellipse cx="81" cy="44" rx="4" ry="2" fill="#ecb9c3" stroke="none"/>'
      + '<ellipse cx="109" cy="44" rx="4" ry="2" fill="#ecb9c3" stroke="none"/>'
      + '<rect x="68" y="66" width="54" height="32" rx="5" fill="#d8e5f0"/>'
      + '<path d="M91 80 Q95 73 99 80 Q102 84 95 88 Q88 84 91 80" fill="#fff" stroke="none"/>'
      + '<ellipse cx="67" cy="87" rx="6" ry="5" fill="#fff0e4"/><ellipse cx="123" cy="87" rx="6" ry="5" fill="#fff0e4"/>'
      + '<path d="M138 80 H151 V91 Q144 99 138 91Z M151 83 Q159 85 151 90" fill="#fff9f3"/>');
  });
  register('pocket-bowl', function(art) {
    return pocketSvg(48,34,'<path d="M5 15 Q24 10 43 15 Q41 30 24 29 Q7 30 5 15Z" fill="'+(art.color||'#cfe2ef')+'"/>'
      + '<ellipse cx="24" cy="15" rx="19" ry="5" fill="#fffaf6"/>'
      + '<path d="M18 22 Q24 26 30 22" fill="none" stroke="#fff" stroke-width="2"/>');
  });
  register('pocket-bed', function() {
    return pocketSvg(66,42,'<ellipse cx="33" cy="27" rx="29" ry="12" fill="#d9e7dc"/>'
      + '<ellipse cx="33" cy="23" rx="22" ry="9" fill="#fff9ef"/>'
      + '<path d="M12 27 Q14 5 28 14 Q37 1 48 15 Q59 13 56 27" fill="#e7eee3"/>');
  });
  register('pocket-tower', function() {
    return pocketSvg(60,82,'<rect x="24" y="19" width="12" height="55" rx="5" fill="#eedcce"/>'
      + '<ellipse cx="30" cy="73" rx="26" ry="6" fill="#cfdfe9"/>'
      + '<rect x="5" y="15" width="50" height="13" rx="6" fill="#e9ccd7"/>'
      + '<path d="M11 15 Q12 4 20 8 M40 8 Q49 3 50 15" fill="none"/>');
  });
  register('pocket-scratcher', function() {
    return pocketSvg(42,58,'<rect x="11" y="7" width="21" height="42" rx="9" fill="#ecddd2"/>'
      + '<path d="M15 16 H28 M15 22 H28 M15 28 H28 M15 34 H28 M15 40 H28" stroke="#cebab0" fill="none"/>'
      + '<rect x="5" y="48" width="33" height="6" rx="3" fill="#d7e3dc"/>');
  });
  register('pocket-plant', function() {
    return pocketSvg(52,64,'<path d="M26 42 V14" fill="none" stroke="#91aa97"/>'
      + '<path d="M26 27 Q7 28 7 11 Q24 9 26 27Z" fill="#c2d9bd" stroke="#91aa97"/>'
      + '<path d="M26 35 Q44 34 45 17 Q27 17 26 35Z" fill="#d2e2c7" stroke="#91aa97"/>'
      + '<path d="M13 40 H39 L35 59 H17Z" fill="#eed4c9"/>'
      + '<rect x="10" y="37" width="32" height="7" rx="3" fill="#f6e1d7"/>');
  });
  register('pocket-box', function() {
    return pocketSvg(65,55,'<path d="M10 20 L3 9 H20 L25 20 M42 20 L47 9 H62 L55 20" fill="#ede3d6"/>'
      + '<rect x="9" y="19" width="47" height="31" rx="4" fill="#f5e9d8"/>'
      + '<path d="M29 20 H38 V49 H29Z" fill="#e9d8c4" stroke="none"/>'
      + '<path d="M15 31 H22 M15 37 H20" stroke="#c4ac9f"/>');
  });
  register('pocket-counter', function() {
    return pocketSvg(72,60,'<rect x="7" y="31" width="58" height="25" rx="5" fill="#d9e5ef"/>'
      + '<rect x="3" y="26" width="66" height="9" rx="4" fill="#ecded3"/>'
      + '<rect x="12" y="13" width="29" height="14" rx="2" fill="#fffdf8"/>'
      + '<path d="M14 15 L26 22 L39 15" fill="none" stroke="#c3a4b3"/>'
      + '<path d="M48 26 Q48 7 64 26Z" fill="#f5e3a7"/><path d="M47 27 H66 M56 16 V13" fill="none"/>');
  });
  register('pocket-ball', function() {
    return pocketSvg(40,40,'<circle cx="20" cy="21" r="15" fill="#efc3d1"/>'
      + '<path d="M20 6 V21 H35 A15 15 0 0 0 20 6Z" fill="#c2dcea" stroke="none"/>'
      + '<path d="M20 21 V36 A15 15 0 0 0 35 21Z" fill="#ece0ad" stroke="none"/>'
      + '<circle cx="20" cy="21" r="15" fill="none"/><path d="M11 13 L14 10" stroke="#fff" stroke-width="3"/>');
  });
  register('pocket-window', function() {
    return pocketSvg(80,94,'<rect x="10" y="5" width="60" height="65" rx="14" fill="#e4f1f6" stroke="#a5b6c0"/>'
      + '<path d="M17 25 Q23 16 29 24 Q40 16 43 28 H17Z" fill="#fff" stroke="none"/>'
      + '<path d="M42 49 Q48 40 53 46 Q64 41 66 54 H42Z" fill="#fff" stroke="none"/>'
      + '<path d="M40 5 V70 M10 39 H70" stroke="#a5b6c0"/>'
      + '<rect x="5" y="69" width="70" height="9" rx="4" fill="#e5d9d3"/>'
      + '<path d="M6 8 Q14 32 5 51 M74 8 Q66 32 75 51" fill="none" stroke="#e9c5d4" stroke-width="8"/>');
  });
  register('pocket-coffee', function() {
    return pocketSvg(58,64,'<rect x="8" y="5" width="42" height="53" rx="9" fill="#e5e1ee"/>'
      + '<rect x="15" y="12" width="27" height="13" rx="4" fill="#fcf8ef"/>'
      + '<circle cx="19" cy="32" r="3" fill="#c7dbc8"/><path d="M32 31 V38" fill="none"/>'
      + '<path d="M24 41 H38 V49 Q31 55 24 49Z M38 43 Q45 44 38 48" fill="#fffaf6"/>'
      + '<path d="M15 55 H44" fill="none"/>');
  });
  global.PropArt = { register: register, get: get };
})(window);
