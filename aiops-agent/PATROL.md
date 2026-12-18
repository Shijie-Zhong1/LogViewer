# 多项目巡检操作指南

在 aiops-agent 目录使用 Python 3.12，无第三方依赖。首次使用先检查项目路径和责任人。默认只读本地文件，不联网、不推送、不安装后台服务。

~~~bat
conda activate aiops
python patrol.py projects
python patrol.py once
python patrol.py list
python patrol.py show --id 1
python patrol.py verify
python patrol.py watch
~~~

- projects 列出当前配置及解析后的绝对路径。once 立即检查启用项目，忽略定时计划，不改下一次计划时间。可以加 --project predict 只选一个。
- list 显示数据库事件编号，show 用这个编号查两阶段分析及备份路径。它与 detect.py 的报告编号是两套编号。show 会先校验备份，verify 校验所选项目现有事件引用的全部 ZIP。
- watch 以前台循环执行，每秒检查到期计划，按 Ctrl+C 停止。退出、关机或休眠期间不会扫描。重启后对已到期计划补查一轮。只运行一个调度进程，修改配置后重新启动。
- 输出中的 lines 是新增完整物理行，changed 是新增或证据被补全的事件行数，pending 是末尾不完整字节数，rotated 是检测到更换或截断的文件数，unparsed 包括必要的尾部重读。errors 非空时先检查对应文件。once 遇到项目错误返回 1。

## 配置多个项目

复制 projects.json 为 projects.local.json，在 projects 数组中增加项目。路径相对配置文件解析，也可写绝对路径。Windows 的 JSON 路径建议使用正斜杠。下面列出两种调度方式。使用前替换真实路径和负责人，启用需要巡检的项目。

~~~json
{
  "projects": [
    {"id":"predict","name":"预测与规划","owner":"待配置","logs":"../datasets/predict","data":null,"encoding":"utf-8-sig","interval_seconds":300,"enabled":true},
    {"id":"daily","name":"每日检查","owner":"待配置","logs":"D:/business/logs","data":"D:/business/data/raw","daily_at":"08:30","enabled":false}
  ]
}
~~~

~~~bat
python patrol.py projects --config projects.local.json
python patrol.py once --config projects.local.json --project predict
python patrol.py watch --config projects.local.json
~~~

id 使用英文字母、数字、短横线或下划线且不可重复。id 与绝对路径共同确定读取位置，更换配置文件并不重置相同 id 的进度。logs 指定单一文件或目录，目录递归匹配 .log。data 只记录数据位置，owner 只显示责任人。默认编码 utf-8-sig，也支持 utf-8 和 gb18030。每日计划使用系统本地时间，首次等待设定时刻。间隔计划首次立即执行。串行处理项目，大文件可能推迟后续项目。

## 完整数据集

真实业务数据应留在获准的本机目录。可以保留在原路径，无须发给助手。如果使用 datasets/predict/，先确认项目目录只覆盖目标文件，避免把同一份日志的多个拷贝扫描两次。不要提交压缩包、原文和运行目录。

初次评估可以用 python detect.py "../datasets/predict" --limit 10 --out reports/full.jsonl，只统计并生成本地报告。检查末行 summary 的 files、headers、unparsed 和 by_rule。确认格式与空间后，再用 once 建立增量游标和异常备份。第一次会读取每个文件的完整历史；此后只处理增量。巡检仅提交 LF 或 CRLF 结束的完整行，静态文件无末尾换行的最后一行可用 detect.py 读取。

## 两阶段分析与保密

本地扫描后，识别阶段给出明确异常、警告或待确认及直接证据，分析阶段输出影响范围、原因假设、缺失信息和人工排查动作。局部异常不能直接证明全流程失败。模型服务及字段先获得授权，再按 [接入指南](MODEL_GUIDE.md) 设置环境变量。

~~~bat
python patrol.py show --id 1 --preview
python patrol.py show --id 1 --send
~~~

预览用本地第一阶段结果拼出第二阶段请求，不生成报告。显式 --send 才发起真实请求，最多两次。第二步只接收第一步通过校验的状态和行号，另附白名单事实。异常原文、ZIP、对象标识和责任人均不作为请求字段。任一步超时或格式不合格都保留本地分析。

show 默认把本地分析保存到 reports/dual-agent/。加 --send 时保存本次模型结果或回退结果，并在 reports/evaluation/ 保存同名调用指标。SQLite 中的本地结论保持不变。自动巡检不产生模型费用。

runtime/patrol.sqlite 保存位置、事件、分析、阶段标记及计划。runtime/evidence 下的 ZIP 含实际异常原文和堆栈，未加密，仅限授权人员使用。解压得到 evidence.log，按源文件编码打开。文件名为原始片段 SHA-256，相同内容可共用备份。未实现自动过期清理，需监控空间。没有备份业务表、模型或整份原始文件。
