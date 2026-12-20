# M6 本机工作台与 Agent 接入

同一工作区只运行一个服务。工作台、Python SDK、MCP 共享工程清单、任务 ID 和结果。运行环境沿用仓库的 Python、FFmpeg 和 ffprobe。无需联网、模型密钥或云队列。

## 打开工作台

使用含样片的演示包时，解压到可写目录，在根目录启动 `studio.pyw`，然后打开启动日志给出的本机地址。Windows 可用关联的 pythonw 双击启动。启动器不会打开浏览器或设置开机自启。使用其他端口或自建工作区时，参考下面的命令。两个入口选用一个。

源码不带成片。以下示例在仓库根目录执行，使用未占用的文件名和工作区。

```console
python -B -m avs build examples/cuts.json first.mp4 --cache outputs/first-cache
python -B -m avs register outputs/my-studio examples/cuts.json --id cuts --title "测试剪辑" --category "练习" --preview first.mp4
python -B -m avs serve outputs/my-studio --port 17946
```

- 左侧选择工程。中间默认静音，点击镜头定位到起始帧，时间码格式为分、秒、帧。底部滑杆可逐帧定位。
- “质检”检查登记的样片。“渲染新版本”执行分镜构建，复用有效缓存。“按简报制作”只在登记了导演输入时可用，执行 M5 的有界改稿流程。演示包的示例工程带有本地选片和复核记录。
- 右侧点击任务查看状态、质检提示或成片。工程样片保持原样。成功的新版从任务详情预览和下载。
- 关闭网页不会停服务。使用 `python -B -m avs stop outputs/my-studio` 请求停止，演示包将路径替换为 `outputs/studio`。当前任务结束后退出。等待原实例退出，再次启动即可恢复队列。

## Python SDK

在仓库根目录或已安装本包的 Python 环境中运行。先启动上面的服务。

```python
from avs import StudioClient

studio = StudioClient(port=17946)
project = studio.projects()[0]
job = studio.submit(project["id"], "build", "demo-001")
receipt = studio.wait(job["id"], timeout=300)
print(receipt["state"], receipt["result"])
```

同一工作区内为每个新意图指定独立的 `request_id`，长度 1–64，仅用 ASCII 字母、数字、下划线和短横线。超时后优先用 `studio.job(id)` 查询。若没有收到 ID，可使用原参数和同一请求号重试。更换工程或动作时复用请求号会被拒绝。等待超时不会取消任务。`studio.jobs()` 返回最新 100 条，`studio.cancel(id)` 只能取消排队中的任务。

剪辑台的历史版本单独按项目查询，最多展示该项目最近 100 条可播放的成功导出。其他工程的任务和质检记录不占用名额。切换样片阶段时，下载链接也会重置。原任务仍可在工作台队列中查看。

## MCP

客户端通过 stdio 启动下列命令，工作目录设为仓库根目录。按需把解释器改成绝对路径，Windows 桌面宿主可用带标准流重定向的 pythonw.exe。桥接进程退出不影响服务。此项目不会修改全局客户端配置。

```console
python -B -m avs mcp --port 17946
```

| 工具 | 参数与用途 |
| --- | --- |
| `avs_projects` | 空对象。先检查工程的 `id` 和 `actions` |
| `avs_submit` | `{"project":"pulse","action":"build","request_id":"agent-001"}`，返回任务记录 |
| `avs_jobs` | 空对象。读取最近的任务 |
| `avs_job` | `{"job_id":"<32 位任务 ID>"}`，读取详情 |
| `avs_cancel` | `{"job_id":"<32 位任务 ID>"}`，取消排队 |

接入时以 `tools/list` 的参数定义为准。仅当状态为 `succeeded` 且包含 `result.media` 时才能通过本机服务下载新版。将相对地址拼到当前服务根地址，下载后对照 `result.sha256`。质检任务只返回报告。`needs_review` 表示需要人工复核，禁止自动交付。失败或中断时先检查已有输出，确认是否需要新一轮。

## 工作区和限制

工作台只展示 `studio.json` 中明确登记的工程。单独交付 MP4、把文件放进 `outputs`、登记不带预览的工程都不会自动生成可播放样片。默认本机工作区为 `outputs/studio`。渲染与检查通过后，将需要回看的作品登记一次。试帧、临时输出和失败稿留在各自制作目录。

`register` 复制引用的片段和音轨，拒绝重复工程 ID。提供 `--preview` 时先用 AVS 的媒体摘要校验样片，再抽取封面和每镜缩略图。至少 4 镜、平均镜长不超过 2 秒且不超过 4096 帧的工程会尝试顺序批量抽图。目标帧时间异常、批量提取失败或缺图时改回逐点定位。可用 `--poster-frame 196` 指定从零开始的有效画面帧。不提供预览时仍能构建新版。

### 交付到本机工程库

已有 AVS 工程和对应预览时，直接登记。可先通过 `StudioClient().projects()` 核对是否已有同一版本。导入后用同一接口按 ID 核对镜头数、预览地址和封面。在工作台左侧选片，也可以在本机服务地址后加 `/#demo` 打开指定 ID，将末尾的 `demo` 换成本次登记的 ID。

~~~sh
python -B -m avs register outputs/studio path/to/project.json --id demo --title "示例工程" --category "示例" --preview path/to/finished.mp4 --poster-frame 0
~~~

