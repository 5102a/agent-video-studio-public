# Pulse

A synthetic portrait music-sleeve study made with Python 3.11+, FFmpeg and ffprobe. From the repository root, use the synthetic Pendulum Wave score. Run the first command only if the score is missing.

~~~sh
python -B -m examples.wave.score examples/wave/media/score.wav
python -B -m examples.pulse.produce examples/wave/media/score.wav takes/pulse-01 --cache takes/cache
python -B -m avs plan takes/pulse-01/project.json
python -B -m avs verify takes/pulse-01/project.json takes/pulse-01/pulse.mp4
~~~

Choose a fresh project directory for each take. Keep the cache directory to reuse the animation, both shots and the final encode. The JSON receipt reports each cache result. Generated media stays local.

The first four bars occupy 192 portrait frames at 24 fps. The two shots meet on frame 96, when the percussion changes. The last second fades out. This is a finite excerpt, with no loop transition.

In produce.py, envelope measures stereo RMS per frame. The center label responds to the current energy. Two mirrored trails replay the preceding two seconds around the record. The strip below shows the entire envelope and playback progress. Edit sleeve to change the design. The cache key includes the script, derived audio, recipe version and FFmpeg build.
