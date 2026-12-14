# 运维日志数据集说明 (`predict.zip`)

本目录用于存放智能运维 Agent 异常识别、问题归因与告警分级评估所需的真实业务预测与规划流水线运行日志数据集。

> **获取说明**：由于数据集体积较大（压缩包约 49.0 MB，解压后约 626 MB，单文件最大 263 MB），原始压缩包不纳入 Git 版本控制，由团队内部通过其他渠道单独分发。获取后放到本目录解压即可使用。

## 数据概览

| 指标 | 数值 |
| :--- | :--- |
| 压缩包文件 | `predict.zip`（48.98 MiB / 51,354,990 bytes） |
| 解压后目录 | `predict/`（约 625.4 MiB / 655,801,743 bytes） |
| 日志文件总数 | 329 份（按天命名：`YYYY-MM-DD.log`） |
| 时间跨度 | `2025-09-09` 至 `2026-11-18` |
| 单文件大小范围 | 4.6 KB ～ 262.84 MB（最大文件为 `2025-09-12.log`，约 175.8 万行） |
| 含 `ERROR` / `Traceback` 日志天数 | 250 份（累计 7,928 条错误记录） |
| 含 `WARNING` 记录数 | 14,690 条 |

### 按月文件分布

| 月份 | 文件数 | 月份 | 文件数 |
| :--- | :---: | :--- | :---: |
| 2025-09 | 20 | 2026-04 | 30 |
| 2025-10 | 31 | 2026-05 | 27 |
| 2025-11 | 30 | 2026-07 | 6 |
| 2025-12 | 31 | 2026-08 | 7 |
| 2026-01 | 31 | 2026-09 | 17 |
| 2026-02 | 28 | 2026-10 | 23 |
| 2026-03 | 31 | 2026-11 | 17 |

## 日志格式与涵盖环节

每行采用标准时间戳 + 模块行号 + 日志级别格式：

```text
YYYY-MM-DD HH:MM:SS,mmm <module>.py[line:<num>] <LEVEL>: <message>
```

日志完整记录了每日批处理全流程（`job_full_process.py`），典型业务阶段包括：
- **特征生成**：`feature_generate_main.py` 等特征计算模块
- **性能预测**：`poultry_performance_algo.py`、`baseline_algo.py` 等预测算法模块
- **补贴测算**：`optimized_subsides_main.py`、`base_subsidies.py`、`subsidy_util.py` 等补贴优化模块
- **物价规划与求解**：`planning_main.py`、`planning_main_multiprocess.py`、`docplex_solver.py`、`conflict_detector.py` 等规划求解模块
- **数据校验与序列构造**：`data_handler.py`、`retrieve_sequence_constructor.py` 等数据前置模块

## 典型异常类型（适配告警分级测试）

- **严重级别示例**：
  - 数据完整性检查失败：`data_handler.py` 关键标准表为空导致流程中断
  - 模型求解失败：`docplex_solver.py` 出现 `integer infeasible`
  - 多进程池异常终止：`optimized_subsides_main.py` 子进程意外退出
  - 全流程异常中断：`job_full_process.py` / `planning_main.py` 捕获未处理异常
- **一般级别示例**：
  - 部分对象构造失败：`retrieve_sequence_constructor.py` 回收记录出现负值导致单个鸡群回收序列构造失败
  - 局部子任务异常：`planning_main_multiprocess.py` 单个工作进程执行失败
- **提示级别示例**：
  - 规则过滤提示：`subsidy_util.py` `WARNING` 删除无法匹配品种名称的规则记录

## 本地放置与解压

从项目维护者处获取压缩包（`predict.zip` 或 `pridict.zip`）放到 `datasets/` 目录后，在仓库根目录执行：

```bash
unzip datasets/predict.zip -d datasets/
```

解压后将在 `datasets/predict/` 下生成全部 329 份 `.log` 文件。`datasets/*.zip` 与 `datasets/predict/` 均已配置在 `.gitignore` 中，避免将大型数据集误提交到 Git 历史。
