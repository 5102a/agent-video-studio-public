# M7 动效配方

在仓库根目录使用 Python 3.11+ 和 Pillow。以下示例直接返回 640×360 的 RGB 图像。调用 [recipes.py](../avs/art/recipes.py) 中的函数可以改参数，`draw(style, t)` 使用各配方默认值。每个镜头从局部第 0 帧起算，长度为 N 帧时，取 `t = frame / N`，范围为 `0 <= t < 1`。

## 试做一张图

~~~python
from avs.art import recipes as r

image = r.draw("loop", 40 / 96)
with open("orbit-take-01.png", "xb") as output:
    image.save(output, format="PNG")
~~~

在当前目录选择新文件名。以上示例取 24 fps 四秒镜头的第 40 帧，从零开始计数。连续输出时遍历 `range(96)`，循环播放在第 95 帧之后接第 0 帧。装配进 [AVS 工程](project.md) 前先把帧序列编码为同帧率 MP4，登记为视频资产。

## 15 个可运行示例

下列代码可整段运行，也可以单独取用其中一行。缩略图使用同一相位，便于比较构图。替换英文短词后应检查最宽的一帧，长文本可能超出画幅。

~~~python
from avs.art import recipes as r

t = .42
frames = {
    "reveal": r.reveal(t, text="RISE", stagger=.07),
    "stretch": r.stretch(t, lag=.20, color="#e04325"),
    "morph": r.morph(t, lobes=7),
    "cursor": r.cursor(t, label="Go", click=.40),
    "portal": r.portal(t, sides=8),
    "wipe": r.wipe(t, slope=-.32),
    "particle-type": r.particle_type(t, text="AIR", seed=41),
    "emitter": r.emitter(t, count=640, seed=7),
    "counter": r.counter(t, start=10, end=90, unit="%"),
    "stroke": r.stroke(t, turns=2, color="#177088"),
    "loop": r.loop(t, petals=10),
    "shader": r.shader(t, strength=36, text="WAVE"),
    "trail": r.trail(t, samples=48, span=.35),
    "beat": r.beat(t, beats=(0, .2, .4, .7, .8)),
    "pseudo-3d": r.pseudo_3d(t, layers=12, twist=.18),
}
assert list(frames) == list(r.RECIPES)
assert all(im.mode == "RGB" and im.size == (640, 360) for im in frames.values())
~~~

| ID | 适用场景和控制方式 |
| --- | --- |
| reveal | 逐字揭幕。字形自下向上穿过固定剪裁区，首尾字的启动相差 `(字数 - 1) * stagger`，最后一个字另需 .26 相位落定。 |
| stretch | 方向提示。箭头前沿先行，后沿延迟 `lag` 赶上，取 0 到 .43。 |
| morph | 图形标志。固定角度采样，按圆、圆角方、花、圆的次序连续变形。`lobes` 为正整数花瓣数。 |
| cursor | 交互演示。`click` 同步点击、按钮下沉和波纹。建议 .35 到 .42，为移入和离开留时间。 |
| portal | 空间穿越。旋转的多边形孔逐渐覆盖旧场景，`sides` 至少为 3。 |
| wipe | 昼夜对照。斜线遮罩从左向右移动，`slope` 改变倾斜方向和幅度。与 portal 共用 `_horizon` 的两层画面。 |
| particle-type | 片名聚合。以文字遮罩采样粒子落点，固定 `seed` 可重现散布，约 .62 时全部就位。 |
| emitter | 火花喷泉。`count` 控制密度，初速和出生相位由 `seed` 确定，粒龄直接代入抛物线。 |
| counter | 单指标仪表。数字和刻度共用缓动进度，.85 时到达 `end`。建议短单位和两到三位整数。 |
| stroke | 路径讲解。沿曲线累计弧长推进笔尖，`turns` 调整波数，.93 时闭合。 |
| loop | 无缝循环背景。每个圆心同时公转和径向振荡，`petals` 为正整数。 |
| shader | 屏幕文字后期。仅处理字层，扫描线位移后分离颜色通道，逐像素调色并叠加暗角。`strength` 使用双倍绘制画布的像素。 |
| trail | 运动轨迹。在当前相位之前的 `span` 时段采样至少两次，增大 `samples` 使轨迹更连贯。 |
| beat | 节拍提示。将每个起拍相对镜头的帧号除以总帧数，作为非空 `beats`。脉冲从中心向两侧衰减传播，首尾循环，不生成声音。 |
| pseudo-3d | 产品结构示意。正交投影的方形薄板自下而上叠放，`layers` 为正整数，相邻层相差 `twist` 弧度。 |

## 跳帧检查

同一环境、字体和参数下可比较编码前像素。单次进入或转场类镜头应按动作落点剪切，循环类镜头另看末帧接首帧时速度是否平稳。

~~~python
from avs.art.recipes import RECIPES, draw

for style in RECIPES:
    before = draw(style, 40 / 96).tobytes()
    draw(style, 89 / 96)
    assert before == draw(style, 40 / 96).tobytes(), style
~~~
