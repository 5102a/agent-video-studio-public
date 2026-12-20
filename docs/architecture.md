# AVS Architecture

Agent Video Studio is a local, editable video assembly toolkit. It separates
creative source work from deterministic timeline execution so shots can be
edited without rewriting the assembly engine. Projects describe data, not
shell commands or arbitrary code. The core does not call models or hosted
services.

## Layers

| Layer | Responsibility | Main entry points |
| --- | --- | --- |
| Source and shot preparation | Create or review edit-ready pictures and sound with local or trusted tools | Source scripts, optional recipes and project skills |
| v1 project compiler | Validate JSON and compile stable shot IDs, absolute markers and durations into half-open frame ranges | `avs.project.plan`, `python -B -m avs plan` |
| Local media adapter | Render/verify MP4 and optional audio/captions with FFmpeg and ffprobe; hash inputs and publish new files safely | `avs.media.render`, `avs.media.verify` |
| Production helpers | Cached builds, recovery journals, technical review, inspection and editorial workflows | `python -B -m avs build/status/review/inspect_take/...` |
| Local workbench | Local-only HTTP service, Python SDK and stdio MCP bridge for a trusted single-user workspace | `avs.studio`, `avs.client`, `avs.mcp` |
| Verification | Unit/integration tests, documentation drift checks and optional local preflight helpers | `tests/`, `tools/harness_check.py` |

The [v1 project contract](project.md) is the stable reference for project
inputs and render/verify behavior. The [production guide](production.md) and
[studio guide](studio.md) describe optional workflows that build on it.

## ADR 001 · 分开创作和执行

采用可信源工程 → 本地预渲染 → MP4/WAV → 工程计划 → 合成 → 回读。Agent 在外部工具中制作镜头。Python 包只接收媒体和严格校验的 JSON，不从数据执行脚本、插件、命令行或 URL。引擎交接时需要固定画幅、帧率、可用帧数与起帧。好处是仅有 FFmpeg 的机器也能改剪，代价是引擎内部编辑需要回到源文件。

## ADR 002 · 用帧定义剪辑边界

在 avs/project.py 将稳定镜头 ID、相对长度、绝对标记、素材入点编译成半开帧区间。每个绝对边界独立换算成字幕毫秒和音频采样位置。v1 支持一条顺序画面轨、一条混好的音轨和一条随镜头的字幕轨。教学换页可以重排相对时长，MV 可以引用节拍标记，三维场景保留原生模型与绑定。多层叠加或变帧率需另提设计并补反例。

## ADR 003 · 交付以可复查的证据为准

avs/media.py 将规范化计划与引用媒体的哈希写入摘要，输出到新文件前解码检查。素材重名替换会使旧验收失效。工程版本、源码版本和渲染环境仍需分别记录。保持测试和手工抽帧两类证据，不将自动验收等同于艺术质量结论。

## ADR 004 · 本地优先，公开前门禁化 CI

日常验证留在本地，避免普通修改消耗云端分钟数；主分支合并依赖本地可复现证据与独立复核。为满足公开前门禁，仓库内的 Linux workflow 定义 `pull_request`、推送 `main` 与 `workflow_dispatch` 触发，含测试矩阵、安全扫描与 SBOM 作业，使用只读权限、固定提交的 Action 和超时；私有 Free 仓库的 Actions 实际启用与必需检查配置属于平台侧待办（见 [docs/branch-protection.md](branch-protection.md)），未回读前不声称已生效。工作流开关与仓库文件分开管理，未启用或未验证的作业不应设为必需检查。专业引擎和平台专项验收留在对应本机环境。

## ADR 005 · 本机分层缓存与恢复

保留一次性渲染路径，另设 [build 与 status](production.md)。源任务与剪辑镜头分离，耗时引擎由明确的 Python 配方调用。镜头只缓存规范化画面，音频与字幕在合成时加入。按内容摘要和工具链区分任务，按回执恢复。配方升级影响输出时须升级相应的 recipe 版本。

已完成任务可以复用，执行中的任务重新开始。远程渲染和自动发布留待独立验证。

## ADR 006 · 角色与剪辑分开管理

[三维资产清单](cast.md) 仅声明版本、参数与引用，剪辑表决定帧边界，可信配方将动作和机位标识映射到原生工程。局部覆盖按镜头拷贝，每镜只计算自己使用的资产依赖。保存绑定和关键帧供后续手工修改。

## ADR 007 · 判断和执行分离

AVS 只读取结构化创作需求与本地组件。把能验证的筛选和时长交给程序，把歧义选择和图文关系留给导演或评审。选片提案绑定输入指纹与入选素材摘要，创意复核另绑定成片摘要。没有足够证据时保留结果等待审阅，禁止自动发布。

## ADR 008 · 统一任务入口

本机服务持有唯一工作区写锁。网页和 Python SDK 调用同一 HTTP 接口，MCP 通过 SDK 转发请求。登记时只复制明确引用的输入，网络请求只传工程 ID、动作和请求号。执行前校验版本，结果写入独立任务目录。工作区、任务和媒体分开保存，客户端断开不会终止制作。保持本机单用户范围，暂不引入远程工作节点和公网鉴权。

## ADR 009 · 开放范围与可复核审批

公开仓库只包含框架、代码和明确获准发布的文档与示例。个人素材、录音、生成媒体、私有数据和凭据不随仓库发布。测试使用合成或权利明确的输入，输出和缓存留在本地。许可证与第三方声明随分发保留；公开或扩大公开范围前须完成敏感信息、历史和制品扫描，并由独立评审给出结论。
