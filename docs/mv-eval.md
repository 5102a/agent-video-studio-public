# 离线 MV 评测

在有 NumPy、FFmpeg 和 ffprobe 的本地环境运行。FFmpeg 需支持 H.264、AAC、ebur128 和 ametadata。契约校验和评分汇总只用 Python 标准库。默认依赖列表为空。命令不会调用模型、上传、播放或发布媒体。请按同一工具锁和帧率分别比较样本。

```sh
python -B -m avs mv-eval --workspace WORKSPACE --bundle jobs/eval.json --video exports/mv.mp4 --out receipts/qc.json
```

| 退出码 | L0 | 处理方式 |
| --- | --- | --- |
| 0 | complete / pass / none | 可进入审片。还需查看 L1 覆盖率与本人判断 |
| 1 | 参数、路径、Schema 或执行错误 | 检查 stderr，没有新回执 |
| 2 | complete / fail / whole_fail 或 rework | 隔离整版或定位修复，按新版本重新导出 |
| 3 | pending / null / hold | 补齐证据或恢复检测器后重跑 |

使用新的输出名。除了工作区根目录，所有路径均为工作区相对 POSIX 路径，各级目录和文件禁用用户软链。处理本机可信且不变的工作区。成功写出后，stdout 给出记录 ID、退出码、结果和相对路径。完整 [回执](../avs/schemas/mv_eval_record.v1.schema.json) 通过同卷硬链接一次落盘。存在确定失败时优先阻断，其他检查的缺证仍逐项保留。

## 制作输入

[冻结输入包](../avs/schemas/mv_eval_bundle.v1.schema.json) 用 UTF-8 编码，最大 16 MiB。可从 [真实编码测试的 fixture 和 freeze](../tests/test_mv_eval_cli.py) 生成隔离合成样例。测试用无旋律噪声、平移纹理、矩形字形和独立帧标记，不需要素材下载。运行以下命令前，请确认临时目录位于仓库外。

```sh
python -B -m unittest discover -s tests -p 'test_mv_eval_*.py' -v
```

- 协议固定 MV30-SDR-v1 或 MV24-SDR-v1。两档均为 1920×1080 逐行、SAR 1:1、H.264 High、有限范围 yuv420p、BT.709、单路 AAC-LC 48 kHz 立体声。两条流分别至少 8 Mbps 和 192 kbps。检测按目标毫秒数校验精确帧数，30 秒分别为 900、720 帧。短片也要满足完整响度窗和同步锚点，低于 50 个共同有效格时无法计算完整 Q。
- 所有帧号从零开始。时间和像素范围左闭右开。矩形按画面原始坐标填写 `[left, top, right, bottom]`。音频起止采样点按解码到 48 kHz 后的立体声采样帧计。交付视频、同时间轴无字背景和母带分别绑定文件原始字节 SHA-256。
- 先冻结拍表、稀疏重音、目标框、主体参考、动态镜头与豁免，导出时补实际帧、图层和文件摘要。拍时、视频标记设计时刻用秒数字符串，如 `"7/3"`。设计偏移单独以毫秒计。实际事件按 ID 对照，叠化记录起始帧和逐帧混合权重。零必切点时必须指定动作目标。`rendered_events: null` 表示缺渲染日志，空数组表示日志确认没有事件。
- 每个独立同步标记给出实际帧、标记矩形及预期 RGB 均值。检测首次进入每通道 ±10 的帧，拒绝持续不变的同色区域。母带窗长 1000 ms，需包含对应设计时刻。为给双向搜索留余地，可选用远离边界的非静音窗。整片至少三锚，时间跨度至少 80%，相邻不超过 5 秒。
- `active_box` 固定去黑边区域。G04 始终检查整幅画面。主体与风格参考为预先冻结的 64 箱 RGB 联合直方图，索引为 `16*r+4*g+b`，各通道等宽四箱，归一后总和为 1。主体框用作矩形掩膜，实测构图框来自导出或人工标注。确认主体缺失与尚未测量分开填写。
- 歌词提供目标行、NFC 可见字素簇、允许阅读窗和排版版本。把连续相同排版压成一个帧区间，变化时拆分。每个逻辑行同一帧一份布局，包含实测填色矩形、覆盖率、底板、基线和计划轨迹。字形用实际填色范围，不能用文本容器代替。背景与正片须逐帧对应，供对比度测量的背景应保留描边和底板。缺排版证据用 `layouts: null`，空数组代表确实没有字轨。
- 例外必须事前登记，带目的、批准人和时长上限。只对匹配时间内的同类故障应用。照明例外只影响 A03。解码、摘要和光敏风险不可豁免。出现 E_FLASH_RISK 时隔离作品，仅看静态证据和时间码。光敏项为保守筛查，不能据此宣称 WCAG 合规。
- 尝试流水包含失败和返工。末次判决由本次检测填入。未知费用填 null，订阅边际支出确为零才填 0。关键路径只计互斥墙钟阶段。

全部证据就绪后计算清单摘要。字段 `protocol.manifest_sha256` 排除自身，其余内容按 Python 的 `json.dumps` 参数 `ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False` 编码为 UTF-8 后计算 SHA-256。交换端应保留整数与浮点数的序列化差异。回执同时记录实际输入 JSON 文件的字节摘要。上游需独立保存首次登记的摘要和修订链，单独的自描述文件无法证明事前批准或制作者身份。

```python
from avs.mv_eval_contracts import manifest_digest, validate_mv_eval_bundle

bundle["protocol"]["manifest_sha256"] = manifest_digest(bundle)
validate_mv_eval_bundle(bundle)
```

## 复查回执

先读 `l0.checks` 和 `events`，按 `attribution` 的优先级定位到镜头或轨道。事件时间向外取整为毫秒，G01 的有理数偏差和 G08 的原始 PTS 保留在观测值中。查看 `l1.evidence` 中的运动、能量、残差、构图和歌词序列，结合各原子的有效与预定样本数判断覆盖。导出几何、标记和参考仍需抽检，程序不做 OCR、身份识别或语义评审。

A01–A11 和 U01–U03 决定先验分数。必需项缺测时 `offline_score` 为 null，不重新分配权重。E01–E05 独立展示。每次运行有新记录 ID 和时间戳，比较复算结果应使用清单与工具摘要、门禁观测和原子分。机器回执固定关闭 VLM，`l2` 与 `ranking` 为 null。本人封卷、榜单、最终批准和发布由外部流程独立管理。
