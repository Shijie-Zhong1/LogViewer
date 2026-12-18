# 预测日志异常识别

从数据科学流水线的按日日志中找出异常信号，归并同一问题的重复记录，保留证据位置和排查建议。默认只运行本地 Python 规则。模型复核是独立的可选步骤。

[技术设计](tech_design.md) · [模型接入与提示词](MODEL_GUIDE.md)

## 多项目增量巡检

参见 [巡检操作指南](PATROL.md) 和 [项目配置](projects.json)。运行 python patrol.py once 扫描一次，python patrol.py list 查看事件，python patrol.py show --id 1 查看识别和诊断，python patrol.py verify 复检原文备份，python patrol.py watch 启动前台调度。runtime/ 含内部原文，请勿提交。

## 单次全量扫描

Python 3.12，全部依赖来自标准库。命令在本目录执行。使用 Anaconda Prompt 时先运行 `conda activate aiops`。使用其他 Python 3.12 环境的同事可直接运行以下命令。

~~~bat
python detect.py --help
python detect.py "..\datasets\predict\2026-11-10.log"
python review.py "上条命令打印的完整报告路径" --event 1
python -m unittest discover -s tests -v
~~~

日志由团队在授权范围内另行提供，替换为实际路径即可。把引号中的报告路径换成上一步打印的 .jsonl 路径。事件组编号从 1 开始，若没有命中，跳过复核。原文件、输出报告和密钥均不应提交。

在本次开发机上，已生成 `reports/2026-11-10.jsonl`。直接运行 `python review.py reports/2026-11-10.jsonl --event 1` 可离线检查第 1 组。新拉取的仓库不带这份文件。

## 自动保存的报告

报告保存在项目目录的 `reports/` 下。命令结束时会打印保存路径。自动文件名含运行时间和随机编号，多次分析同一事件会分别保留。指定 `--out` 时只写指定文件，路径已存在则报错。

|目录|生成条件|查看内容|
|---|---|---|
|`detection/`|`detect.py` 全量扫描，未指定 `--out`|JSONL 中的异常事件组、文件统计及汇总|
|`analysis/`|`review.py … --event 1 --send`|JSON 的 `result.model_review` 包含摘要、影响范围、可能原因和排查建议|
|`dual-agent/`|`patrol.py show --id 1`，可加 `--send`|JSON 的 `result.recognition` 和 `result.diagnosis` 分别为识别和诊断结论|
|`evaluation/`|上述两个分析入口显式加 `--send`|同名 JSON 记录各阶段校验状态、模型、提示词版本、耗时和 Token 用量|

`review.py` 不加 `--send` 以及 `patrol.py show --preview` 仅预览，不生成新报告。巡检 `once` 和 `watch` 继续将事件和本地分析保存在 SQLite。旧版 JSONL 可直接用于复核。

文件名及报告的 `mode` 表示结论来源。 `local` 为本地分析，`model` 为通过结构校验的模型结果，`fallback` 表示复核失败，具体原因见 `result.notice`。实验评估的 `passed` 仅衡量接口及格式校验是否通过，判断诊断正确率还需要人工标注。

## 如何读结果

|统计|解释|
|---|---|
|matches|命中规则的逻辑记录数，多行异常堆栈可属于同一记录|
|occurrences|合并相邻的底层失败和带对象的上层失败之后的候选事件次数|
|groups|在指定窗口内归并相同候选事件后的组数|
|severity|复核优先级，待确认表示当前无法分级|
|task_result|当前保持待确认。确认成功、失败或恢复需要可关联的任务终态或业务产出|

一次真实文件复核中，日志第 164、165 行分别指向源程序第 642、477 行，两条记录同一毫秒且校验原因一致，归为一次候选事件。第 408 行有该阶段完成标记，无法据此确认该对象已补算。应核查对应的回收数量及重量、异常处理分支和最终产出。

### 批量扫描

~~~bat
python detect.py "..\datasets\predict" --encoding utf-8-sig --limit 10 --window 300 --out reports\batch.jsonl
~~~

- 目录模式递归读取 .log 文件，逐文件扫描，不跨文件归并。单文件参数允许其他扩展名。每次从头读取，不跟踪上次进度。
- --limit 限制终端展示组数，不影响统计或报告。--window 单位为秒，0 关闭重复归并，仍识别同一报错的两层记录。
- UTF-8 兼容 BOM。确认文件编码后可用 --encoding gb18030。文件不存在、编码错误或目标已存在返回 2。文件无有效日志头时返回 1。成功扫描返回 0，即使检出严重事件。先看 unparsed、headers 和 continuations 再评价规则。
- JSONL 每行一个对象。event 留下证据行、模块、时间、类别和排查建议，file 给出各级别计数及最后一次阶段标记，末行 summary 汇总本次扫描。未写完的报告不能用于复核。事件 ID 仅在同一份报告内有效。
- 终端和报告保留文件名等内部元数据。报告不包含日志消息、对象编号和原始堆栈正文。回查时需使用同一版本的本地输入文件。

## 代码入口

|位置|职责|
|---|---|
|detect.py|命令行参数、逐文件读取、终端汇总及 JSONL 写入|
|aiops/parser.py|解析时间、模块、源码行和等级，处理续行及流程标记|
|aiops/rules.py|七类业务规则、未归类信号、上下层报错配对条件|
|aiops/scanner.py|构造候选事件，保留两层证据，按内容指纹和时间归并|
|aiops/report.py|检查报告版本及完整性，读取指定事件和所属文件标记|
|aiops/reporting.py|生成报告文件名、记录模型调用指标、分类保存结果|
|review.py|预览、显式调用模型、失败回退|
|aiops/model.py、aiops/prompt_v1.txt|允许发送的字段、HTTP 适配、固定指令及返回值校验|
|tests/|离线契约测试和实际文件回归|

实际日志回归测试使用相邻 datasets/predict 目录中的 2026-11-10.log，文件缺失时跳过相关测试。接口测试使用预设的 HTTP 响应，不会请求真实模型。
