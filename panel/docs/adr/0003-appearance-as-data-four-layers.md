# 0003：角色／擺設／場景／關係全部變成資料；座標不再反推動作

- 狀態：Accepted
- 日期：2026-09-07
- 決策者：🟡 未記載（commit 由 Claude 協作寫成）
- 出處：commit `4532d5a` 訊息；`README.md`「換角色 / 換擺設 / 換背景」；報告 `~/lab/experiments/2026-09-07-panel-refactor/PANEL-REFACTOR.md`

## 背景
原本 `render()` 一個函式揉了狀態判讀、角色長相、擺設位置、背景、以及「誰在做什麼」，而最後一項是由座標反推：
`anim = near(14,26) ? 'drink' : …`。換角色要改 `render()`，加設施要多一條 `near()`，換背景要改 CSS（`4532d5a`）。

## 決定
- 拆成四層、彼此不知道對方細節：`js/actions.js`（狀態→抽象動作，純函式）、`js/appearance.js`／`js/actors-vector.js`（動作→外觀）、`js/world.js`（載入並驗證 manifest）、`js/stage.js`／`js/props-vector.js`（誰去哪個擺設）。
- **擺設宣告動作**，不再由座標反推；互動關係雙向（`propGives` 物對人、`actorUses` 人對物），優先序 `{角色,擺設}` > `{*,擺設}` > `{角色,*}` > `{*,*}`。
- manifest 是外部資料＝系統邊界，載入時驗證；沒有 `frames.default` 又沒有 `fallback` 就擋下。
- 本 repo 不內附任何受著作權保護的角色素材（`4532d5a`、`README.md`）。

## 理由
- 換皮只換一個下拉；加設施＝兩筆 JSON 加一張圖、零 JS（`06a4cb2` 以紙箱第二次驗證）。
- 兩支 session 各自在 worktree 做角色層與場景層四小時，檔案集合完全不相交、merge-tree 零衝突——「那條抽象化的縫真的存在的證據」（`7cdfef0`）。

## 後果與代價
- 手改或他人分享的 manifest 變成攻擊面：數值欄位串進屬性未跳脫，2026-09-12 XSS 稽核才補上（`712b733`、`PANEL-XSS-AUDIT.md` §1）。
- 資料正確但畫面相同的風險仍在，靠 `World.indistinctActions()` 警告，不是錯誤（`4532d5a`）。

## 相關
- [0002](0002-only-draw-verified-signals.md)
