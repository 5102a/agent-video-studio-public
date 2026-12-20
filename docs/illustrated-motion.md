# 动态插画与导演时间表

[创作流程](creative-workflow.md) → [程序与补画分工](../.agents/skills/avs-motion-design/references/living-illustration.md) → [音乐与换镜决策](../.agents/skills/avs-storyboard/references/music-video.md) → [场景联动与减法审片](natural-motion.md)

源镜头按动作时间表绘制，预渲染为恒定帧率的片段，再交给 [AVS 工程](project.md) 组装。时间表只依赖标准库。绘制示例使用已有的可选依赖组 `dusk`，核心 CLI 无需安装绘图包。

## 先写意图，再设关键帧

以下是一个可直接在仓库根目录运行的片段。第一镜里演员用 9 帧完成一次眨眼，两次起唱都留在同一镜内。第二镜的 12 帧雾化从第 108 帧开始，主音轨不用剪短。

```python
from avs.staging import Staging

timeline = Staging({
    "fps": 24, "frames": 216,
    "shots": [
        {"start": 0, "plate": "portrait", "intent": "听到脚步，迟迟没开口",
         "tracks": {"blink": [[44, 0], [47, 1], [48, 1], [53, 0]]}},
        {"start": 108, "plate": "pier", "intent": "回到渡口，船已经走了",
         "join": {"kind": "mist", "frames": 12}},
    ],
})
shot, outgoing, phase = timeline.at(47)
assert shot.value("blink", 47) == 1
assert timeline.at(108)[1] == shot
assert timeline.at(120)[1] is None
print(timeline.rhythm([0.5, 3.0, 4.6]))
```

- `start` 是零基全片帧，首镜从零开始，后续严格递增。每镜结束帧由下一镜或全片帧数决定，结束帧归下一镜。镜头内每条轨道写作局部帧和值的有序对，局部帧不可重复或越界。关键帧之间平滑插值，区间外保持端值。读取时 `shot.value` 接收全片帧。
- `plate` 是渲染器自己映射的素材 ID。只允许预先注册的素材和动作，禁止把时间表作为代码或路径执行。创作表和 AVS 工程 JSON 分开保存。
- 默认直接切。叠化 `dissolve`、墨迹扩散 `ink` 和雾幕 `mist` 在下一镜内部占用指定帧数。源程序先渲染当前镜头，有上一镜时再用同一全片时间采样上一镜的尾部，调用 `transition(previous, current, shot.transition, phase)`。上一镜的模拟要有足够余量，素材不足就修改剪法。
- `rhythm` 用实际唱句起点（秒）找前后 0.25 秒内的换镜，分别返回靠近换镜起点、转场中点的唱句时间。首帧不算换镜。窗口可调。它提供复查线索，既不自动改时间也不按重合率给美感打分。

## 按层绘制

素材是 uint8 BGR 数组。每帧从原始画稿副本开始，先处理场景坐标内的局部动作，再投影到相机，最后画屏幕空间中的天气或字幕。原画有遮挡就先准备底景。复用代码时需要为新画稿重新标注，不存在自动识别人眼、船舷或伞柄的步骤。

| 模块 | 最小调用 | 必须检查 |
| --- | --- | --- |
| [眼睑](../avs/art/eyelid.py) | `Eyelid(knots, skin, ink).paint(frame, closure)` | 每个眼线点按 x 递增，给上沿、下沿、闭合线 y 和睫毛半径。皮肤取样点、眼线取色点均用像素坐标。闭合量在 0 到 1 之间 |
| [遮罩分层](../avs/art/cutout.py) | `Cutout.prepare(clean, artwork, matte, holdout).paint(frame, pivot, degrees)` | 两张底图同尺寸。蒙版 0 透明、255 不透明。用前景蒙版保留头发和手。旋转轴放在握柄或铰链处 |
| [划桨](../avs/art/rowing.py) | `draw(frame, seconds, x=330, y=470, width=240, direction=1)` | x 为初始船心，y 为水线。船平均每秒前进 0.105 个船长，方向可反转。前景岸线须另作遮挡或让出航线 |
| [飞行与转场](../avs/art/atmosphere.py) | `flight(frame, t, origin=(-60, 150), destination=(1340, 120), seconds=7)` | 屏幕坐标，首鸟从起点到终点用时 7 秒，后鸟有延迟。检查入画、出画和标题避让 |

切点前后、全闭、桨入水、旋转至最大角度都要单独看。对同一帧做顺播、直接跳转和离开后重访的比较。最后按相同音轨、字幕和播放速率比较两个剪法，保留上一版及检测记录。
