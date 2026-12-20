---
name: avs-motion-design
description: 制作或调整 Agent Video Studio 的可编辑镜头动画、分层动态插画、运镜、主体形变、音画卡点和循环衔接，排查动作僵硬、缺少重量或节奏过于机械的问题，验证任意帧跳转的可重复性。
---

# 设计镜头内运动

先读 README.md 和镜头目标。Eclipse 先改 scene.py。混合工程按 docs/project.md 定位源文件，可参考 examples/wave、examples/spokes。确定画幅、帧率、素材入点和实际取用长度。

做动态插画、类似 Live2D 的局部表演或环境动画时，先按[动态插画分工](references/living-illustration.md)区分程序可做、需补绘或建模、可用剪辑表达的部分。先验证变化最大的姿态再批量出图。按[已有绘制模块](../../../docs/illustrated-motion.md)试眼睑、遮罩、船桨和飞鸟，先为原画校准位置。

多对象镜头按[场景联动与减法审片](../../../docs/natural-motion.md)共用环境时间，分别校准风雨的遮挡、幅度和滞后。眨眼分合眼、停留、睁眼，按视线和情绪决定是否触发。道具要跟随接触点。局部层在运镜前合成，屏幕层在运镜后合成。大幅转身或遮挡变化明显时换用补画的姿态或预渲染帧。

1. 按[动作设计与对照方法](references/motion-direction.md)从意图、受力或信息变化推导关键姿态与时间。按需标出预备、峰值、落定、读完和退出帧。解释文字与动作争抢焦点时让主角先完成动作。推近时围绕需要看的部件，跨镜沿用位置、方向或形状；没有空间关联时可直接切。讲解片先试隐藏说明文字，确认变化本身成立。
2. 按[镜头实现与跳帧自检](references/seek.md)选媒介，让位置、相机、随机纹理与声音事件可由同一时间表复现。三维角色另按 avs-character 核查绑定、接触与动作延续。保留分层源，预渲染交接按工程约定。
3. 审阅生成代码后本机试渲，用新文件保留旧版。核对首帧、关键姿态、末帧、切点两侧和一段正常速度的连续运动。循环检查末帧到首帧的位移与速度，别在周期末重复首帧制造顿挫。
4. 交付可编辑源、试渲路径、素材入点、可用长度、抽查帧号与跳帧检查结果。若只做设计或环境不支持，注明未验证的动作。

要快速试镜时先查[本地目录](../../../avs/art/catalog.json)，按 ID 选取[风格规范](../../../third_party/garden-skills/skills/motion-showreel/references/styles/INDEX.md)和[可调用动效](../../../docs/motion-recipes.md)。`python -B -m avs.gallery studies --only ink-wash paper-cut crayon-storybook` 创建三方向小样和可编辑工程。改成自己的内容再试渲，保持素材入点、节奏和版式要求。
