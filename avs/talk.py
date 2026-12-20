"""Compile a local, source-anchored presentation into one offline HTML file."""

import argparse
import base64
import io
import json
import sys
import wave
from contextlib import suppress
from pathlib import Path

from .director import _read, _text
from .project import _asset_path, _fields, _id, _number


def _label(text, length, where):
    if len(_text(text, where)) > length:
        raise ValueError(f"{where}: limit is {length} characters")


def _items(value, limit, where):
    if not isinstance(value, list) or not 1 <= len(value) <= limit:
        raise ValueError(f"{where}: expected 1..{limit} items")
    return value


def _recording(root, name, budget):
    _asset_path(name, "audio")
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("recording must be a local file inside the input directory")
    with path.open("rb") as stream:
        data = stream.read(budget + 1)
    if len(data) > budget:
        raise ValueError("recordings exceed 16 MiB")
    # Repack PCM only. Omit metadata and bytes after the declared data chunk.
    clean = io.BytesIO()
    try:
        with wave.open(io.BytesIO(data)) as src:
            channels, width, rate, frames, _, _ = src.getparams()
            if (channels not in (1, 2) or width != 2 or not 8000 <= rate <= 96000
                    or not 1 <= frames <= rate * 120):
                raise ValueError("use 1 or 2 channels, 16-bit PCM, 8..96 kHz, up to 120 s")
            pcm = src.readframes(frames)
            if len(pcm) != frames * channels * width:
                raise ValueError("incomplete recording")
            with wave.open(clean, "wb") as dst:
                dst.setparams(src.getparams())
                dst.writeframes(pcm)
    except (wave.Error, EOFError, OSError) as exc:
        raise ValueError("invalid WAV recording") from exc
    return "data:audio/wav;base64," + base64.b64encode(clean.getvalue()).decode(), len(data)


def _compile(path):
    doc = _read(path)
    _fields(doc, {"version", "title", "article", "nodes", "chapters"}, set(), "talk")
    _number(doc["version"], 1, 1, "version")
    _label(doc["title"], 32, "title")
    article = _items(doc["article"], 256, "article")
    for paragraph in article:
        _label(paragraph, 2000, "paragraph")
    nodes = _items(doc["nodes"], 3, "nodes")
    if len(nodes) != 3:
        raise ValueError("expected three nodes")
    for label in nodes:
        _label(label, 8, "node")
    budget = 16 * 1024 * 1024
    seen = set()
    steps = []
    for number, chapter in enumerate(_items(doc["chapters"], 32, "chapters"), 1):
        _fields(chapter, {"title", "steps"}, set(), "chapter")
        _label(chapter["title"], 20, "chapter title")
        for step in _items(chapter["steps"], 128, "steps"):
            _fields(step, {"id", "headline", "voice", "paragraph", "quote", "states",
                           "edge", "duration_ms"}, {"audio"}, "step")
            key = _id(step["id"])
            if key in seen or len(seen) >= 128:
                raise ValueError("use up to 128 unique step IDs")
            seen.add(key)
            for field, limit in (("headline", 24), ("voice", 60), ("quote", 240)):
                _label(step[field], limit, field)
            index = _number(step["paragraph"], 1, len(article), key)
            if step["quote"] not in article[index - 1]:
                raise ValueError(f"{key}: quote missing from paragraph {index}")
            _number(step["duration_ms"], 500, 120000, key)
            _number(step["edge"], -2, 2, key)
            if len(_items(step["states"], 3, key)) != 3:
                raise ValueError(f"{key}: expected three states")
            for label in step["states"]:
                _label(label, 10, key)
            if "audio" in step:
                step["audio"], size = _recording(path.parent, step["audio"], budget)
                budget -= size
            steps.append(dict(step, section=f"{number:02d}  /  {chapter['title']}"))
    return {"title": doc["title"], "article": article, "nodes": nodes, "steps": steps}


