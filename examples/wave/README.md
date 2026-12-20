# Pendulum Wave

A synthetic 16-second motion study that verifies whether 2D titles, 3D motion, music and captions can be edited independently. See [DESIGN.md](DESIGN.md) for the visual rules and [project.json](project.json) for the edit list. All paths are relative to the repository root.

| Segment | Frame range | Source |
| --- | --- | --- |
| Title | 0–95 | [HyperFrames intro](intro/index.html) |
| Staggered phase | 96–191 | [Blender pendulums](pendulums.py), source frames 0–95 |
| Wave pattern | 192–287 | The same pendulum array, source frames 96–191, with a second caption |
| Explanation | 288–383 | [HyperFrames outro](outro/index.html) |

The [score](score.py) runs at 120 BPM for eight bars, with segment changes at 4 and 12 seconds aligned to the picture. Thirteen bobs follow a gravity-period approximation with an amplitude correction. Near the end some bobs cross the centerline opposite to their starting direction. The piece is designed for linear playback.

## M3 Production from Source and Continuation

Review [produce.py](produce.py) and the four source files first. Run commands from the repository root. On Windows, call HyperFrames and Blender through a reviewed windowless launcher and replace the paths below with local files. On other systems with PATH configured, omit --video-agent.

~~~sh
python -B -m examples.wave.produce outputs/wave-01 --cache cache/wave --jobs 2 --video-agent PATH_TO_VIDEO_PY
python -B -m avs review outputs/wave-01/project.json outputs/wave-01/wave.mp4
~~~

Use a fresh output directory and keep the cache directory stable. The recipe builds the intro, outro, score and pendulum array, then cuts the shots concurrently. The output directory contains project.json, media and wave.mp4 for independent review. Source files remain in this example directory. The recipe tracks only the four self-contained source files. Add any new external dependency to the signature. Update the AVS_WAVE_TOOLCHAIN environment tag when fonts or the browser environment change. Ordinary cuts over already generated media do not need to start either external engine.

## Use Existing Media

Local demo media lives under examples/wave/media as three MP4 files and one WAV. It is ignored by Git and is not part of the public source snapshot. To change only captions, save a copy of the JSON in the same directory, edit the matching shot caption and render directly without starting Blender or HyperFrames.

~~~sh
python -B -m avs plan examples/wave/project.json
python -B -m avs render examples/wave/project.json wave-new.mp4
python -B -m avs verify examples/wave/project.json wave-new.mp4
~~~

## Rebuild Media from Source

Git does not track generated media. In a separate working copy, create an empty examples/wave/media directory and run the commands after reviewing the sources. Do not rerun them in a directory that already contains generated media. The commands show the tool arguments; Windows automation must pass equivalent arguments through a windowless launcher. Use locally installed tools and download no online assets.

~~~sh
hyperframes lint examples/wave/intro
hyperframes lint examples/wave/outro
hyperframes render examples/wave/intro --output examples/wave/media/intro.mp4 --fps 24 --quality high --workers 1 --no-browser-gpu --strict
hyperframes render examples/wave/outro --output examples/wave/media/outro.mp4 --fps 24 --quality high --workers 1 --no-browser-gpu --strict
blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python examples/wave/pendulums.py -- examples/wave/frames
ffmpeg -nostdin -n -framerate 24 -start_number 1 -i examples/wave/frames/wave_%04d.png -frames:v 192 -an -c:v libx264 -crf 16 -pix_fmt yuv420p examples/wave/media/hero.mp4
python -B examples/wave/score.py examples/wave/media/score.wav
~~~

The reference environment uses HyperFrames 0.10.40, Blender 5.2.5 Cycles CPU, Python 3.12.10 and FFmpeg 9.0. The intro and outro use the local system sans-serif stack; fallback differences on another machine may change text width, so recheck extracted frames. No fonts, software or models are distributed with the package. Rebuilds with a different encoder or platform may produce different file hashes; regenerate receipts from the new media.

## Review

The opening and ending fade intentionally. Inspect frames 95/96, 191/192 and 287/288 plus the motion peaks. Enable captions and check the two lines at 4–8 and 8–12 seconds. After editing text, compare compressed audio and video data for both versions by running the following command on each file.

~~~sh
ffmpeg -v error -i wave-new.mp4 -map 0:v:0 -map 0:a:0 -c copy -f streamhash -hash sha256 -
~~~

With the same environment and encoder settings, two versions differing only in captions produce matching video and audio stream hashes. Cutting still re-encodes and does not enable automatic incremental rendering.
