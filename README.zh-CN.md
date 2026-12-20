# Agent Video Studio

[English](README.md)

**Agent Video Studio（AVS）** 是面向编程智能体和开发者的本地、代码驱动视频编排与合成工具。把镜头保留为可编辑的数据或源码，在帧时间轴上组装经过确认的本地媒体，并解码验收生成的 MP4；核心流程无需托管账号、模型密钥或联网服务。

项目采用 [MIT 许可证](LICENSE)。仓库开源范围是框架与代码；个人素材、录音、生成媒体和私有数据不随开源仓库发布。历史许可与外部工具说明见 [NOTICE.md](NOTICE.md) 和 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

[v1 工程契约](docs/project.md) · [架构](docs/architecture.md) · [路线图](docs/roadmap.md) · [生产与恢复](docs/production.md) · [本机工作台](docs/studio.md) · [贡献说明](CONTRIBUTING.md) · [安全](SECURITY.md) · [治理](docs/governance.md) · [兼容政策](docs/compatibility.md) · [支持矩阵](docs/support-matrix.md) · [API 索引](docs/api-index.md) · [依赖与许可证](docs/dependencies.md) · [发布说明](docs/release.md) · [安全加固](docs/security-hardening.md)

## 仓库包含什么

AVS 由小型、可复现的核心和可选本地工作流组成：

- **v1 时间轴核心：** 把 JSON 工程编译为帧区间，调用本地 FFmpeg/ffprobe 合成并解码验收，支持软字幕、可选音频和可复核回执。核心只依赖 Python 标准库。
- **生产辅助工具：** 缓存构建、技术复核、导演规划、参考片分析和声音处理等模块由文档说明。它们已随仓库提供，供本地试制和进阶使用；未纳入 v1 的接口在正式发布前仍可能调整。
- **本机工作台与集成：** 仅绑定本机回环地址的工作台服务、Python SDK 和 MCP 桥接共享一个工作区队列，面向可信的本地单用户环境，不提供远程鉴权。
- **创作资产与示例：** 动效配方、插画辅助和参考资料是构建示例，不包含私有视频、语音、音乐、模型或最终成片。

英文入口 [README.md](README.md) 与本文件保持相同范围和限制。

## 快速开始：合成一个示例工程

在仓库根目录准备 Python 3.11+，以及包含 `libx264`、`AAC`、`mov_text` 的可信 FFmpeg 6+ 与 `ffprobe`，并确保它们位于 `PATH`。核心规划和渲染不需要第三方 Python 包、GPU、账号或密钥。请使用支持硬链接的可写本地目录，并为每次输出选择新文件名。

```sh
python -B -m avs plan examples/cuts.json
python -B -m avs render examples/cuts.json portrait.mp4
python -B -m avs verify examples/cuts.json portrait.mp4
```

`examples/cuts.json` 是 360 × 640、24 fps、48 帧的合成色卡工程。成功渲染会输出 JSON 回执并写出新 MP4；`verify` 会解码检查工程摘要、时序、轨道和源素材哈希。不要复用已有输出名，不需要的生成文件应自行删除。

用同一工程试用本地构建、复核和工作台：

```sh
python -B -m avs status examples/cuts.json --cache cache/demo
python -B -m avs build examples/cuts.json take-01.mp4 --cache cache/demo --jobs 2
python -B -m avs review examples/cuts.json take-01.mp4
```

[生产指南](docs/production.md)说明缓存键、恢复和自动技术复核；[工作台指南](docs/studio.md)说明本地服务、SDK 和 MCP 桥接。`python -B -m avs --help` 可查看当前实现的命令。

## 渲染原始日食示例

原始单镜头示例《日食》长 4 秒：深色月球掠过发光的太阳，薄荷绿轨迹绕行。画面由 Python 逐帧绘制，FFmpeg 在本地编码；无需模型、托管服务或提示词解释器。

```sh
python demo.py eclipse.mp4
```

成功时会报告 96 帧、24 fps，并写出 640 × 360 的无声 H.264 MP4。渲染器在输出目录暂存 RGB 数据，拒绝覆盖已有文件。可编辑源码在 [scene.py](scene.py)，新版本请与首版对照首尾帧。

## 安全的智能体工作流

> 在 `scene.py` 中把薄荷绿轨迹改成相隔半圈的两颗卫星，保留日食和 4 秒循环。输出 `satellites.mp4`，检查首尾帧衔接，并展示源码差异。

执行前请审查生成的 Python：它以本地用户权限运行，不提供沙箱。使用合成输入，保留可编辑源码，并记录动画改动的帧区间、时序和复核证据。[创作流程](docs/creative-workflow.md)与[项目 Skill](.agents/skills)提供可选的智能体操作指引。

## 验证仓库

```sh
python -B -m unittest discover -s tests -v
python -B tools/harness_check.py --json
python demo.py examples/palette.json cuts.mp4
```

测试会实际编码并解码视频。可选的[色卡样例](examples/palette.json)用三个纯色镜头共 72 帧核对切点。该历史 starter 样例有意小于 v1：计划上限为 64 KiB、720 帧和 30 秒；[docs/project.md](docs/project.md) 的 AVS v1 契约上限为 1 MiB、128 镜、30 分钟，子进程限时 300 秒。不要把两套接口混淆。[成片复核](docs/inspect.md)另有可选的最多 12000 帧和每条命令 300 秒限制。

找不到工具时，先在同一环境运行 `ffmpeg -version` 和 `ffprobe -version`。写入失败时检查同名文件、可用空间和硬链接支持。

## 范围、权利与支持

这是开源框架。请勿提交个人素材、私人录音、凭据、本机路径或未获授权的第三方资产；生成或下载的媒体应保留在本地并排除在版本控制外。FFmpeg 是独立系统工具，使用和分发前请确认每个工具与素材的许可及权利。

可复现问题与聚焦建议请使用本仓库的 GitHub Issues 页面；安全问题按 [SECURITY.md](SECURITY.md) 私密报告；决策与维护者角色见 [docs/governance.md](docs/governance.md)。支持范围见 [SUPPORT.md](SUPPORT.md)，变更记录见 [CHANGELOG.md](CHANGELOG.md)。

[贡献说明](CONTRIBUTING.md) · [行为准则](CODE_OF_CONDUCT.md) · [许可证](LICENSE) · [第三方声明](NOTICE.md)
