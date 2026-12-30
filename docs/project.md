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

## 离线 MV 混合渲染

MV 使用独立的 [hybrid_render_job.v1](../avs/schemas/hybrid_render_job.v1.schema.json) 作业和 [music_timeline.v1](../avs/schemas/music_timeline.v1.schema.json) 时间轴。合成需要可选的 `art` 依赖和本机 FFmpeg。作业、输入、输出及回执都用工作区相对路径。选择新的输出名并核对所有输入文件原始字节的 SHA-256。

~~~sh
python -B -m avs hybrid-render --workspace WORKSPACE --job jobs/mv.json --receipt outputs/mv.json
~~~

- 三种模式都要求 `paid: false`。`ai_video` 只消费已声明的本地 MP4，`code_motion` 只接受模板，`hybrid_composite` 可混排两种镜头。片源音轨始终丢弃。即使 `mute_source_audio: false`，编码器也只读取时间轴绑定的 48 kHz 母带，并在回执 `qa.unchecked` 记录忽略的原声。
- 视频按显示宽高比居中裁切（`cover`）或补黑边（`contain`）。先按时间戳转成目标 24 或 30 fps，再按左闭右开区间 `[in_frame, out_frame)` 取帧。省略或留空的终点对应最后一帧之后。越界会失败。
- 第 k 帧读取片段内第 `floor(k × speed)` 帧。变速后若仍短于目标，`once` 失败，`loop` 循环，`ping_pong` 在两端折返且不重复端点，`hold_last` 停在末帧。回放临时文件按镜头释放。调色中的曝光倍率为 `2 ** exposure_ev`，色调按各 RGB 通道乘以 `0.8 + 0.2 × 通道值 / 255`，白色为中性。
- 两路视频共用静态叠层及转场，只有正片叠加动态歌词。交付前检查每个 MP4 的 `comment` 与回执中对应角色的 `plan_stamp`，并核对文件 SHA-256。`avs.contracts.hybrid_plan_stamp(role, input_digests)` 可从实测输入摘要重算角色戳。旧版共用同一戳的正净版需重新渲染才能获得可验证的新文件。
- 退出码 0 表示通过技术质检，2 表示需按 `qa.rework_shots` 复查，1 表示输入或执行失败。若工作区根目录或回执路径不安全，则不写回执。

### 动态字幕和模板

默认 `overlay_layer` 使用 68 px 主字、62% 译文、深描边和局部磨砂底板。长行自动折行并缩小，仍无法容纳的内容见 `qa.lyric_safe_margin`。淡入淡出各利用相邻空档最多约 150 ms。密集排词、不可断的长词和自定义字色需要复核。有非空歌词时，`overlay_layer` 将[歌词几何侧车](mv-eval.md#从渲染回执读取歌词几何)写入回执目录。每份回执建议单独建目录。小字在描边内加重 1 px，近黑描边保留视频黑位余量。

- `rhythm.spectrum_bars` 由低中高频分区驱动，`rhythm.geometric_tunnel` 将能量和拍点累积为推进距离，`typo.lyric_focus` 用唱片刻度和进度线衬托歌词。进度线跟随整条时间轴，切镜时保持连续。`rhythm.pulse_rings` 由静止刻度和外扩光环组成。三个节奏模板以 `audio_reactive.smoothing` 控制指数平滑，30 fps 时至少保留前一帧的 90%，并限制包络步长至 0.045，24 fps 按时间换算。唱片默认保留 80%。
- `plate.ken_burns_image` 对原图的浮点取景框直接做双三次重采样。作业枚举 `push_in`、`pull_out`、`pan_left`、`pan_right` 分别表示推近、拉远、左摇、右摇。通过 `camera.amount` 和 `motion_intensity` 控制幅度。默认推近幅度 0.055，实际幅度还按镜头时长和输出尺寸限制行程，`density` 默认 0.35，启用少量浮尘、柔光和高光压缩。超过 0.4 增加斜雨，设为 0 关闭该氛围层。
- 以上五种模板都有缓慢移动的暗部光照。可独立调胶片颗粒 `grain`（默认 0.20）和暗角 `vignette`（默认 0.18）。
- 以上五种模板都能用 `params.title_text` 和 `subtitle_text` 在镜头开始展示最长 3.4 秒的片名卡。请给居中上方标题和同位置的歌词留出不同的时间窗。高对比原图、快速运动和压缩伪影均可能引起闪烁，交付前对编码后的实际版本运行评测。

上述节奏模板和插画在连续渲染时逐镜限制相邻帧的通道变化。限制作用于字幕、片名和转场之前的画面，镜头切换时重新起算。单独调用 `render_template_frame` 默认支持任意跳帧。要复现连续渲染的限幅结果，请为每个镜头新建一个 `StageExposure`，从镜头首帧开始按顺序传入 `exposure`。

## 离线 MV 评测

使用独立的 [MV 评测协议](mv-eval.md) 检查已编码的成片。评测读取冻结的制作证据、母带和同时间轴背景。命令会写入一个全新回执，保留失败事件、时间码和缺测原因。

~~~sh
python -B -m avs mv-eval --workspace WORKSPACE --bundle jobs/eval.json --video outputs/mv.mp4 --out outputs/qc.json
~~~
