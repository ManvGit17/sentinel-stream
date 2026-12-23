# Data report

Command: `uv run --group ml python -m eval.detection.data_report` (after `make ml-prepare`).

## Flows (CIC-IDS2017)

|  | Rows |
|---|---|
| Read | 2,099,976 |
| Exact duplicates dropped (features + class) | 263,361 |
| After deduplication | 1,836,615 |

### Rows per class and day, before deduplication

| Class | monday | tuesday | wednesday | thursday | friday |
|---|---|---|---|---|---|
| BENIGN | 371,624 | 315,106 | 319,120 | 288,172 | 288,544 |
| FTP-Patator | 0 | 3,984 | 0 | 0 | 0 |
| SSH-Patator | 0 | 2,988 | 0 | 0 | 0 |
| DoS Hulk | 0 | 0 | 159,049 | 0 | 0 |
| DoS GoldenEye | 0 | 0 | 7,647 | 0 | 0 |
| DoS Slowloris | 0 | 0 | 5,706 | 0 | 0 |
| DoS Slowhttptest | 0 | 0 | 5,108 | 0 | 0 |
| DDoS | 0 | 0 | 0 | 0 | 95,144 |
| PortScan | 0 | 0 | 0 | 71,767 | 159,066 |
| WebAttack | 0 | 0 | 0 | 2,056 | 0 |
| Botnet | 0 | 0 | 0 | 0 | 4,803 |
| Heartbleed | 0 | 0 | 11 | 0 | 0 |
| Infiltration | 0 | 0 | 0 | 81 | 0 |

### Rows per split and class

| Class | train | val | test |
|---|---|---|---|
| BENIGN | 855,286 | 285,096 | 285,098 |
| FTP-Patator | 2,390 | 797 | 797 |
| SSH-Patator | 1,792 | 598 | 598 |
| DoS Hulk | 95,428 | 31,810 | 31,810 |
| DoS GoldenEye | 4,588 | 1,529 | 1,530 |
| DoS Slowloris | 3,421 | 1,141 | 1,141 |
| DoS Slowhttptest | 3,064 | 1,022 | 1,022 |
| DDoS | 57,086 | 19,029 | 19,029 |
| PortScan | 76,458 | 25,486 | 25,487 |
| WebAttack | 1,233 | 411 | 412 |
| Botnet | 1,160 | 387 | 387 |
| Heartbleed | 0 | 0 | 11 |
| Infiltration | 0 | 0 | 81 |
| **Total** | 1,101,906 | 367,306 | 367,403 |

- Features used: 82
- Constant across train, dropped: `bwd_urg_flags`
- Non-finite cells in the train split (kept as NaN): 2

## Logs (Loghub BGL)

- Lines: 4,747,963, of which anomalies: 348,460 (7.34%)
- Distinct masked messages: 15,098; the top 1,000 cover 99.60% of lines
- Messages with both labels inside a split, dropped: 0 (0 lines)
- p99 token length of train messages: 303, so `max_length` = 128

| Split | Unique rows | Lines | Anomaly lines |
|---|---|---|---|
| train | 1,818 | 2,848,772 | 231,879 |
| val | 12,182 | 949,576 | 70,298 |
| test | 1,812 | 949,615 | 46,283 |

Test messages never seen in train: 1,594 messages, 784,201 lines (82.58% of test lines), 45,852 of them anomalies.
