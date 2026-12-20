# M11 · 独立审片与有限返工

使用 [M5 简报和目录](director.md) 生成新版本，再为每个不同的成片生成 [检查材料](inspect.md)。以下命令在仓库根目录执行，目录与素材需事先备好。

~~~sh
python -B -m avs.editorial brief.json catalog.json check-01 --cache cache --repairs 1
python -B -m avs.editorial brief.json catalog.json check-02 --cache cache --repairs 1 --critique reviews.json
~~~

每轮在内存中传递刚完成的技术检查结果，生成检查材料前再次核对成片、工程与源素材。独立运行 inspect_take 仍从头验收。新一轮不会继承上一轮检查或人工结论。

默认全程离线。选片并列时传 `--decisions FILE`，并发数用 `--jobs 1` 到 `--jobs 4`，需要检查循环或目标响度可加 `--loop`、`--lufs -14`。每次用全新输出目录，可共用缓存。

1. 以根目录 `editorial.json` 为最终记录。根 `report.json` 只记录 M5 首轮、零返工的原始结果。每轮保留 `round-01/video.mp4`、工程和 `review.json`，以及 `evidence/request.json`、检查报告和小屏拼图。目录移动后请按相对位置找材料。
2. 将本轮 request 和成片交给独立评审者。对照意图检查原片和证据，记录帧号、问题及最小更改范围。另存该轮 `evidence/critique.template.json`，用 request 中的 fingerprint 填入指纹，核对 reviews 的键等于本版 sha256，填写理由与结论。hold 和 pass 的 shots 留空，replace 仅列需替换的镜头 ID。
3. 将同一指纹的逐版意见合并在 reviews 中，用第二条命令重放。未提供新版意见时停在新版，继续独立看片。每次从首版按原顺序重放，计入同一条返工链的预算。请保留此前的 replace 意见，避免又停在首版。
4. 退出码 0 表示技术门禁满足且本版取得有效 pass，2 表示需复核，1 表示制作或输入失败。命令行语法错误由 argparse 报错。结果不授予发布权限。

## 注入独立评审

Python 可传受信任的同步函数 `reviewer`，与 `critique` 二选一。调用方负责接入独立评审者和控制其响应时限。命令行不加载回调代码，工程数据不能配置执行命令。回调与 Python 进程同权限，未提供沙箱。

~~~python
from avs.editorial import editorial

def run_review(brief, catalog, output, cache, reviewer):
    return editorial(brief, catalog, output, cache=cache, reviewer=reviewer, repairs=2)
~~~

回调仅收到当前 request 字典的副本，含指纹、成片摘要、镜头意图与当前选片、检查摘要、未查项及本地文件路径。返回 None 暂停，或返回只含当前版的 M5 意见。以下为保留待复核状态的合法返回值。

~~~python
def pending(request):
    return {"fingerprint": request["fingerprint"], "reviews": {
        request["sha256"]: {"verdict": "hold", "shots": [], "reason": "等待正常速度试听"}
    }}
~~~

技术问题优先，存在 M5 技术发现的轮次不调用评审。技术和创意替换合计最多 `--repairs` 次（0–3，默认 1），仅在原候选中挑未试过的合格镜头。无备选、并列、摘要重复、重做失败、缺意见、意见失效或回调异常均暂停。已生成的版本保留，重复成片跳过重复检查。短于两秒且明确要求运动的镜头不能凭 pass 放行。M11 的额外阈值留给评审者判断，程序无法验证评审人的身份、独立性及实际观看过程。