### 只有成片，或字幕在 AVS 之后压制

用 [avs.master](../avs/master.py) 在新目录中建立可剪辑工程。父目录需已存在。已知原始切点时可传按升序排列的起帧，一定包含 0。省略 `--starts` 时整片按一镜登记。以下示例要求成片长于 240 帧。

~~~sh
python -B -m avs.master finished.mp4 outputs/import-01 --starts 0 96 240
python -B -m avs register outputs/studio outputs/import-01/project.json --id demo-master --title "示例工程 · 定剪" --category "示例" --preview outputs/import-01/preview.mp4 --poster-frame 96
~~~

- 接受从零开始、方形像素、未旋转、整数恒帧率的 H.264 8 位 4:2:0 MP4。支持无音轨，或单条 48 kHz 立体声 AAC 音轨。含独立字幕等额外轨道的文件请保留原件，单独准备符合要求的观看版。
- 原片作为画面素材。预览只重封装，逐轨核验压缩数据和编码初始化信息，容器摘要会变化。编辑用音频按画面时长解码为 PCM WAV。片中压制的字幕保留为像素，无法从它恢复图层。需要原始素材、原始分轨或无字工程时，另登记带源文件的版本。
- 首页按登记时间倒序排列，打开页面、回到标签页、点击工程库刷新按钮或前台定时刷新时都可读取追加项目。刷新列表保留当前播放进度。页面只观察已登记的条目，不扫描私有素材文件夹。
- 网页轮询工程、队列和剪辑视图时用 ETag 确认是否变化。304 仅复用当前页面已有的数据，服务重启后全量刷新。每次查询工程清单仍校验既有条目。SDK 和未传条件头的请求仍返回完整 JSON。

`studio.json` 是版本 1 的工程登记表，最多 64 项，文件上限 1 MiB。新登记超限时会保留原清单，可缩短标题或改用新工作区。路径相对工作区，用正斜线。需要接入 M5 时，停服后按下例为工程补充 `production`，准备[导演工作流](director.md)所需的本地素材和文件。决策与复核文件按需提供。组件媒体路径相对素材目录清单所在文件夹。

```json
{
  "version": 1,
  "projects": [{
    "id": "spokes",
    "title": "辐条采样演示",
    "category": "几何演示",
    "project": "project-spokes/project.json",
    "preview": "project-spokes/_studio/preview.mp4",
    "production": {
      "brief": "project-spokes/production/brief.json",
      "catalog": "project-spokes/production/creative.json",
      "decisions": "project-spokes/production/creative-choice.json",
      "critique": "project-spokes/production/reviewed.json"
    }
  }]
}
```

- 服务仅监听本机 IPv4 回环地址，检查 Host、来源和请求格式。只在可信单用户设备上使用。本机进程可以访问服务，没有多用户身份认证。不要转发端口、挂反向代理或载入不可信工作区。
- 首次加载和追加时计算输入摘要，执行前再次核对。运行中只接受在清单尾部新增的完整条目。已有工程改稿请登记新 ID。若直接改动或重排登记表中的已有项，要在队列空闲时重启服务。旧排队任务的输入摘要失配会导致失败，查看原任务后再决定是否发起新请求。
- `.avs-studio/` 保存 SQLite 队列、缓存和 `exports/<任务 ID>/`。同一工作区串行执行任务，最多 32 条排队及运行中任务，构建时最多并行两镜。正常停服保留排队任务。异常退出后遗留的运行中任务标为 `interrupted`，不会自动重做。
- 本版本只调度已登记的本地视频工作流。三维源工程、配音、动效等仍按各样例的源制作流程生成。工作台不运行任意命令，不负责远程渲染、付费调用或发布。

## M10 分轨编辑与阶段预览

登记时可在 `--preview` 之外选传 `--voice VOICE.wav --music MUSIC.wav --sfx SFX.wav`，各自从全片零点起、覆盖全片、48 kHz、16 位单声道或双声道。只提供部分分轨时，导出只混合所提供的分轨。没有分轨就沿用工程原声。已混好的侧链、响度处理和限幅不会自动套到独立轨，先核查增益，交付前再做[实测](inspect.md)。

打开剪辑台，拖动时间轴或逐帧定位，区间按零基 [入点,出点) 计算。循环播放只影响预览。默认静音，分轨的静音、独听、音量会参与导出。点击导出后版本记录里可以回看。选区与增益随任务写入 SQLite，未提交的本页草稿刷新后会丢失。对长录音建议先分章，浏览器会把各分轨完整解码到内存。

需要边做边看时，让编辑页停在初始工程，例如 `/edit.html?id=demo`。每个完成自检的阶段用新的 ID 登记项目与样片，按下列命令切换当前预览，编辑页定期检查更新。选区和混音随版本切换重置。旧版本的排队任务仍按提交时的输入检查。已登记文件应保持不变。

~~~sh
python -B -m avs register outputs/my-studio next/project.json --id demo-v2 --title "第二镜完成" --preview next/take.mp4
python -B -m avs.stage outputs/my-studio demo demo-v2 "前两镜已完成"
python -B -m avs.stage outputs/my-studio demo demo "回看原版"
~~~

切换只更新本机预览指向，不上传媒体。首个工程必须已载入。预览是已核验的阶段文件，不显示正在写入的半成品。原项目的详情与样片入口保持原版本。
