# chill-work 優化：先前研究盤點（orchestrator 82221177，2026-10-14）
（Explore 子代理盤點結果；路徑皆絕對路徑，狀態欄是盤點當下判讀，動手前自行重驗）
1. memory/ai_tooling_versioned_and_evaluated.md（10-07）：skill/MCP/prompt/rubric/eventflow 進 git、事件記工具版本 SHA、改動前後跑 regression eval — 規則已定，無 gate
2. ~/cat-cafe-panel-ci/docs/adr/0022-ci-and-agent-eval-evolution.md（09-30）：「監督有、控制有、評估沒有、演化沒有」；步驟1 CI（只在分支 feat/ci-and-eval，已推 personal）；步驟2 事件流/指標/golden scenario/A-B 只是提案
3. ~/lab/orch-tools/eval/{SCHEMA.md,events.py,metrics.py,test_eval.py}（chill-work/eval/SCHEMA.md 是複本）：dispatch_events.jsonl schema，可重算 success_rate/false_done/rework/latency — 部分實作
4. ~/lab/orch-tools/state/dispatch_events.jsonl：541 筆（dispatch 130、claim 202、verify 202、close 5、merge 2），缺 first_action/rework/error 階段
5. ~/lab/.claude/worktrees/evalversioning/EVAL-VERSIONING.md（10-05）：按期比較；wakefix 前後分岔率 p=0.0079；false_done 0.65 中 worker 真說錯僅 0.10；success_rate 0.0526 — 分支未合
6. 同 worktree orch-tools/eval/{versions.jsonl,iterate.py,eras.py,first_action_hook.py}：控制平面版本登記表、提案迴路、first_action hook — 只在分支
7. 同 worktree PROPOSALS-SUMMARY.md：①verify 預設查錯 repo（已落地 verify.py:83）②first_action 即時接線（未落地）③已知不符處理
8. ~/lab/HANDOFF-orchestrator-2026-09-22.md：K-2 閘門（已實作）、K-2b、「新閘門先 shadow、誤判轉回歸 fixture」
9. ~/.claude/skills/dispatch/token_audit.py ＋ memory/token_usage_measurement_traps.md：token 量測、A/B、golden --verify — 已實作
10. ~/lab/OBJECTIVE-token.md（09-06）：目標＝準確率不降下最小化總 token；7 天 baseline 40.2 億 — 一次性
11. memory/topics/{cost-measurement,fleet-observation}.md、claude_session_state_observability.md：觀測 know-how
12. ~/orchestrator/HWMON-DESIGN.md：hwmon 已在跑（launchd com.leon.hwmon）
13. ~/.claude/commeet-board-cost.jsonl（99）、commeet-board-events.jsonl（9764）：原始資料流，無分析
14. ADR：chill-work/panel/docs/adr/0004–0017、~/cat-cafe-panel/docs/adr/（到 0021）、orchestrator orch-sid-ansi-fix worktree docs/adr/0001–0010
15. ~/lab/DECISION-orchestration-2026-09-06.md、~/lab/ORCHESTRATION.md：編排決策與角色契約
16. ~/lab/TECH-RADAR-DESIGN.md ＋ ~/lab/orch-tools/radar/（10-05）：每週掃一手來源→最多 5 候選交 orchestrator；分支 feat/tech-radar 未推；launchd com.leon.tech-radar 週一 9 點，10-12 exit=5「ANTHROPIC_API_KEY 未設定」，從未產出週報
17. ~/.claude/skills/research/SKILL.md、~/lab/research/：手動研究 skill，無排程
18. ~/.claude/growth/：個人成長提醒，與技術研究無關
19. 研究佇列、RemoteTrigger、/schedule routine、crontab：皆無

現況：
(1) 版控＋eval：規則與版本登記/按期比較只在未合分支；只有 token_audit 有 golden；skill/prompt/rubric 無行為 regression gate；dispatch skill 無 remote 無 CI。
(2) 監控：事件流、hwmon、board events 在跑；缺 first_action/rework/error；無 dashboard（ADR 0022 列為面板未來分頁）；0022 未合主 repo。
(3) 量化：token/成本工具成熟；success/false_done/latency 可重算但樣本少（close 5）；A/B 只做過一次事後分析，無常態前後對照流程。
(4) 持續研究：tech radar 有設計、程式、排程但每次失敗（缺 API key），從未產出；research skill 手動；無研究佇列/routine/cron。
