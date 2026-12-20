---
name: avs-project
description: 创建、迁移或修复 Agent Video Studio 的 v1 工程 JSON，检查素材引用和时间线能否解析。
---

# 维护 AVS 工程

从仓库根目录的 README.md 进入，按 docs/project.md 核对字段。纯色工程可参考 examples/cuts.json，混合素材可参考 examples/wave/project.json。保留旧版 demo.py 的输入，迁移时另存新工程。

1. 核对画幅、帧率和镜头 ID。每镜从 frames 和 until 中选一种时长表达，从 color 和 asset 中选一种画面来源。用相对工程目录的路径登记素材，分开核对视频与音频 ID。
2. 运行 `python -B -m avs plan PROJECT.json`，把返回的 shots 与预期顺序、切点和总帧数逐项对照。报错时给出相关字段、实际值和最小修复。
3. 交付工程路径、变更摘要和计划核对结果。plan 不探测媒体，单列缺失或尚未检查的文件。已有本地素材时按 docs/production.md 运行 `python -B -m avs status PROJECT.json --cache DIR` 预判失效范围。它只检查现有媒体，不追踪未执行的外部源脚本。

已有定剪视频需要接入工程库时，查阅[从成片建立 AVS 工程](../../../docs/studio.md)。先检查现有工程是否匹配成片。可直接登记的优先复用源工程。独立后期的片子用 `avs.master` 在新目录按实际切点生成时间线，按 avs-render 交付到工作台。
