# M5 · 从简报到可复核的成片

运行方式是编程智能体编写简报和镜头，AVS 在本机编排与返工，独立评审者提交具体意见。程序不调用模型服务，不把自然语言指令交给 shell，不自动发布。适合先有一批可用镜头，再从中选材的工作流。新画面由可信制作配方生成。

## 导演分工

| 阶段 | 交给谁 | 输入与产物 |
| --- | --- | --- |
| 创意、事实和叙事 | 导演或主智能体 | 把自然语言目标拆成有顺序、意图、时长权重、标签和可选字幕的 beats |
| 硬条件、排期 | 本地程序 | 按权重分配整数帧，过滤规格和标签，输出候选与依据 |
| 选择有歧义的镜头 | 选片智能体或编辑 | 只读候选，提出选择和说明，绑定输入与媒体摘要 |
| 合成与技术验收 | 本地程序 | [M3](production.md) 缓存、解码、黑场、静帧、静音检测 |
| 画面含义与创作判断 | 独立评审者 | 逐镜核对简报、抽帧和成片，分开记录问题、建议及未查项 |
| 局部返工 | 本地程序 | 按用户允许的轮数从未试过的候选中替换，重新合成与检查 |

## 只读分镜

~~~sh
python -B -m avs direct examples/spokes/brief.json examples/spokes/catalog.json
~~~

[简报](../examples/spokes/brief.json) 和 [组件目录](../examples/spokes/catalog.json) 均为 v1 JSON。输入最大各 1 MiB，拒绝重复键、未知字段和非法标识。beat.weight 默认为 1。先保证每段至少一帧，再按最大余数法分配，余数相同按简报顺序。总帧数固定。motion 默认为 false，只有明确要求持续运动的段落才允许自动处理技术性停顿。

组件是本地预渲染 MP4，使用第一帧起的连续区间。媒体路径相对目录 JSON 所在文件夹，音轨可选 PCM WAV。必须覆盖该段全部标签、同帧率、同比例且长度足够。priority 默认为 0，数值较大者优先。唯一最高项由规则选取。并列时保留所有候选，输出 unresolved，并交由编辑或智能体判断。无可用项时报错，需先补素材。intent 和 description 是判断上下文，未做关键词猜测或向量检索。

## 选片与制作

~~~sh
python -B -m avs produce BRIEF.json CATALOG.json OUTPUT --cache CACHE --jobs 2 --repairs 1 --decisions CHOICE.json
~~~

先 direct，再为需要复核的镜头提交 [选片提案](../examples/spokes/catalog-choice.json)。fingerprint 来自本轮简报和组件目录。choices 使用镜头 ID，每条包含 component、reason，实际制作还需所选 MP4 的 sha256。选片不能绕过硬条件。仅规划时不读取素材。变更后的媒体需要重新看片，不能机械地将旧提案重签。CLI 与 Python API 共用 direct、produce 两个函数。

- 每轮输出独立的 round-01 等目录，内含 project.json、media、video.mp4 和 review.json。根目录中 storyboard.json 记录首次候选和选择，report.json 记录每轮实际选择、缓存结果、成片摘要、耗时和停止原因。
- repairs 限 0–3，默认 1，按重新合成次数计。仅在黑场或静帧可归属到单个要求运动的镜头时自动换片。跨切点、静音、有意停顿、同优先级备选或无备选均停止复核。短于 2 秒的运动要求超出当前静帧检测窗口，不自动判定通过。
- 首轮失败不交付残缺版本。后续轮的素材读取、编码或核验失败时，保留已完成轮次并报告 repair_failed。输出与缓存目录须分离。每次选择全新输出目录，共用相同缓存。
- 退出码 0 对应 ready，未提供创意评审时仅代表技术检查通过。2 对应 needs_review，先看 reason。非法输入或首轮制作异常退出非零。任何状态都不构成外发或发布许可。

## 独立创意复核

使用 --critique REVIEWS.json。文件顶层包含本轮 fingerprint 和 reviews，后者用成片 SHA-256 作键。每条记录包含 verdict、shots 和 reason。pass 与 hold 传空数组，replace 提供一个或多个明确镜头 ID，程序按原资格规则选择备选。技术问题优先，创意意见不能跳过技术门禁。

新版没有对应结论时保留成片并停在 creative_review_required。独立看片后将新结论与旧记录一起传入，在新目录复跑，已完成画面可复用。评审文件由调用方提供，摘要只防止错误套用，不能证明签发者身份或评价真实性。对话中的智能体或人工都可以产生该数据，运行期不隐式发起外部请求。

## 用 Python 生成分镜

```python
import json
from pathlib import Path
from avs.director import direct

board = direct(Path("brief.json"), Path("catalog.json"))
with Path("board.json").open("x", encoding="utf8") as output:
    json.dump(board, output, ensure_ascii=False)
```

[合成示例](../tests/test_shot_advisory.py)给出了完整输入格式。候选排序只影响建议的观看顺序。确认实际画面与使用权后再做选择，不能把排序视为采用授权。

## 可选的并列看片顺序

仅在未决镜头有 2–8 个描述可区分的最高优先级候选、值得比较且已获准外发脱敏文字时，外部助手可运行 `python -I -B tools/shot_advisory.py INPUT.json`。把本轮 direct 的完整 JSON 保存为 board.json。INPUT.json 与引用的 JSON 放在同一目录，若 direct 使用了提案，加上同一份 `"decisions":"choices.json"`。示例中的 a、b 须换成本镜头全部最高并列项的 ID。

~~~json
{"brief":"brief.json","catalog":"catalog.json","board":"board.json","shot":"hook",
 "approved":true,"intent":"看清起始标记","descriptions":{"a":"几何阵列远景","b":"标记从静止开始旋转"}}
~~~

手工改写并检查 intent 和 descriptions，去除路径、身份和私有信息。approved 只记录已有授权。工具重算分镜并核对指纹，不联网。超过 8 项或描述去掉大小写、标点和空格后出现重复时整组跳过，不截断。仅将每条 requests 的 arguments 交给 System One 的 score_levels，逐条保存原请求和原回执到本地数组 `[{"request":完整请求,"reply":原回执}]`，同一批次使用同一模型。回放时给原命令加 `--receipts RECEIPTS.json`。缺账、混批、置信度低于 0.8 或需要复核时放弃建议。按 0–2 分降序，在前一或两项后遇到至少 0.5 分的落差且入围项均达 1 分时，preferred 才列出优先看片项，同分保留原顺序。阈值为试用值。其余按原顺序看片，未决镜头仍留待人工处理。建议不写入提案，仍须人工审片。
