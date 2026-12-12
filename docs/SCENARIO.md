# 独立出版社的印样纸张合同附件的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`decide-paper-equivalence` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `open-evidence-shelf` | `clock` |
| 2 | `register-audience` | `epoch` |
| 3 | `stage-paper-proof-edition` | `accepted`、`rejected` |
| 4 | `stage-paper-proof-edition` | `replayed` |
| 5 | `publish-paper-proof-edition` | `generation` |
| 6 | `decide-paper-equivalence` | `decision`、`edition` |
| 7 | `open-paper-proof-question` | `turn`、`decision` |
| 8 | `prepare-evidence-copy` | `status` |
| 9 | `issue-evidence-copy` | `status` |
| 10 | `stage-paper-proof-edition` | `accepted` |
| 11 | `decide-paper-equivalence` | `decision`、`generation` |
| 12 | `publish-paper-proof-edition` | `generation` |
| 13 | `read-current-evidence` | `changed`、`decision` |
| 14 | `issue-evidence-copy` | HTTP 410 |
| 15 | `diagnose-paper-paired-retest` | `diagnostic`、`issuable` |
| 16 | `record-evidence-diagnostic` | `diagnostic`、`issuable` |
| 17 | `stage-paper-proof-edition` | `accepted` |
| 18 | `publish-paper-proof-edition` | `generation` |
| 19 | `record-evidence-diagnostic` | `diagnostic`、`issuable` |
| 20 | `diagnostic-run-history` | `runs` |
| 21 | `refine-evidence-question` | `turn`、`decision` |
| 22 | `prepare-evidence-copy` | `status` |
| 23 | `issue-evidence-copy` | `status`、`edition` |
| 24 | `revoke-audience` | `epoch` |
| 25 | `read-current-evidence` | HTTP 403 |

## 回执班次与班报

以下步骤在完成上表第 5 步后执行，演示实发份数核对与保密班报。

| 步骤 | 动作 | 核对字段 |
| --- | --- | --- |
| 1 | `open-receipt-shift` | `shift`、`receipts` |
| 2 | `issue-receipt`（同号重试三次） | `replayed` |
| 3 | `read-operation-book` | `issued_count`、逐号 `attempts` |
| 4 | `withdraw-receipt` / `correct-receipt` | `counted`、`issued` |
| 5 | `close-receipt-shift` | `status` |
| 6 | `issue-receipt`（结班后新号） | HTTP 409 |
| 7 | `file-settlement-statement`（双方分次送单） | `circled` |
| 8 | `declare-settlement-quota`（双方各填本期至少张数） | `minimum` |
| 9 | `publish-shift-report` | `statements`、`printer_settled`、`publisher_settled` |
| 10 | `read-shift-report`（按班号、期号回读） | 同第 9 步 |
