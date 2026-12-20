# AVS 从创意到审片

[制作任务与运行入口](m7-m12.md)涵盖 43 种风格和 15 个动效。可独立使用 [avs-reference](../.agents/skills/avs-reference/SKILL.md) 拉片、[avs-sound](../.agents/skills/avs-sound/SKILL.md) 配音混音和 [avs-presentation](../.agents/skills/avs-presentation/SKILL.md) 拆讲稿。

从最需要解决的问题切入。已有片子只需定位转场问题时，直接用最后一项。

| 创作问题 | 项目入口 | 可检查的结果 |
| --- | --- | --- |
| 这段内容有哪些讲法？ | [avs-director](../.agents/skills/avs-director/SKILL.md) · [创作单](../.agents/skills/avs-director/references/creative-brief.md) · [八种风格示例](../.agents/skills/avs-director/references/style.md) | 写明参考取舍、观众能看到的变化，选出能验证方向的关键帧 |
| 口播、音乐、演示步骤该怎么排？ | [avs-storyboard](../.agents/skills/avs-storyboard/SKILL.md) · [时间换算](../.agents/skills/avs-storyboard/references/timing.md) | 句段、拍点、动作和音效共用事件，创作提示保留在工程 JSON 外 |
| MV 怎样避免逐句配图，哪些动作需要补画？ | [乐段、留白与转场](../.agents/skills/avs-storyboard/references/music-video.md) · [动态插画分工](../.agents/skills/avs-motion-design/references/living-illustration.md) · [可执行示例](illustrated-motion.md) | 用一段连续表演试跨句，分开列出画稿、程序运动与换镜依据 |
| 哪一层动作值得保留？ | [场景联动与减法审片](natural-motion.md) · [独立示例](../examples/window/study.py) | 先核对远近物体的运动关系，再原速比较保留和关闭一个动作的两版，记录决定 |
| 为什么单帧好看，动起来却生硬？ | [静帧美术](../.agents/skills/avs-director/references/art-direction.md) · [动作设计与对照方法](../.agents/skills/avs-motion-design/references/motion-direction.md) | 分开说明要保留的画面特征、动作的起因和可观察的结果，用同一构图比较不同表演 |
| 如何让同一物体穿过几个镜头？ | [avs-motion-design](../.agents/skills/avs-motion-design/SKILL.md) · [跳帧检查](../.agents/skills/avs-motion-design/references/seek.md) · [avs-character](../.agents/skills/avs-character/SKILL.md) | 说明全片、镜头和素材的时间关系，核对跳转与连续播放 |
| 怎样合成并保留其他版本？ | [avs-project](../.agents/skills/avs-project/SKILL.md) · [avs-render](../.agents/skills/avs-render/SKILL.md) | 按 [v1](project.md) 编排，按需使用 [M5](director.md) 选片、[M6](studio.md) 预览和下载 |
| 能否交付，问题应从哪里修？ | [avs-quality-review](../.agents/skills/avs-quality-review/SKILL.md) | 绑定成片摘要，按帧定位，分别记录自动检测、实际观看与试听 |

## 可以直接给 Agent 的任务

> 为一段合成几何采样演示先给我三种不同的叙事结构，选一种说明理由。用 24 fps 排出 20 秒，先不渲染。重点说明第 10 秒附近画面如何展示相邻采样角度，以及怎么避免文字替代画面本身。

> 给这段已有旁白和 SRT 做一镜到底的教学动画，保留原有停顿。先列哪些词只能定位到句，哪几处需要我提供更精确的时间。不要逐句换背景。

> 用工程和成片核验第 240 帧附近的镜头切换，另存抽帧拼图。找出构图不清、标注难读或音画不同步的具体证据，没有实际检查的项目留空并注明。

## 在演示工作区复查一镜

从仓库根目录执行。下例需要已包含 [Spokes](../examples/spokes/README.md) 的演示工作区和可写目录。纯源码检出可换成自己的工程与相符成片，选择范围内的帧号。拼图使用全新文件名。

```sh
python -B .agents/skills/avs-quality-review/scripts/evidence.py outputs/studio/project-spokes/project.json outputs/studio/project-spokes/_studio/preview.mp4 --at 238 241 270 311 --sheet spokes-review-01.jpg
```

在该示例中，四镜首、中、末共 12 帧，加上指定的 4 帧得到 16 格。第 7 格是上一镜最后一帧 239，第 8 格是下一镜第一帧 240。先看轮心与文字是否在正确一侧，再看第 270 帧的角度演示。小图只用于定位，需回原尺寸和正常播放速度判断读字与运动。

## 参考资料

参考 ConardLi 的 [motion-showreel](https://github.com/ConardLi/garden-skills/tree/9830193567905aa7102716c6b38c0702949c974d/skills/motion-showreel) 和 [web-video-presentation](https://github.com/ConardLi/garden-skills/tree/9830193567905aa7102716c6b38c0702949c974d/skills/web-video-presentation)，仓库版本 [9830193567](https://github.com/ConardLi/garden-skills/commit/9830193567905aa7102716c6b38c0702949c974d)，[上游 MIT 许可](https://github.com/ConardLi/garden-skills/blob/9830193567905aa7102716c6b38c0702949c974d/LICENSE)。项目内的工作步骤、例子、时间换算与抽帧脚本按 AVS 重新编写。无需安装上游工具。风格数量、制作时长、预览确认和平台选择按实际任务与 AVS 能力决定。
