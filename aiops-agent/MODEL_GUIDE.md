# 接入模型与调试提示词

模型负责对已经检出的单个事件组补充摘要、可能原因、缺失证据和排查动作。它不改变规则等级，不自动触发通知。review.py 对全量报告提供单次结构化复核。巡检库使用下方双阶段接口，均未启用自主多轮工具调用。

## 1. 先看实际会发送什么

在项目目录执行下列命令。扫描和预览均不联网。使用已有报告时只需第二条命令。

~~~bat
python detect.py "..\datasets\predict\2026-11-10.log" --out reports\scan.jsonl
python review.py reports\scan.jsonl --event 1
~~~

- 固定指令来自 [prompt_v1.txt](aiops/prompt_v1.txt)，写明证据限制、输出结构和禁止推断事项。
- [model.py](aiops/model.py) 的 project 从规则常量表重建动态字段。请求包含环节、初筛类别和等级、记录数、事件次数、日志物理行号、受限的信号及级别、堆栈标志、同文件后续阶段标记。
- 不提交原文件、路径、模块名、源代码行号、实体标识、原文、时间戳或任意上下文文本。该策略会牺牲对未知错误的解释能力。阶段和类别本身仍可能属于内部信息，先与企业确认允许处理的服务及字段。
- 第 1 组的直接证据只允许引用 164、165。后续阶段完成不能证明某个对象恢复。校验消息同时提及数量和重量，不能由此推出两个数都为负，更不能猜测具体值。

## 2. 选择企业允许的接口

请向维护方确认四项信息。服务根路径是否含 /v1、已部署模型名称、鉴权方式、是否允许以上结构化数据进入服务及其日志。在本地部署时也要确认是否转发到外部。

现有适配使用 Chat Completions 风格的非流式 POST，基址末尾拼接 /chat/completions。请求含 model、messages、temperature=0 和 stream=false。期望 choices[0].message.content 为纯 JSON 字符串。连接和读操作超时为 45 秒，响应上限 1 MiB，不跟随重定向。若企业使用其他协议，修改 aiops/model.py 的 chat(request) 函数，保持其返回值为 JSON 字符串即可。无需改扫描或分组模块。

## 3. 在当前终端设置参数

以下命令为 Anaconda Prompt 语法，需要已经有对应服务。端口 11434 仅为本机地址示例，替换为实际端口和模型部署名。企业网关应使用其提供的 HTTPS 基址，例如含 /v1 的完整前缀。

~~~bat
set "AIOPS_BASE_URL=http://127.0.0.1:11434/v1"
set "AIOPS_MODEL=替换为实际部署名"
python review.py reports\scan.jsonl --event 1 --send
~~~

若使用 PowerShell，在已激活的同一窗口设置参数。

~~~powershell
$env:AIOPS_BASE_URL = 'http://127.0.0.1:11434/v1'
$env:AIOPS_MODEL = '替换为实际部署名'
python review.py reports/scan.jsonl --event 1 --send
~~~

如需鉴权，通过企业的凭证管理工具向当前进程注入环境变量 AIOPS_API_KEY。程序自动生成 Bearer 请求头。不要将密钥发到聊天或写进源码、命令示例和提交记录。程序不会自动读取 .env 文件。仅回环地址允许明文 HTTP。切换服务前确认没有沿用其他服务的凭证。

只有显式指定 --send 才会调用一次服务。复核结果会打印并保存到 reports/analysis/，原始 JSONL 不变。接口不可用、响应超长、非法 JSON、证据越界或缺少字段时，model_review 为 null，保留规则等级，命令返回 1。若预览本身失败，请先核对报告末行 summary 和事件编号。

## 4. 评审模型输出

|字段|合格条件|
|---|---|
|summary|只概括直接观察到的事，不扩展为当天全部失败|
|scope|单个对象、局部环节、全流程、待确认四选一。程序只允许主流程中断或关键表中断规则提交全流程判断|
|evidence_lines|非空、不重复，只能选本组 evidence 的物理行号，禁止引用阶段标记或源码行|
|hypotheses|最多两条推测。信息不足可为空|
|missing|最多五条。范围待确认时至少一条|
|next_check|给出具体核查动作，每段文本不超过 300 字|

程序可以判断行号是否存在，无法保证模型的叙述和证据在语义上相符。复核人应确认是否出现虚构数值、成因、恢复结果或扩大影响。若缺少目标端回执，应请求检查上传结果，不要让模型替代业务方作出确认。

## 5. 提示词如何迭代

1. 先请业务方标注允许使用的真实事件，包括范围、依据、哪些推论不成立和下一步动作。开发集与盲测集按运行和相似事件族隔开。
2. 记录提示词版本、模型部署名和规则版本。保留 v1，每轮只改变一类指令或输入字段。例如针对把重复记录当成两个故障的错误，优先强调计数定义。
3. 固定同一组输入比较版本，分别计算字段通过率、有效引用比例、错误扩大范围率、人工认可建议比例、平均耗时和调用成本。复核引用有效的回答是否仍有错误推论。
4. 对照未命中区间调查漏报。当前模型仅见已检出的组，无法找回规则漏掉的事件。若需要查运行结果，应先获得可靠的关联键，再设计权限受限的只读工具。

## 6. 巡检库的双 Agent 入口

先用 python patrol.py show --id 1 --preview 检查请求。确认服务与数据范围获批后，运行 python patrol.py show --id 1 --send。识别阶段使用 aiops/recognition.txt，检查判定状态和全部直接证据行。问题分析阶段用 aiops/prompt_v1.txt 接收受限事实和已校验判定，生成结构化排查建议。两步最多请求同一模型两次。失败返回 1 并显示本地结论。详见 [巡检操作指南](PATROL.md)。


## 7. 查看调用记录

单次复核查看 `reports/analysis/`，双阶段复核查看 `reports/dual-agent/`。两者加 `--send` 后都会在 `reports/evaluation/` 中生成同名评估文件。用 `run_id` 关联，`source` 和 `event_id` 定位原事件。模型报告保留筛选后的事实和经校验的结果，评估文件省略这两项。请将报告作为内部资料保管。

- `calls` 按阶段记录请求时间、提示词版本、耗时及 Token 用量。状态 `validated` 表示通过结构和证据校验，`invalid` 表示模型内容未通过校验，`error` 表示配置、连接或响应读取失败。
- `elapsed_ms` 为各阶段请求耗时之和。若有阶段未返回某项用量，`usage` 中该项汇总值为 `null`。各阶段已知的用量保留在 `calls` 中。
- `mode` 为 `fallback` 时应检查 `result.notice`。双阶段任一步失败都会以本地结论为准。即使校验失败，服务也可能已计费。

## DeepSeek 快捷配置

在交互式终端运行 python review.py reports/deepseek-test.jsonl --event 1 可离线预览。确认允许外发所选字段后，追加 --deepseek --send 使用 deepseek-flash，按提示输入本次调用的密钥。双阶段巡检事件可使用 python patrol.py show --id 1 --deepseek --send。两个入口均不会写入密钥文件。报告事件号和巡检库 ID 各自独立。
