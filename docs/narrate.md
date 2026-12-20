# M9 分句口播

已有本地角色库时，先看[角色试听、换词和声音设计](voices.md)。`python -B -m avs.voices speak` 使用下方相同的时间线与缓存格式，并为 `provider=cast` 加载逐角色校验的参考声。独立的 `avs.narrate` 入口保留原有的录音和系统语音能力。

在仓库根目录使用 Python 3.11+ 和本机 FFmpeg 6+。Windows 自动化沿用隐藏启动入口。以下示例可替换为本机已安装的系统声线，或提供自有录音，工具不会自动下载或切换声线。

~~~sh
python -B -m avs.narrate examples/studio12/speech.json work/speech-01 --cache cache/speech
~~~

[演示脚本](../examples/studio12/speech.json) 在 0.4、4.4 和 8.4 秒开始说话。每句最多 3.6 秒，保留片头和镜头间的空白。若本机缺少该声线，请换用已安装的 SAPI 声线或提供自有录音。不会自动改用其他声线或在线服务。

## 脚本

下面用两名角色混合演示本地录音与合成。把两个文件放到同一目录，录音命名为 answer.wav。

~~~json
{
  "version": 1,
  "duration_ms": 6000,
  "roles": {
    "guide": {"provider": "sapi", "voice": "LOCAL_VOICE_NAME", "rate": 1},
    "guest": {"provider": "recording"}
  },
  "segments": [
    {"id": "question", "role": "guide", "text": "要看哪个镜头？", "start_ms": 200, "end_ms": 2600},
    {"id": "answer", "role": "guest", "text": "开头那一段。", "start_ms": 3000, "path": "answer.wav"}
  ]
}
~~~

- UTF-8 JSON，最大 1 MiB。全长 1 毫秒至 30 分钟，1–128 个角色，1–1024 句。ID 和单行文本沿用 [AVS v1](project.md) 规则。拒绝重复键、未知字段、字幕控制语法和未注册的 provider。
- 毫秒取整数。按 start_ms 严格递增，end_ms 是最晚结束时间，默认下一句开始或全片结束。窗口不得重叠。原始音频包含的首尾静音也计入时长。超长时会报出句子 ID 和时长，需缩短台词、调整语速或扩展窗口。没有自动裁尾、移位或变速。
- sapi 通过 .NET System.Speech 使用本机已安装的桌面声线；运行前将占位名称换成实际声线。先绑定 WAV 文件，再朗读纯文本。rate 是桌面引擎的整数语速，范围为 −10 到 10，默认 0。
- winrt 使用本机已安装的语音组件，直接读取本地合成的音频流。运行前在本地环境设置 `AVS_WINRT_VOICE_ID` 为本机已安装声线的完整标识（例如 `AVS_WINRT_VOICE_ID=LOCAL_WINRT_VOICE_ID`），不要写入仓库；脚本中的 `voice` 字段是本地标签，用于缓存区分。桥接只按该标识精确匹配本机语音，未设置或匹配不到唯一声线时拒绝执行。rate 取 −10 到 10，按 2 的 rate/10 次方换算为倍速。默认 0 保留系统原速。两种桥接都只传临时文件路径，每句进程超时 45 秒。
- recording 每句提供相对脚本目录的本地 WAV。仅接受 8–96 kHz、单声道或双声道的 PCM16，每句最多 120 秒、64 MiB。拒绝越界路径、全零音频和不完整的 WAV。音频转为单声道后仍需有信号。

## 交付与复用

选择全新输出目录，并将缓存放在与输出目录互不包含的路径。操作成功后 stdout 和 receipt.json 给出相同的 JSON 数据。

| 文件 | 用法 |
| --- | --- |
| narration.wav | 从零开始的单声道 PCM16，48 kHz，每毫秒恰好 48 个采样。作为工程目录内的 audio 素材使用，演示共 576000 个采样 |
| narration.srt | UTF-8 侧挂字幕。以每句实际音频范围计时，终点向上取整到毫秒。AVS v1 内嵌字幕仍按镜头 caption 生成 |
| receipt.json | 脚本与输出文件的 SHA-256、工具版本、各句角色设置、来源指纹、缓存键、缓存状态和单句 WAV 摘要。start_sample 到 end_sample 左闭右开，end_ms 是实际结束时间，deadline_ms 是原窗口上限 |

重排句子时沿用相同缓存。缓存依据台词、角色音色参数、来源指纹、FFmpeg 版本和输出规格来复用单句音频。录音指纹取文件 SHA-256，SAPI 和 WinRT 指纹包含 Windows 版本和桥接脚本摘要；WinRT 还包含 `AVS_WINRT_VOICE_ID` 的 SHA-256 摘要。同名语音包原地升级或切换本机声线标识后请换新缓存目录。命中前检查文件大小与摘要，损坏条目重新生成。失败不会发布半成品，完成的缓存可继续复用。回执、输出和缓存均含台词或语音，保留在可信本机。

## 接入受信任的本地 Python 引擎

~~~python
from avs.narrate import Provider, narrate

def synthesize(text, voice, rate, path):
    # 在调用方预先初始化已审阅的本地引擎 engine。
    engine.write_pcm16_wav(text, voice, rate, path)

receipt = narrate("speech.json", "work/speech-02", "cache/speech",
                  providers={"local": Provider("engine-2/model-8", synthesize)})
~~~

脚本中的角色将 provider 设为 local，并指定 voice。回调负责写入单句 WAV 和限制运行时间。引擎、模型或发音词典更改时同步更新指纹。回调以调用者权限执行，脚本不能指定模块、命令或替换内置来源。工具不判断台词与录音语义是否一致，交付前仍需试听。
