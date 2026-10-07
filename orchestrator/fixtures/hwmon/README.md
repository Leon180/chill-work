# hwmon fixtures

- `assertions.txt`、`pmset_log.txt`（節錄）：2026-10-05 本機 `pmset -g assertions`／`pmset -g log` 實際輸出。
- swap／sysctl／therm（無記錄）：同日實際輸出，直接寫在 `test_hwmon.py` 裡。
- `therm` 有降頻的那一組是**合成的**（本機從沒有熱記錄），格式依 `pmset -g therm` 的 `CPU_Speed_Limit = N` 欄位。
- timeline 列取自 `~/lab/experiments/2026-09-15-god-session/data/jobs/2453d6e2/timeline.jsonl` 的真實格式（含 orchestrator 叫回訊息也帶「went to sleep」字樣的那一列）。
