# AVS v1 工程与验收

在仓库根目录使用 Python 3.11+，PATH 需包含受信任的 FFmpeg 6+（含 libx264、AAC、mov_text）和 ffprobe。输出位置需要支持硬链接。核心只依赖 Python 标准库。Windows 自动化使用隐藏进程入口。无须安装包即可运行。

~~~sh
python -B -m avs plan examples/cuts.json
python -B -m avs render examples/cuts.json cuts-v1.mp4
python -B -m avs verify examples/cuts.json cuts-v1.mp4
~~~

这会产生 360×640、24 fps 的 48 帧色卡，切点位于第 12、24 帧（从零开始）。[横屏混合工程](../examples/wave/README.md) 演示视频、配乐和字幕。每次渲染选全新文件名。成功时 stdout 为 JSON，失败时退出码非零并写 stderr。

Python API 与 CLI 共用同一条实现路径。

~~~python
from pathlib import Path
from avs import plan, render, verify

project = Path("examples/cuts.json")
take = Path("cuts-v2.mp4")
assert plan(project)["frames"] == 48
receipt = render(project, take)
assert verify(project, take) == receipt
~~~

## 输入契约

工程是 UTF-8 JSON 数据，最大 1 MiB，拒绝重复键和未知字段。ID 可使用 1–64 个英文字母、数字、下划线或短横线。整数不接受布尔值。字段以 [cuts.json](../examples/cuts.json) 与 [project.json](../examples/wave/project.json) 为准。

| 层级 | 字段 | v1 约束 |
| --- | --- | --- |
| 全片 | version, width, height, fps | 版本 1。宽高为 2–4096 的偶数，帧率为 1–120 的整数 |
| 全片 | markers | 可选。名称映射到全片绝对帧，适合对白落点或音乐节拍 |
| 全片 | assets | 可选。ID 映射到只含 kind 和 path 的记录。video 对应 MP4，audio 对应 PCM WAV |
| 全片 | audio | 可选。一个音频 ID，从零开始，过长裁到尾；短于名义视频最多 1 帧时尾部补数字静音，超过 1 帧报错；输出 48 kHz AAC |
| 全片 | shots | 按播放次序排列 1–128 镜，合计最长 30 分钟 |
| 每镜 | id | 全片唯一，修改顺序时保留 ID |
| 每镜 | frames 或 until | 二选一。正整数持续帧数，或指向未来的绝对标记名。编译为左闭右开区间 [start, end) |
| 每镜 | color 或 asset | 二选一。#RRGGBB 纯色，或视频 ID。视频可加非负整数 in_frame 指定源起帧 |
| 每镜 | caption | 可选。单行纯文本，1–256 字符，去掉首尾空格，不支持样式或字幕控制语法 |

视频素材请提供方形像素、与工程同帧率的恒定帧率 MP4。编排器核对平均帧率，按帧序号切取第一条视频流。一次性 render 会合并同源且源帧连续的解码区间，镜头 ID、字幕与计划摘要仍按原始时间线生成。所有画面等比缩放并补黑边，不混入原声。字幕按绝对帧换算到毫秒，作为可切换的 mov_text 轨写入，播放器可能需要手动开启。横竖版构图调整由源镜头负责。

## 边界与回执

- plan 只做结构、引用和时间检查，返回编译后的镜头表，不探测素材。文件路径相对工程所在目录，用正斜杠。render 和 verify 检查引用的实际文件，拒绝越出工程目录的路径。
- 显式长片扩展模式（`longform=True` / 模块 CLI `--longform`，默认关闭）可将单工程上限扩展为 1–256 镜、合计最长 60 分钟，同时继续保留 1 MiB JSON、重复键、相对路径与总帧数边界校验。
- render 先核对素材并记录 SHA-256，在输出卷的临时目录合成，再复查素材摘要、解码检查和硬链接落盘。失败不替换旧文件。每个 FFmpeg 或 ffprobe 子进程限时 300 秒，实际可用规模还受命令长度和机器资源影响，长片应分段试制。
- verify 需要工程、实际引用的源媒体和成片。检查轨道类型、解码帧数、视频规格、音轨时长、字幕文本与时间、内嵌工程摘要。plan 回执中的时间表和 render 回执中的 plan 摘要用途不同。摘要覆盖工程与源媒体，无法证明成片未被恶意篡改，也不会识别尚未重新渲染的源脚本更改。
- 生成代码需单独审阅，在可信本机执行。该工具不提供沙箱。不要在渲染过程中改动素材目录。可选的 [M3 生产模式](production.md) 提供缓存、恢复和技术质检。v1 不做变帧率重采样、多层合成、语音识别或自动发布。
