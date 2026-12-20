# 本地合成配音角色

本页说明 `avs.voices` 的合成选角工作流。`examples/voices` 提供中性、纯合成的角色方向和校准稿；仓库不附带真实参考 WAV，也不指向个人录音库。生产时由操作者提供已获授权的本地角色库。

## 校准夹具

- [额外角色方向](../examples/voices/host-direction.json)只写入一个中性校准角色 `anchor`，用来演示如何扩展角色组。
- [整段口播](../examples/voices/host.json)演示单角色长段试录。[同稿对比](../examples/voices/host-comparison.json)把同一句话交给多个声线，方便按条调整固定增益后比较。
- [六角色方向](../examples/voices/directions.json)给出六个中性合成角色，供设计和复用校验。它们不依赖真人、名人或第三方录音。
- 整段与分段都试时，尽量让措辞一致。从陈述切到转述时可以保留音高和语速变化。换气太密时听一遍无音乐的完整段落，按意群补录。不要把每次停顿都处理成一样长。

先查询角色或离线校验角色库，不会加载模型：

~~~sh
python -B -m avs.voices list LOCAL_VOICE_BANK
python -B -m avs.voices speak examples/voices/host.json outputs/host-take-01 --bank LOCAL_VOICE_BANK --cache cache/voices --python VOICE_PYTHON
~~~

`LOCAL_VOICE_BANK` 是操作者准备的本地角色库目录，包含 `cast.json` 和每个角色的原始 WAV。`VOICE_PYTHON` 是装好本地推理引擎依赖的 Python 可执行文件，省略时用当前解释器。本仓库不随附推理引擎、模型权重或真实角色录音。

## 角色分组

[六角色方向](../examples/voices/directions.json)是从文字设计的纯合成角色。每个角色的 `profile` 包含人物小传、声音描述和风格标签，用来生成候选；选定的原始 WAV 是以后换词的依据。语速和口音仍会随文本变化。

| 角色与 ID | 训练方向 | 情境提示 | 复听重点 |
| --- | --- | --- | --- |
| `soprano` | 清晰高音区，适合短句提示 | 面对一位听众说明一件小事 | 辅音和字尾是否被拉长音盖住 |
| `alto` | 中低女声，叙述稳定 | 讲述一段流程并留出停顿 | 听气声是否盖过尾字 |
| `mezzo` | 中音女声，语速可调 | 与另一人轮流表达各自观点 | 长音不要变成刻意卖关子 |
| `tenor` | 明亮男声，适合快讲 | 把关键步骤一项项说清楚 | 数字和关键动词逐个听清 |
| `baritone` | 稳重男声，中低音区 | 低声解释背景信息 | 自然弱读后仍要清楚 |
| `bass` | 低沉男声，收尾稳定 | 给一段说明作总结 | 避免每句都用同一种沉重语气 |

## 配新台词

在仓库根目录运行，Windows 自动化使用隐藏启动入口。下列命令展示参数。

~~~sh
python -B -m avs.voices speak examples/voices/quick.json outputs/new-dub --bank LOCAL_VOICE_BANK --cache cache/voices --python VOICE_PYTHON
~~~

- 从[两人短例](../examples/voices/quick.json)开始，`roles` 的键是剧本内的角色名。用 `{"provider":"cast","voice":"alto"}` 选人，也可混用 `{"provider":"recording"}` 的本地录音。分句按[配音格式](narrate.md)排入绝对毫秒，输出 `narration.wav`、`narration.srt` 和 `receipt.json`。
- 先用自然语速。可选整数 `rate` 沿用 −10 到 10，模型的时长系数为 2 的 −rate/10 次方。正数趋快，实际长度受台词影响。语速无法保证精确对齐。优先缩短台词，保留呼吸与动作所需时间。
- [同句校准稿](../examples/voices/same-line.json)每个角色预留六秒。[对白排练稿](../examples/voices/rehearsal.json)每句预留七秒，第二次试读加 `--take 2`。空位供选句和剪辑使用。定剪时按实际音频重排。保留原片和失败稿，始终选择新的输出目录。
- 台词、角色 ID、参考声、模型与代码摘要、语速、试读轮次、FFmpeg 版本参与缓存。重排起点或增减搭档可沿用缓存。已确定的台词应保留实际 WAV。切换设备、模型或依赖后，即使种子一样也要复听。
- 语音异常、参考声缺失、文件变动或时间窗不够会报错。没有自动联网、改用系统音色、硬切尾音或补提示音的路径。每次生成进程限时 900 秒。长剧本按段分批，超时先回查输出与缓存。

## 设计新声音

把[角色方向](../examples/voices/directions.json)另存为新稿，保留所需的角色，填写新 ID、人物小传、声音、情境、台词和整数种子。先写清楚「在和谁说话」「手头在做什么」「哪一刻改变主意」。原始声音靠文本描述生成。设计流程只接受这组字段，不读已有说话人或参考音频。

~~~sh
python -B -m avs.voices design examples/voices/directions.json outputs/casting-01 --model LOCAL_VOICE_DESIGN --python VOICE_PYTHON --only soprano
~~~

`LOCAL_VOICE_DESIGN` 是操作者准备的本地声音设计模型目录。新目录内有原始 24 kHz 单声道 PCM16 WAV、`cast.json` 和模型文件摘要、采样参数及声音描述 `design.json`。选用 2–15 秒的清晰干声。新版本确认后，将整套目录作为新的 `--bank`，已在使用的角色库保持原样。转移库时一起带走原始 WAV 和清单，视频或试听页中的混音文件不能代替原始样音。

每份 `profile` 使用通用人物字段，`voice` 含 `timbre`、`range`、`style_tags`。保留的是完整人物设定和独立试听稿。设计与复用都在本地完成，不创建外部资产，也不调用云端服务。仅迁移文字档案无法保证在别处生成同一声音。

## 审听

1. 先关掉音乐听原速。抓住可听的差异，例如每句都先叹气、转折词后顿太久、对象变了还在同一个调上。优先重写或重录那一句。
2. 让每个声线说同一条短句，再各自说一个场景和一句陌生台词。不同声线要能分辨，同一声线跨句要听得出延续。听完整句，特别是数字、多音字、气口和最后一个字。
3. 做对白时，按上一句最后一个有效音节决定下一句何时进。只在复听过的静音处收紧节奏并留剪辑记录。检查尾音被截断、口型或字幕先于声音等问题。
4. 将人声、音乐、拟音分别保留，再听混音。完整试听与实际观众喜好是两件事。响度与同步数值只能帮助定位技术问题。直接发布或写入外部平台需要另行授权。