def build(source: Path, output: Path) -> dict:
    """Validate before creating a new directory. Never replace a previous take."""
    talk = _compile(Path(source).resolve(strict=True))
    payload = json.dumps(talk, ensure_ascii=False).replace("<", r"\u003c")
    page = _PAGE.replace("__TALK__", payload).encode("utf-8")
    directory = Path(output)
    directory.mkdir()
    target = directory / "index.html"
    try:
        with target.open("xb") as stream:
            try:
                stream.write(page)
                stream.flush()
            except OSError:
                stream.close()
                target.unlink()
                raise
    except OSError:
        with suppress(OSError):
            directory.rmdir()
        raise
    return {"output": str(target), "steps": len(talk["steps"]), "bytes": len(page)}


_PAGE = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; media-src data:; base-uri 'none'; form-action 'none'">
<title>AVS</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#0a111b;color:#142b3a;min-height:100dvh;display:grid;place-items:center;
font-family:system-ui,"Noto Sans CJK SC","Source Han Sans SC",sans-serif}
main{width:min(100vw,177.77dvh);aspect-ratio:16/9;container-type:inline-size;
background:#f7f5ec;overflow:auto}
header,footer,nav,.track,#stage{display:flex;align-items:center}
header,footer{justify-content:space-between;margin:0 5cqw;height:7cqw;font-size:1.45cqw}
header{border-bottom:1px solid #b9c5c2;font-weight:bold}
#section{color:#00675b}
article{height:42cqw;padding:2.35cqw 5cqw 0;display:grid;grid-template-rows:7cqw 21cqw 9cqw}
h1{margin:0;font-size:3.55cqw;letter-spacing:-.03em;align-self:center;line-height:1.15}
#stage{justify-content:center;cursor:pointer;border-radius:1.6cqw;
background:radial-gradient(#375061 .09cqw,transparent .1cqw) 0 0/1.55cqw 1.55cqw,#112b3b}
.node{width:20cqw;background:#1c394a;border:1px solid #577180;
color:#d4e5e9;padding:1.7cqw .5cqw;border-radius:1cqw;text-align:center}
.node small{font-size:1.4cqw;letter-spacing:.12em}
.node b{display:block;font-size:1.8cqw;margin-top:1cqw;line-height:1.2}
.active{color:#102b36;background:#83efd1;border-color:transparent}
.track{position:relative;width:11cqw;height:.25cqw;background:#597183}
.flow{background:#ffcb74}
.flow:after{content:"";position:absolute;right:.2cqw;width:1.2cqw;height:1.2cqw;
border:solid #ffcb74;border-width:.3cqw .3cqw 0 0;transform:rotate(45deg)}
.flow:before{content:"";position:absolute;width:1cqw;height:1cqw;background:#fff1c7;
border-radius:50%;box-shadow:0 0 1cqw #ffbc53;left:75%}
.reverse{transform:rotate(180deg)}
@media(prefers-reduced-motion:no-preference){
.flow:before{animation:travel .76s ease-out}
@keyframes travel{from{left:0}}
.active{animation:light .5s ease-out}
@keyframes light{from{background:#ddf7ed;transform:translateY(.3cqw)}}}
#voice{font-size:2cqw;margin:auto 0;line-height:1.55;overflow-wrap:anywhere}
footer{border-top:1px solid #b9c5c2}
nav{gap:.7cqw}
button{font:inherit;background:transparent;color:inherit;cursor:pointer;border:1px solid #adbdbb;
border-radius:2cqw;padding:.65cqw 1.35cqw}
button:disabled{opacity:.4;cursor:default}
button:enabled:hover,#next,#auto[aria-pressed=true]{background:#00675b;color:white;border-color:#00675b}
button:focus-visible{outline:3px solid #eb8e15;outline-offset:2px}
#count{font:bold 1.6cqw monospace}
progress{width:13cqw;height:.75cqw;accent-color:#007966}
dialog{max-width:min(40rem,85vw);padding:2rem;border:0;border-radius:1rem;
color:inherit;background:#f7f5ec;line-height:1.8;overflow-wrap:anywhere}
dialog::backdrop{background:#081726aa}
mark{background:#a8f0dd}
#close{font-size:1rem;padding:.25rem 1rem}
</style>
<main>
<header><span id="title"></span><span id="section"></span></header>
<article aria-live="polite" aria-atomic="true">
<h1 id="headline"></h1>
<div id="stage" title="点击推进"></div>
<p id="voice"></p>
</article>
<footer>
<span id="count"></span><progress aria-label="演示进度"></progress>
<button id="source">查看原文</button>
<nav>
<button id="replay">从头重放</button>
<button id="auto" aria-pressed="false">自动播放</button>
<button id="prev">← 上一步</button><button id="next">下一步 →</button>
</nav>
</footer>
</main>
<dialog aria-labelledby="citation"><b id="citation"></b><p id="paragraph"></p>
<button id="close">返回演示</button></dialog>
<script type="application/json" id="data">__TALK__</script>
<script>
"use strict";
const $ = id => document.getElementById(id);
const {title, nodes, article, steps} = JSON.parse($("data").textContent);
const dialog = document.querySelector("dialog");
const progress = document.querySelector("progress");
document.title = $("title").textContent = title;
progress.max = steps.length;
let index = 0, playing = false, timer, audio, generation = 0;

function diagram(step) {
  const stage = $("stage");
  stage.replaceChildren();
  nodes.forEach((name, i) => {
    if (i) {
      const link = document.createElement("div");
      link.className = "track";
      if (Math.abs(step.edge) === i) {
        link.classList.add("flow");
        if (step.edge < 0) link.classList.add("reverse");
        link.setAttribute("role", "img");
        link.setAttribute("aria-label", step.edge < 0 ? "向左" : "向右");
      }
      stage.append(link);
    }
    const box = document.createElement("div");
    const target = step.edge > 0 ? step.edge : -step.edge - 1;
    box.className = i === target ? "node active" : "node";
    const label = document.createElement("small");
    const value = document.createElement("b");
    label.textContent = name;
    value.textContent = step.states[i];
    box.append(label, value);
    stage.append(box);
  });
}

function stop() {
  generation++;
  clearTimeout(timer);
  if (audio) audio.pause();
  audio = null;
  playing = false;
  $("auto").textContent = "自动播放";
  $("auto").setAttribute("aria-pressed", "false");
}

function show(i, run = false) {
  if (i < 0 || i >= steps.length) return;
  stop();
  index = i;
  const step = steps[i];
  for (const field of ["section", "headline", "voice"]) $(field).textContent = step[field];
  $("count").textContent = String(i + 1).padStart(2, "0") + " / " + steps.length;
  progress.value = i + 1;
  $("prev").disabled = i === 0;
  $("next").disabled = i === steps.length - 1;
  diagram(step);
  if (!run) return;
  playing = true;
  $("auto").textContent = "暂停";
  $("auto").setAttribute("aria-pressed", "true");
  const token = generation;
  function advance() {
    if (token !== generation) return;
    if (i + 1 === steps.length) stop();
    else show(i + 1, true);
  }
  if (step.audio) {
    audio = new Audio(step.audio);
    audio.onended = advance;
    audio.onerror = () => {
      if (token !== generation) return;
      stop();
      $("auto").textContent = "重试配音";
    };
    audio.play().catch(audio.onerror);
  } else timer = setTimeout(advance, step.duration_ms);
}

$("source").onclick = () => {
  stop();
  const {paragraph, quote} = steps[index];
  const text = article[paragraph - 1];
  const start = text.indexOf(quote);
  const mark = document.createElement("mark");
  mark.textContent = quote;
  $("citation").textContent = "第 " + paragraph + " 段";
  $("paragraph").replaceChildren(text.slice(0, start), mark, text.slice(start + quote.length));
  dialog.showModal();
};
$("close").onclick = () => dialog.close();
$("auto").onclick = () => playing ? stop() : show(index, true);
$("replay").onclick = () => show(0, playing);
$("prev").onclick = () => show(index - 1);
$("stage").onclick = $("next").onclick = () => show(index + 1);
document.addEventListener("keydown", event => {
  if (dialog.open || event.altKey || event.metaKey || event.ctrlKey) return;
  if (event.key === " " && event.target.matches("button")) return;
  switch (event.key) {
    case "ArrowRight": case " ": show(index + 1); break;
    case "ArrowLeft": show(index - 1); break;
    case "Home": show(0); break;
    case "End": show(steps.length - 1); break;
    default: return;
  }
  event.preventDefault();
});
show(0);
</script></html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        receipt = build(args.source, args.output)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"talk: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(receipt))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
