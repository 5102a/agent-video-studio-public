# M9 本地混音

在仓库根目录用 Python 3.11+ 和 FFmpeg 6+ 试听[合成示例](../examples/studio12/music.json)。六小节 4/4 拍，120 BPM，全长 12 秒。下面的命令生成音频文件，不自动播放。

~~~sh
python -B -m avs.sound examples/studio12/music.json examples/studio12/take-01.wav
~~~

也可以调用 `avs.sound.mix(manifest, output)`，两个参数均为 Path。输出选用支持硬链接的目录和全新文件名。将生成的 48 kHz 双声道 16 位 PCM WAV 作为 [AVS 工程](project.md) 的 audio 素材。

## 混入人声

将以下 JSON 与 speech.wav、bed.flac 放在同一目录，按实际片长修改 duration。

~~~json
{
  "version": 1, "duration": 12, "duck_db": -12, "peak_db": -1, "lufs": -16,
  "tracks": [
    {"role":"voice", "path":"speech.wav", "start":0.5},
    {"role":"music", "path":"bed.flac", "gain_db":-6, "fade_in":0.2, "fade_out":0.4},
    {"role":"sfx", "events":[{"kind":"click", "start":0.1, "duration":0.06, "gain_db":-12}]}
  ]
}
~~~

- UTF-8 JSON 上限 1 MiB。必须提供 version 1、正时长 duration 和 1–32 条 tracks。时间单位为秒，按最接近的采样帧对齐，最长 1800 秒；显式传入 `--longform`（或 `longform=True`）时上限提高至 3600 秒，并在回执与 stderr 提示临时浮点空间上界预算。音轨从 start 开始，默认从零开始。短轨补静音，音乐和音效超时裁尾，配音超时直接报错。淡入淡出时长各自不得超过裁尾后的有效音轨长度。
- 每轨必须提供 role 和一种来源。path 支持清单目录内的 WAV、FLAC 或 MP3 相对路径，使用正斜杠。events 支持 1–4096 个可重叠事件。轨道和事件的 gain_db 默认 0，范围 −96 到 +24。
- 事件必须指定 kind 和 duration。可用 kick、hat、snare、click、ambient，以及音高类的 note、pluck、bass、keys、bell、pad。音高类接受 MIDI 音高 note（0–120，默认 60）。起点相对所在轨道，可填 start 秒数或 beat 拍数，从零开始。全局 bpm 默认 120，范围 20–300。seed 为无符号 32 位整数，默认 0，同一环境、清单和种子可重现噪声。
- 每轨可加 room（0 到 1，默认 0），控制短时反射。留足尾音空间，所有声部仍受总时长限制。
- 人声信号驱动音乐侧链压缩，duck_db 控制最大衰减量（−48 到 0，默认 −10，0 关闭），音效独立。可选 lufs（−50 到 −5）使用 FFmpeg 单遍 loudnorm，短片与瞬态素材可能偏离目标。最后按 peak_db 限制采样峰值（−24 到 0，默认 −1），必要时等比例降低整段音量。
- JSON 回执中的 frames 是每声道采样帧数，peak_db 是成品采样峰值 dBFS，静音为 null。lufs 记录请求的目标值，省略时为 null。混音使用临时浮点文件，每分钟每条完整轨道约需 23 MB，另留空间给混音和成品。
