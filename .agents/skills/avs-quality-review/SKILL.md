---
name: avs-quality-review
description: 只读验收 AVS 成片，核对媒体与简报、抽查关键帧、切点、字幕、运动及音画同步，定位需返工的镜头。
---

# 验收已渲染成片

先读 README.md，核对工程、简报和样片版本。保留原片与工程。按 docs/project.md 用 `python -B -m avs plan PROJECT.json` 获取预期区间。只核验媒体用 `python -B -m avs verify PROJECT.json OUT.mp4`。排查黑场、静帧或静音用 `python -B -m avs review PROJECT.json OUT.mp4`，已包含 verify。按 docs/production.md 复核阈值和有意停顿。

需要抽帧证据时，在仓库根目录改用以下脚本。默认只输出 JSON，内含 review 结果、成片 SHA-256、各镜首中末帧的 samples。按需要追加零基全片帧号。只有需要保存审片材料时才指定全新拼图文件，纯只读任务省略 `--sheet`。

```sh
python -B .agents/skills/avs-quality-review/scripts/evidence.py PROJECT.json OUT.mp4
python -B .agents/skills/avs-quality-review/scripts/evidence.py PROJECT.json OUT.mp4 --at 12 13 --sheet check-01.jpg
```

拼图按 samples 顺序从左到右逐行排列，尾部空格忽略。去重后最多 36 格，超过则省略拼图输出。拼图显示画面本身，不显示软字幕。检查退出状态及 findings，成功生成材料不等于通过审片。

- **时间与画面。** 核对画幅、帧率、总帧数、轨道与切点。切点 n 看 n−1 和 n，快速转场再看连续帧，查叠字、闪帧、遮挡、物体跳位。循环另查尾首，跨章核对运动和声音延续。按实际观看尺寸复核小字和画面边缘。
- **美术改稿。** 按[美术改稿方法](../avs-director/references/art-direction.md)对照同一帧号检查焦点、物体接点与重复构图。技术通过后仍要指出最影响观感的具体位置。
- **动作与节奏。** 按[连续动作对照方法](../avs-motion-design/references/motion-direction.md)在正常速度下看完起因、转折和结果。记录观众看得见的变化与时段，分开写静帧美术和动作判断。按用途保留有意的静止、匀速或重复。只有抽帧时把连续观感列为未查。
- **音乐 MV。** 按[唱句与切点对照](../avs-storyboard/references/music-video.md)检查切换是否可预测、转场是否有依据。按[动态插画分工](../avs-motion-design/references/living-illustration.md)区分主体表演、环境变化和摄影机运动，说明哪一层在讲故事。源镜头有[导演时间表](../../../docs/illustrated-motion.md)时，对同一份实唱标记调用 Staging.rhythm，区分切点与叠化中点。
- **减法审片。** 多对象镜头按[场景联动与减法审片](../../../docs/natural-motion.md)先看一遍原速，再看 `Trial` 只开关一个动作的成对片段。记录保留、删除或重做的理由，关注反复表演和不合理的静止。扣除运镜再量主体位移。用 `--movie` 和 `--evidence` 核对版本。遮挡或置信度不足时标未测，勿把差分大小当成自然度分数。
- **表达。** 对照创作单检查预期记忆点和参考取舍。教学片关掉字幕能否看懂变化？再打开字幕检查阅读时间。画面已烧录文字时，需在可用的无字源预览中另查。纯排版、刻意停顿按用途判断。复算图表单位、比例与关键数字，产品反馈要能回溯真实依据。
- **声音。** 按正常速度复看试听。抽查开头、中段、结尾的锚点，区分固定延迟与渐进漂移。检查人声遮蔽、尾音裁切和冲击前的留白。需要时量波形、响度、真峰值，按交付目标判断。技术检测和静图不能证明动作顺畅或声音好听。
- **判断。** 按影响写“镜头 ID、帧号或时间码、预期、实测、证据、最小返工范围”。分开列阻断项、建议、未查项。没有实际观看或试听就标明。独立审片时先看目标与证据，再对照制作方结论。

M5 的 `--critique` 按 docs/director.md 绑定实际成片 SHA-256 和简报指纹。replace 仅指向问题镜头，证据不足用 hold。新版本须重新评审，不能复用旧版通过结论。

需要检测短闪、运动、移动端构图、循环或响度时按[高级验收](../../../docs/inspect.md)运行 `python -B -m avs.inspect_take PROJECT.json OUT.mp4 NEW_DIR`，按意图选用 --loop 或 --lufs。框景依据旁车矩形，缺少时报告未查。需要独立审片及返工时按[编辑复核](../../../docs/editorial.md)交付每版 request.json、成片、报告和相关时刻给未参与制作的评审者，记录其实际检查范围。未取得独立结论、版本变化或超预算均不得代填通过。
