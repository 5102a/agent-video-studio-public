# AVS 工程验收

当前维护 main，尚无受支持的发布分支。基线为 Python 3.11+、FFmpeg 6+（含 libx264 和 ffprobe）以及支持硬链接的可写本地卷。Linux CI 使用 Ubuntu 24.04 的系统工具链。Windows 按下文独立验收。记录实际版本，不能从一次绿灯推断所有版本组合都通过。

## 从任务到合并

先搜现有 Issue、PR 和验收记录。接口、新渲染器或依赖变更先约定输入、期望输出和失败行为。工程变更与创作稿分开评审，关联对应任务。场景保留可编辑源码，测试用小型合成数据。成片、私有素材、密钥、模型权重和本机配置留在仓库外。

| 影响范围 | 评审重点和证据 |
| --- | --- |
| 文档、示例 | 核对命令、链接、示例与实际接口，注明未运行的步骤。 |
| 场景、渲染、CLI | 运行全量测试，给出最小输入、成功回执和异常输入结果。视觉改动另查首帧、中间帧、末帧、切点及循环衔接。 |
| 文件写入、子进程、依赖、CI 权限 | 在上一项基础上复核覆盖风险、资源上限、凭据和联网范围，附失败用例及回退步骤。优先由独立人员复核，单人维护时单列复核记录和剩余风险。 |

测试与 CI 修改单独提交，说明预期为何变化。对有争议的断言先给最小复现。不得为通过检查而删除断言、跳过用例或放宽权限。PR 记录提交号、平台、工具版本、命令、结果、未验项及脱敏后的必要证据。合并代码不授予上传或发布权限。

## 可重复检查

在仓库根目录运行，系统使用 python3 时替换解释器名。

~~~sh
python --version
ffmpeg -version
ffprobe -version
python -B -m unittest discover -s tests -v
~~~

[Check video / render](../.github/workflows/check.yml) 在 `pull_request`、推送 `main` 与 `workflow_dispatch` 时运行，包含 Python 3.11（`.[art]`）与 Python 3.12（`.[art,dusk]` 加约束文件）矩阵；日常验证仍先在本地完成，私有仓库的云端额度与启用状态由平台侧确认，未验证前不声称 CI 已通过。工作流保留只读权限、固定提交的 Action 和超时。核心测试只用标准库和本地 FFmpeg 工具链，真实编码再解码。缺少可选绘制依赖时，测试会列出相应的跳过项。修改绘制模块时，在本地装有对应依赖的环境补跑并核对结果。测试不下载素材，不调用 GPU 或托管服务，不上传成片。安全扫描与 SBOM 作业见 [Security workflow](../.github/workflows/security.yml) 和 [docs/security-hardening.md](security-hardening.md)；分支保护与平台待办见 [docs/branch-protection.md](branch-protection.md)。

### Windows 独立验收计划

涉及路径、进程、编码、打包的变更及发布候选，在 Windows 本地 NTFS 卷上用同一提交复测。

1. 使用无密钥的独立目录和受信的工具链。优先用 Python 3.11 验证最低版本，记录具体 Windows 和工具版本。使用隐藏进程入口捕获输出。
2. 执行上方全量测试，核对测试数及失败、跳过情况。另在含空格的目录下用全新文件名运行下列短片检查。

~~~sh
python -B demo.py examples/palette.json "review take.mp4"
ffprobe -v error -count_frames -show_entries stream=codec_name,avg_frame_rate,nb_read_frames -of json "review take.mp4"
~~~

预期回执为 72 帧、24 fps，探测到单路 H.264、24/1、72 帧。用相同目标再运行一次，确认非零退出且原文件哈希不变。检查测试临时文件已清理，只移除本次新建的样片。未执行时写明待验，不能用 Linux 结果替代。

## 主分支与故障处理

建议在首次成功运行后，为 main 配置 PR 合并、记录本地验收证据、禁止强推和删除。单维护者可将必需批准数设为 0，不要将手动工作流设为每次合并的必需状态。此处是配置建议，仓库文件不会启用远端保护。

检查失败先保留脱敏日志，区分环境缺失与行为回归。超时先核对输出和回执，保留已有文件，重试另取新名。合并后确认回归时暂停发布，从最新 main 新建分支，用 git revert 撤销对应提交，关联故障记录，复跑全量测试和受影响平台检查后走 PR。安全问题按 [SECURITY.md](../SECURITY.md) 私下报告。
