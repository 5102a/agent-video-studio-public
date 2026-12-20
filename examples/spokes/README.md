# Spokes: Temporal Aliasing

20 seconds at 24 fps, in four shots of 120 frames each. Twelve equally spaced, identical spokes repeat every 30°; a forward turn of 27° per sample is visually equivalent to a reverse turn of 3°. The ending compares continuous motion with sampled motion in slow motion. Red and blue spokes are explanatory markers.

## Prepare media from local source

Requires installed HyperFrames, FFmpeg, ffprobe, and Python 3.11+. On Windows, pass the equivalent arguments through the reviewed hidden launcher. Animation uses only system fonts; review frames after any font substitution. Use a new output directory and create the work directory first. Omit --voices when no narration is needed. For optional narration, run -File examples/spokes/voice.ps1 -OutputDirectory work/voices through the windowless PowerShell 5.1 entry point to synthesize neutral English placeholders with an enabled local voice, or provide four matching WAV files.

~~~sh
hyperframes lint examples/spokes/animation
hyperframes render examples/spokes/animation --output work/master.mp4 --fps 24 --quality high --workers 1 --no-browser-gpu --strict
python -B -m examples.spokes.sound work/score.wav --voices work/voices
python -B -m examples.spokes.prepare work/master.mp4 work/score.wav work/library
python -B -m avs direct work/library/brief.json work/library/catalog.json
~~~

The opening in [brief.json](brief.json) has two qualifying components. The director reveals the illusion first and saves the explanation for the ending. After reviewing the opening with local samples and the brief, fill work/library/catalog-choice.json with the fingerprint returned by direct and the actual SHA-256 of the chosen component. Different renderers or encoders may produce different digests; stale digests are rejected. See the template at [catalog-choice.json](catalog-choice.json). The checked-in `fingerprint` values match the current public brief and catalog; `sha256` remains a prior media digest and must be replaced after copy or rerendering. Do not fake a match.

~~~sh
python -B -m avs produce work/library/brief.json work/library/catalog.json work/normal --decisions work/library/catalog-choice.json --cache cache/spokes --jobs 2
python -B -m avs review work/normal/round-01/project.json work/normal/round-01/video.mp4
~~~

## Fault and creative review

prepare also creates exercise.json, deliberately raising the priority of a held third-shot diagram to test automatic rework without dirtying the normal directory. Switch to exercise.json and exercise-choice.json; the 10–15 second segment should trigger a freeze notice and the second round replaces the third shot. If outlines match while encoding noise differs, detection may vary with the local toolchain.

The delivery bundle also includes a creative review case. In the first master, the third shot had only diagrams and arithmetic. Independent review suggested adding an explanation that helps viewers distinguish adjacent spokes. The animation source in this repository already includes that revision. The bundle keeps both the first and revised components so the same scenario can be retested. Review conclusions apply only to the matching master digest. See the [M5 workflow](../../docs/director.md).
