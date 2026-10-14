#!/usr/bin/env node
/* 把面板內建的向量角色匯出成靜態 SVG 檔（PROPOSAL-desktop-pets-v2 §4 的第二項調整）。
 *
 *   node tools/export-svg.cjs --out <目錄>
 *
 * 輸出 <目錄>/<角色 id>/<動作>-<毛色序號>.svg ＋ manifest.json（角色、動作、毛色、檔名）。
 * 為什麼：角色現在是「JS 函式依姿勢回傳 SVG」，綁在瀏覽器裡。匯出成靜態檔之後，
 * A1（SpriteKit＋PNG）、Rive（可匯入 SVG）、手機版都拿得到同一份素材。**素材的原始碼仍是 JS**，
 * 這支是產生器：改了 actors-vector.js 就重跑，不要手改輸出的 SVG。
 *
 * 做法：在 Node 的 vm 裡載入面板自己的四支檔（escape／actions／actors-vector／appearance），
 * 它們不碰 DOM，所以不需要瀏覽器。畫法照 appearance.js 的 drawVector，另外補上 xmlns 讓檔案能單獨開。 */
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const JS = path.join(__dirname, '..', 'panel', 'js');
const FILES = ['escape.js', 'actions.js', 'actors-vector.js', 'appearance.js'];

function loadPanel() {
  const sandbox = {};
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  for (const f of FILES) vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), sandbox, {filename: f});
  return sandbox;
}

function svgFor(def, action, coat, esc) {
  const poses = def.poses || {};
  const fn = poses[action] || poses['default'];
  if (typeof fn !== 'function') return null;
  const size = def.size || {w: 66, h: 60};
  return '<svg xmlns="http://www.w3.org/2000/svg" width="' + esc(size.w) + '" height="' + esc(size.h)
    + '" viewBox="' + esc(def.viewBox || '0 0 100 95') + '">' + fn(action, coat) + '</svg>\n';
}

function exportAll(outDir) {
  const g = loadPanel();
  const esc = g.PanelEscape.esc;
  const actions = Object.values(g.Actions.ACTIONS).concat(['default']);
  const manifest = {generated_by: 'tools/export-svg.cjs', source: 'panel/js/actors-vector.js', actors: []};
  for (const def of g.VectorActors.list()) {
    const coats = (def.coats && def.coats.length) ? def.coats : [{b: '#ffffff', e: '#ffc9c2'}];
    const entry = {id: def.id, coats, files: []};
    fs.mkdirSync(path.join(outDir, def.id), {recursive: true});
    for (const action of [...new Set(actions)]) {
      coats.forEach((coat, i) => {
        const svg = svgFor(def, action, coat, esc);
        if (svg == null) return;
        const name = action + '-' + i + '.svg';
        fs.writeFileSync(path.join(outDir, def.id, name), svg);
        entry.files.push({action, coat: i, file: def.id + '/' + name});
      });
    }
    manifest.actors.push(entry);
  }
  fs.writeFileSync(path.join(outDir, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n');
  return manifest;
}

if (require.main === module) {
  const i = process.argv.indexOf('--out');
  if (i < 0 || !process.argv[i + 1]) {
    console.error('用法：node tools/export-svg.cjs --out <目錄>');
    process.exit(2);
  }
  const m = exportAll(path.resolve(process.argv[i + 1]));
  const n = m.actors.reduce((s, a) => s + a.files.length, 0);
  console.log('匯出 ' + m.actors.length + ' 個角色、' + n + ' 個 SVG → ' + path.resolve(process.argv[i + 1]));
}

module.exports = {exportAll, loadPanel};
