# M11 · 成片复核材料

在仓库根目录运行，沿用 [AVS 工程](project.md) 的 Python 与 FFmpeg 环境。有音轨时 FFmpeg 需提供带真峰值测量的 ebur128。

~~~sh
python -B -m avs.inspect_take examples/cuts.json portrait.mp4 check-01 --loop
python -B -m avs.inspect_take project.json movie.mp4 check-02 --lufs -14
~~~

Python 入口为 `from avs.inspect_take import inspect_take`，参数为 `inspect_take(project, movie, output, *, loop=False, lufs=None, longform=False)`，前三项传 Path。需保留工程引用的源素材。先执行 [review](production.md)，保留其完整结果，复查成片 SHA-256。每次指定全新目录，校验失败退出非零。写盘中断可能留下不完整目录，请换新名重跑。每条 FFmpeg 命令限 300 秒，最多 12000 帧；显式传入 `--longform`（或 `longform=True`）可将帧上限提高至 432000 帧，48 × 48 灰度解码按逐帧流式统计并保持有界内存。长片应分段制作并另查跨段接缝。

## 读报告

- `report.json` 与标准输出相同。`review.findings` 沿用原黑场、静帧、静音检测。新增阈值在 `thresholds`，未查项在 `unchecked`。退出码 0 只表示材料已生成。帧号从零开始，区间左闭右开。
- `motion` 按镜统计缩小后相邻帧的平均绝对亮度差 MAD（0–255）。镜内均值低于 0.5 标记低运动，单帧镜头无此读数。闪帧要求前后两步 MAD 均至少 32，隔帧差至多 8，覆盖切点邻帧，首尾帧除外。刻意停顿、单帧插入也可能触发，细小动作、等亮度色变和连续闪烁可能漏掉。
- `--loop` 需要至少三帧。按 8 × 8 非重叠窗口计算灰度 SSIM，尾首得分比片头第一步、片尾最后一步中较低者还低 0.08 以上时提示复看。端点快速运动会影响比较，仍须循环播放核对方向、速度和声音衔接。
- `feed.jpg` 每镜中间帧缩入 180 × 180 格，按 `feed.samples` 从左到右逐行看消息流尺寸的主体、文字和边缘，不含软字幕。实际播放时另开字幕复核。
- 有音轨时测综合 LUFS 和真峰值 dBTP，超过 −1 dBTP 提示。可选 `--lufs` 取 −70 到 0，偏离目标超过 1 LU 提示。采用 FFmpeg ebur128 的 100 ms 元数据，末尾补 100 ms 静音捕获峰值，综合响度略去最后一次读数。极短、低于门限或峰值低于元数据分辨率时相关值可为空。这里的阈值是审片参考，不代表平台标准。

## 可选文字框

工程 `edit.json` 可配同目录 `edit.text.json`，每条声明一个固定文字框的全片帧区间，必须落在所指镜头内。左上角为原点，单位为画布像素，允许负坐标。文件最多 1 MiB、1–4096 个框。示例适用于镜头 intro 覆盖 [0, 12) 的工程。

~~~json
{"boxes":[{"shot":"intro","start":0,"end":12,"x":8,"y":20,"width":200,"height":40}]}
~~~

越界标记 overflow，距边缘不足该轴 5% 标记 unsafe，少于 1 秒标记 short。工程软字幕只查时长。无旁车时跳过几何检查。声明框须由制作方核实，程序不做 OCR，也不推断播放器字体、平台遮挡或文字是否清晰。

## 独立评审

结合简报、报告和原片逐镜复看，记录镜头 ID、帧号、预期、实测、证据及最小返工范围。程序始终保留 `creative_review: pending`。另存 `critique.template.json`，从本轮 [M5](director.md) 分镜补入 fingerprint，核对 reviews 的成片摘要，填写 verdict、shots、reason。模板故意留空指纹与理由，无法直接通过评审。证据不足保留 hold，replace 只列需返工镜头，pass 与 hold 的 shots 留空。换片后重新审查。
