---
name: avs-render
description: 从已有 Agent Video Studio v1 工程本地合成新 MP4，处理缺失预渲染素材、编码失败和输出冲突。
---

# 合成新版本

读 README.md 和 docs/project.md，在仓库根目录运行以下命令，替换工程路径和全新输出名。

1. 用 `python -B -m avs plan PROJECT.json` 确认镜头范围。另查 FFmpeg、ffprobe 和素材可用性。视频须覆盖从 in_frame 起所需的帧数，音轨按工程时长核对。
2. 若素材缺失，查对应样例的本地生成说明，在授权范围内审阅并运行必要的源程序。保留原文件，缺少所需引擎或素材时报告具体依赖，不擅自替换镜头。
3. 运行 `python -B -m avs render PROJECT.json OUT.mp4`。成功后执行 `python -B -m avs verify PROJECT.json OUT.mp4`。超时先核对进程、文件和回执，避免重复渲染。

反复改稿或恢复任务时按 docs/production.md 使用 `python -B -m avs build PROJECT.json OUT.mp4 --cache DIR --jobs 2`，复用同一缓存目录。核对 shots、final 和 warnings。中断后先查看 runs 中的 JSONL、进程和输出摘要，再决定是否继续。若修改了三维或图文源码，先运行对应的已审阅制作配方。

交付成片路径及两次命令的 JSON 核验要点，分开记录编码、验证和实际看片结果。失败时注明阶段、错误与已生成文件。

按 docs/director.md 用 avs produce 制作多轮版本时先查简报、候选和返工预算。退出码 2 时读 report.json 与各轮结果，区分需要选片、无备选、超限和需复审；勿在证据不变时重复消耗预算。

已有工作台时按 docs/studio.md 调用 avs_projects 确认工程和可用动作。用 avs_submit 提交 build、review 或 produce，记录 request_id 和任务 ID。超时先查 avs_job，未收到任务 ID 时沿用原请求号。仅排队中可取消。对照 result.sha256 回读成片。needs_review 和 interrupted 必须先核对留档，不自动重提或发布。

用户要过程预览时按[剪辑台](../../../docs/studio.md)用新 ID 登记已核验的阶段成果并以 avs.stage 更新稳定入口。按[分章构建](../../../docs/chapters.md)合成长片，核对全片采样边界、接缝图与实际听感，保留章工程和缓存。不把临时合片或样片连播放作正式验收记录。

## 本机工作台交付

本项目正式交付的成片也要能在 AVS 工作台直接观看。按[工作台登记流程](../../../docs/studio.md)确认实际工作区，默认启动器使用 `outputs/studio`。先查已有 ID、原片摘要与任务记录。同一版本已登记就复用，新版本另给 ID。保留正式对照和用户要求的版本，试镜、检查用例、失败稿和临时文件不批量入库。

- 已有匹配的 AVS 工程时，使用 `avs register` 配合 `--preview`、`--title`、`--category` 和手选的 `--poster-frame`。给作品选一张能看清题字或关键动作的封面。
- 独立压字、配乐或另行合成的 MP4 先用 `avs.master` 建立预览工程，传入定剪的镜头起帧，再登记它输出的工程和预览。保留原始发布文件，不得给无关工程补写摘要。
- 验收时回读 `StudioClient().projects()`、镜头数量、预览哈希和可访问的媒体路径。交付工作台直达链接及原始文件。工作台入库仅供本地观看，不增加对外发布、签约或上传授权。
