# Beacon · Lighthouse Lighting Study

A synthetic 30-second lighting study set on a stylized harbour. Two abstract performers lift a small glowing prop as the shoreline lamps light up again.

The clip is 30 seconds, 1280 × 720, 24 fps, and linear. Each performer is built from rigid parts and six bones, with eye scaling for blinks. Palm coordinates drive the prop's starting point. Distant hills and the town use layered scenery in 3D space, while the performers, prop, and camera move in three dimensions. Mouths are fixed expressions; there is no lip sync.

## Shots

Each shot is 120 frames. Edit timing starts at zero; Blender projects start at frame 1.

| Time | Shot ID | Camera and action |
| --- | --- | --- |
| 0–5 s | dusk | Push in on the pair as harbour lamps fade and the figures turn |
| 5–10 s | find | Close shot of the round figure as it raises a hand and reveals the glow |
| 10–15 s | reply | Reverse shot of the square figure with a nod and a gesture |
| 15–20 s | lift | Return to the pair as both hands meet and the glow rises |
| 20–25 s | rise | Follow the rising glow as small particles orbit it |
| 25–30 s | dawn | Pull back as the figures look up and the shoreline lights return |

The score is a procedurally synthesized 96 BPM instrumental with surf, a power-down hum, and wind. Each pair of bars spans one shot. Captions live in the MP4 mov_text track and can be enabled in the player.

## Read-only preflight and edits

Run from the repository root with Python 3.11+. Parsing alone needs neither Blender nor media files.

~~~sh
python -B -m avs cast examples/beacon/project.json examples/beacon/cast.json
~~~

Shot entries live in [cast.json](cast.json), and timing bounds are read from [project.json](project.json). Changing one performer's params affects every shot that uses it without a local override. To try a colour, add the field below to shots.reply in a copy of the cast file while keeping its existing uses, camera, and action.

~~~json
"overrides": {"moss": {"color": "#C294FF"}}
~~~

Use the override only for incremental rebuild checks; the default cast stays unchanged. Raise version whenever a performer contract or rig changes. This example's two rigs drive the left and right hands, so changes to the cast or actions must be made together with the [production recipe](produce.py) and [scene](scene.py).

## Reproducible production

After reviewing the scripts, use local Blender 5.2, FFmpeg, and ffprobe. Blender launches from PATH by default; you can also pass --video-agent PATH_TO_VIDEO_PY to use a reviewed local VideoAgent entry point. Windows automation uses the hidden-process launcher.

~~~sh
python -B -m examples.beacon.produce outputs/beacon-01 --cache cache/beacon --jobs 2 --blends
python -B -m avs review outputs/beacon-01/project.json outputs/beacon-01/beacon.mp4
blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python examples/beacon/check_blends.py -- outputs/beacon-01
~~~

Choose a new output directory each time. Pass a revised cast with --cast PATH. Source shots render in order; --jobs only parallelizes AVS edit shots. --blends also exports six editable .blend files with cameras, rigs, and animation keys, without running external scripts. Exported projects are regenerated even when video hits the cache. If you edit a .blend, export its media separately and refresh the project; the source recipe does not read hand-edited .blend files.

## Optional offline voice

On a Windows host with a local enabled speech voice, [voices.ps1](voices.ps1) can synthesize six neutral placeholder WAVs. Run it through the windowless PowerShell 5.1 launcher with -File examples/beacon/voices.ps1 -OutputDirectory outputs/voices-01. Keep reviewed dialogue separate from the score. Other platforms can supply their own recordings named 01.wav through 06.wav, placed at the millisecond cues in [dub.py](dub.py) and checked for duration.

~~~sh
python -B -m examples.beacon.dub outputs/beacon-01 outputs/voices-01 outputs/voiced-01 cache/beacon
python -B -m avs review outputs/voiced-01/project.json outputs/voiced-01/beacon.mp4
~~~

The voiced version reuses the picture, captions, and cast list while keeping a separate mixed WAV. If the dialogue changes, update the edit, voice lines, and cue times together and save a new version. Production and review stay local; publishing is out of scope.
