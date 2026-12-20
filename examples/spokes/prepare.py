"""Split the reviewed Spokes master into a local component library."""
import argparse
import json
import shutil
from pathlib import Path

from avs import direct
from avs.cache import new_project
from avs.media import _run

HERE = Path(__file__).resolve().parent


def prepare(master, soundtrack, output):
    master = Path(master).resolve(strict=True)
    with new_project(output, master) as folder:
        media = folder / "media"
        media.mkdir()
        shutil.copyfile(soundtrack, media / "score.wav")
        catalog = json.loads((HERE / "catalog.json").read_text(encoding="utf-8"))
        for i, key in enumerate(("paradox", "spacing", "delta", "summary")):
            start = i * 120
            _run("ffmpeg", "-nostdin", "-n", "-xerror", "-protocol_whitelist",
                 "file", "-f", "mov", "-i", master, "-vf",
                 f"trim=start_frame={start}:end_frame={start+120},setpts=PTS-STARTPTS",
                 "-an", "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p",
                 media / (key + ".mp4"))
        # A separate fault-injection catalog deliberately prefers a held diagram.
        _run("ffmpeg", "-nostdin", "-n", "-xerror", "-i", media / "delta.mp4",
             "-vf", "trim=start_frame=48:end_frame=49,setpts=PTS-STARTPTS,"
             "tpad=stop_mode=clone:stop=119", "-an", "-c:v", "libx264", "-crf", "0",
             "-pix_fmt", "yuv420p", media / "hold.mp4")
        shutil.copyfile(HERE / "brief.json", folder / "brief.json")
        for test in (False, True):
            if test:
                catalog["components"]["hold"] = {
                    **catalog["components"]["delta"], "description": "Held-frame fault injection for review only",
                    "priority": 20, "path": "media/hold.mp4",
                }
            name = "exercise" if test else "catalog"
            path = folder / (name + ".json")
            path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
            board = direct(folder / "brief.json", path)
            # The editor supplies an explicit decision for this brief's opening tie.
            # Leave it unresolved for any changed brief until a new proposal is reviewed.
            decision = json.loads((HERE / (name + "-choice.json")).read_text(encoding="utf-8"))
            if decision["fingerprint"] == board["fingerprint"]:
                direct(folder / "brief.json", path, decisions=HERE / (name + "-choice.json"))
                shutil.copyfile(HERE / (name + "-choice.json"), folder / (name + "-choice.json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("master", type=Path)
    parser.add_argument("soundtrack", type=Path)
    parser.add_argument("output", type=Path)
    prepare(**vars(parser.parse_args()))
