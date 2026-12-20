# 场景联动、表演与减法审片

同一幅画可能同时有向前驶的船、被缆绳拴住的船、固定的岸和不愿回头的人。先说清它们彼此的关系，再决定该动哪一部分。模块对接[导演时间表](illustrated-motion.md)和[本地合成](project.md)。合成器的原有项目格式保持不变。

## 先用一个新场景试一遍

在仓库根目录，第一条命令只读两份 JSON，核心检查只依赖 Python 标准库。第二条用已有的可选 NumPy 和 OpenCV 绘制合成帧，默认只打印结果。

~~~sh
python -B -m avs.motion_review examples/window/staging.json examples/window/direction.json
python -B -m examples.window.study
~~~

[窗边的猫](../examples/window/study.py)不引用任何歌曲或私有画稿。一阵风吹动细纸条和绳结。两个镜头都有能够眨眼的猫，只有第一次听到动静时启用眨眼。试镜时两镜都可开关，第二次关掉后仍应保留睁眼的画面。画面离开后跳回第 51 帧应与首次访问一致。

## 从资产到动作

| 工作 | 工程入口 | 需要交出的结果 |
| --- | --- | --- |
| 场景理解 | [SceneMap](../avs/scene_map.py) | 按原画登记对象、空间关系和运动预期。检查锚点是否缺失或成环，按景深分组，提取原始纹理证据 |
| 动作规划 | [MotionPlan](../avs/motion_plan.py) | 每个可动对象有明确的保留或省略理由。动作有依赖时按顺序启用。换镜或换画后重新核对 |
| 环境模拟 | [Weather](../avs/environment.py) | 共享时间、风、降水、积水、光照和水面相位。轻叶、重枝、室内头发和水面有不同响应 |
| 角色表演 | [Blink 与 pose](../avs/performance.py) | 预先标出触发事件，独立控制合眼、停留、睁眼、视线、呼吸和道具。允许全程没有表演动作 |
| 混合渲染 | [Compositor](../avs/art/composite.py) | 原画、分层姿态、独立渲染帧和程序特效按遮挡顺序合成。局部动作在运镜之前，屏幕层在运镜之后 |
| 自然度复核 | [audit](../avs/motion_review.py) · [Tracker](../avs/art/trajectory.py) · [Trial](../avs/art/ablation.py) | 区分表演规律、实际像素运动与主观判断。保留原始对照、未测项和决定 |

### 标注与决定

[场景和动作数据](../examples/window/direction.json)的版本为 1。每个画面 ID 对应一张对象清单，复用同一底图时，只需为新镜头重新写决定。对象语义、因果和艺术取舍由创作者或看过原画的 Agent 标注。没有自动语义分割，也不会推测画外人物的行为。

- `kind` 用于将同类对象放在一起复核。`depth` 从 0 的前景到 1 的远景，`box` 是运镜前归一化的左、上、右、下。框用来定位，局部遮挡仍需单独画蒙版。
- `state` 可以是固定参照 fixed、预期位移 mobile、系泊 moored、随外界变化 responsive、表演主体 actor。系泊要写 `anchor`。若同一对象由系泊改成出发，应按两种状态分别建场景条目，画稿资源仍可相同。
- `shots` 与[时间表](../examples/window/staging.json)逐行匹配，校对起帧和画面 ID。除固定对象外，每个对象至少要有一项决定。`keep: false` 表示考虑过并选择不做，保留 `why` 与候选曲线供回看。不要用随手的微动填空。
- `role` 分为 actor、world、camera、accent。`track` 指向镜头内曲线。内置 blink、look、breath、tilt 使用同名曲线。依赖关系列入 `requires`，如尾迹依赖行船。支持顺序无关的 JSON，循环和“启用动作却禁用前置条件”会报错。
- 曲线以镜内帧计时。比如 `Blink(15, 2, 0, 3)` 在第 15 帧开始合眼，2 帧闭合后马上用 3 帧打开。另一场戏可以用 `Blink(69, 4, 6, 9)`。只有人物动机成立才安排，别将例子当成通用节拍。

### 环境和合成

先用全片帧设定每个环境的风、雨和光变化。同一空间内按材质选 `wind`、`breeze`、`sway`，分别表示即时风、轻物响应和较重物体的滞后响应。雨停后 `runoff` 按较慢速度下降。水面相位跨镜连续，`travel(start,n)` 给出镜内水流累计位移。跨时空的记忆镜头可以有自己的环境。室内遮挡后要区分人物和窗外，不要把雨画到人物脸上。

`Compositor` 只接收受信 Python 传入的底片函数和 `Layer`。场景 JSON 不能指定脚本。底片可以是静态 BGR 原画，或依据帧号取出的三维、生成式或手绘预渲染结果。图层回调只负责画面，不写文件。调用者要保证同一帧能被重复访问，并给前一镜留足转场后续帧。视差大、要露出新的背面、手脚接触复杂时，应制作独立姿态或预渲染，不宜靠整图形变补齐。

## 做减法审片

先描述观众在等什么。保留机位、音轨、光线、时长和其他层，逐次开关一个动作。下面的试验只改变第二镜里的眨眼。

~~~python
from examples.window.study import make
from avs.art.ablation import Trial, difference

movie = make()
test = Trial(2, "blink", 0, 64)
changes = [(n, difference(a,b)[0]) for n,a,b in test.pairs(movie.plan, movie.render)]
assert any(pixels for _,pixels in changes)
assert "blink" not in movie.plan.by_start[96].active()
~~~

试镜号从 1 开始，镜内区间为左闭右开，返回全片帧号。若关闭一个动作也会关掉其它启用的依赖项，单项试验直接拒绝。可以把同一物理过程的船身、倒影、尾迹绑定为一个绘制动作。逐帧差分只能说明发生了变化，不能说明更好。看完原速片段，记录保留、减掉或重做的理由。最好再随机交换左右侧，请没看过制作意图的人指出主体和画面变化。

## 将测量绑定到那一版成片

静态检查会指出预期行进却没有驱动的对象、反复在相近时间开始的动作、每次都使用的表演能力、重复过冲和常数轨道。默认以 0.2 秒检查首次动作时机，三次及以上触发提示。讲解片的精确等速、舞蹈的重复和有意的停顿按表达目的复核。

对移动物体，使用原始画稿模板和 `camera` 返回的实际运镜矩阵，在多处稳定画面调用 `Tracker.locate`。跳过遮挡和叠化。比较不同尺度的竞争匹配，画外目标不参与。用 `travel` 汇总时，弱纹理、竞争目标、单次跳点、可靠样本过少应保留未知。近似刚体可用这种方法，变脸、出入画和大幅转身要另选证据。平移和缩放之外的相机需要单独标定。

需要命令行复验时，在采样前后用 `identity(staging, direction, movie)` 对照输入。保存包含 `identity` 和 `observed` 的 JSON，后者按一基镜号、对象 ID 存放测量结果。用 `--movie TAKE.mp4 --evidence MEASUREMENT.json` 同时传给 `avs.motion_review`。错配会被拒绝。指纹用于避免拿错版本，不能认证测量者或替代人工看片。没有观测时检查结果会列出 `unmeasured`。
