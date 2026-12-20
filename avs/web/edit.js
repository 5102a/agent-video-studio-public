'use strict';
const $ = id => document.getElementById(id);
const video = $('video');
const key = new URLSearchParams(location.search).get('id');
const endpoint = '/api/edit/' + encodeURIComponent(key);
const labels = {voice:'人声', music:'音乐', sfx:'音效'};
const pad = n => String(n).padStart(2, '0');
const clamp = (x, low, high) => Math.min(high, Math.max(low, x));
const element = (tag, text = '', cls = '') => {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = cls;
  return node;
};
let project, frame = 0, active, start, end, looping = false, audible = false;
let context, channels = [], animation, stale = false;
function clock(n) {
  const fps = project.fps;
  return [Math.floor(n / fps / 60), Math.floor(n / fps) % 60, n % fps].map(pad).join(':');
}
function notice(message) {
  $('notice').textContent = message;
  $('notice').hidden = !message;
}
function position(n) {
  frame = clamp(n, 0, project.frames - 1);
  $('scrub').value = frame;
  $('clock').textContent = clock(frame);
  $('frame').textContent = 'F ' + frame;
  $('strip').style.setProperty('--pos', frame / project.frames * 100 + '%');
  const shot = project.shots.findIndex(s => s.start <= frame && s.end > frame);
  if (shot === active) return;
  active = shot;
  const current = project.shots[shot];
  $('shot').textContent = current ? pad(shot + 1) + '  /  ' + current.id : '预览';
  $('caption').textContent = current?.caption || '';
  Array.from($('shots').children).forEach((b, i) => b.setAttribute('aria-current', i === shot));
}
function seek(n, pause = true) {
  if (pause) video.pause();
  position(n);
  if (project.preview) video.currentTime = (frame + .001) / project.fps;
}
function range(a, b) {
  start = a;
  end = b;
  $('start').value = start;
  $('end').value = end;
  $('start').max = end - 1;
  $('end').min = start + 1;
  $('end').max = project.frames;
  $('strip').style.setProperty('--start', start / project.frames * 100 + '%');
  $('strip').style.setProperty('--tail', (1 - end / project.frames) * 100 + '%');
  $('range').textContent = (end - start) + ' 帧  ·  ' + ((end - start) / project.fps).toFixed(2) + ' 秒';
}
for (const id of ['start','end']) {
  $(id).onchange = e => {
    if (!e.target.validity.valid || !e.target.value) return range(start, end);
    const n = e.target.valueAsNumber;
    if (id === 'start') range(n, end);
    else range(start, n);
    seek(id === 'start' ? start : end - 1);
  };
}
$('in').onclick = () => range(frame, Math.max(frame + 1, end));
$('out').onclick = () => range(Math.min(start, frame), frame + 1);
$('reset').onclick = () => range(0, project.frames);
$('loop').onclick = () => {
  looping = !looping;
  $('loop').setAttribute('aria-pressed', looping);
  if (looping && (frame < start || frame >= end)) seek(start, video.paused);
};
$('prev').onclick = () => seek(frame - 1);
$('next').onclick = () => seek(frame + 1);
$('scrub').oninput = e => seek(e.target.valueAsNumber);
document.addEventListener('keydown', e => {
  if (!project || document.querySelector('dialog').open || e.target.closest('input, a') ||
      e.altKey || e.ctrlKey || e.metaKey || (e.key === ' ' && e.target.closest('button'))) return;
  const action = {ArrowLeft:'prev', ArrowRight:'next', ' ':'play', i:'in', o:'out'}[e.key];
  if (action) {
    e.preventDefault();
    $(action).click();
  }
});

function drawRuler() {
  if (!project) return;
  const canvas = $('ruler');
  canvas.width = canvas.clientWidth * 2;
  const pen = canvas.getContext('2d');
  pen.scale(2, 2);
  pen.font = '11px Consolas, monospace';
  pen.fillStyle = '#a9aebb';
  const count = Math.max(1, Math.floor(canvas.clientWidth / 100));
  for (let i = 0; i < count * 4; i++) {
    const fraction = i / (count * 4);
    const x = fraction * canvas.clientWidth;
    pen.fillRect(x, i % 4 ? 21 : 17, 1, 7);
    if (!(i % 4)) pen.fillText(clock(Math.floor(project.frames * fraction)), x + 2, 12);
  }
}
new ResizeObserver(drawRuler).observe($('ruler'));
function drawShots(shots) {
  project.shots = shots;
  active = undefined;
  $('summary').textContent = shots.length + ' 镜 · ' + project.frames + ' 帧';
  $('shots').replaceChildren(...shots.map((s, i) => {
    const button = element('button');
    button.style.flexGrow = s.end - s.start;
    button.title = s.id + ' · ' + clock(s.start) + ' – ' + clock(s.end);
    button.setAttribute('aria-label', '镜头 ' + (i + 1) + ' ' + s.id);
    if (s.poster) {
      const img = element('img');
      img.alt = '';
      img.src = s.poster;
      button.append(img);
    }
    button.append(element('span', pad(i + 1)));
    button.onclick = () => seek(s.start);
    return button;
  }));
  position(frame);
}
const strip = $('strip');
let drag;
function scrub(x) {
  const box = strip.getBoundingClientRect();
  seek(Math.floor((x - box.left) / box.width * project.frames));
}
strip.ondragstart = () => false;
strip.onpointerdown = e => {
  if (e.button !== 0 || !e.isPrimary) return;
  drag = {resume:!video.paused, x:e.clientX, id:e.pointerId, moving:!e.target.closest('button')};
  if (drag.moving) {
    e.preventDefault();
    strip.setPointerCapture(e.pointerId);
    scrub(e.clientX);
  }
};
strip.onpointermove = e => {
  if (e.pointerId !== drag?.id || !(e.buttons & 1)) return;
  if (!drag.moving && Math.abs(e.clientX - drag.x) < 4) return;
  strip.setPointerCapture(e.pointerId);
  drag.moving = true;
  scrub(e.clientX);
};
strip.onpointerup = e => {
  if (drag?.id !== e.pointerId) return;
  const resume = drag.moving && drag.resume;
  drag = null;
  if (resume) play();
};
strip.onpointercancel = () => { drag = null; };

function gains() {
  const solo = channels.some(c => c.solo);
  return Object.fromEntries(channels.map(c => [c.id, c.mute || (solo && !c.solo) ? null : c.gain_db]));
}
function mix() {
  const levels = gains();
  for (const c of channels) {
    const db = levels[c.id];
    if (c.gain) c.gain.gain.value = db === null ? 0 : 10 ** (db / 20);
    c.canvas.style.opacity = db === null ? .25 : 1;
  }
}
function stopAudio() {
  for (const c of channels) {
    c.source?.stop();
    c.source?.disconnect();
    c.source = null;
  }
}
function syncAudio() {
  stopAudio();
  if (!audible || video.paused || video.seeking || video.readyState < 3) return;
  const time = video.currentTime;
  for (const c of channels) {
    if (!c.buffer || c.buffer.duration <= time) continue;
    c.source = context.createBufferSource();
    c.source.buffer = c.buffer;
    c.source.connect(c.gain);
    c.source.start(0, time);
  }
}
function sound(enabled) {
  audible = enabled;
  video.muted = !enabled || channels.length > 0;
  $('sound').setAttribute('aria-pressed', enabled);
  $('sound').textContent = enabled ? '关闭声音' : '开启声音';
  syncAudio();
}
$('sound').onclick = async () => {
  const snapshot = project;
  try {
    if (!audible && context) await context.resume();
    if (snapshot === project) sound(!audible);
  } catch { notice('声音不可用，请检查浏览器的音频权限。'); }
};
function waveform(c) {
  const canvas = c.canvas;
  const data = Array.from({length:c.buffer.numberOfChannels}, (_, i) => c.buffer.getChannelData(i));
  const pen = canvas.getContext('2d');
  pen.fillStyle = getComputedStyle(canvas).color;
  const step = c.buffer.sampleRate * project.frames / project.fps / canvas.width;
  for (let x = 0; x < canvas.width; x += 3) {
    let peak = 0;
    const limit = Math.min(c.buffer.length, Math.floor((x + 3) * step));
    for (const samples of data) {
      for (let i = Math.floor(x * step); i < limit; i++) peak = Math.max(peak, Math.abs(samples[i]));
    }
    const height = Math.max(1, peak * canvas.height);
    pen.fillRect(x, (canvas.height - height) / 2, 2, height);
  }
}
async function loadAudio(snapshot, c) {
  const response = await fetch(c.url, {signal:snapshot.abort.signal});
  if (!response.ok) throw Error();
  const bytes = await response.arrayBuffer();
  if (snapshot !== project) return;
  const buffer = await context.decodeAudioData(bytes);
  if (snapshot !== project) return;
  c.buffer = buffer;
  c.gain = context.createGain();
  c.gain.connect(context.destination);
  waveform(c);
}
function channel(track) {
  const c = {...track, mute:false, solo:false};
  const row = element('div', '', 'channel');
  const name = labels[c.id];
  row.append(element('strong', name, c.id));
  for (const [key, label] of [['mute','静音'],['solo','独听']]) {
    const button = element('button', label);
    button.setAttribute('aria-label', name + label);
    button.setAttribute('aria-pressed', false);
    button.onclick = () => {
      c[key] = !c[key];
      button.setAttribute('aria-pressed', c[key]);
      mix();
    };
    row.append(button);
  }
  const slider = element('input');
  Object.assign(slider, {type:'range', min:-36, max:6, step:.5, value:c.gain_db});
  slider.setAttribute('aria-label', name + '增益 dB');
  const value = element('output', c.gain_db + ' dB');
  slider.oninput = () => {
    c.gain_db = slider.valueAsNumber;
    value.textContent = c.gain_db + ' dB';
    mix();
  };
  row.append(slider, value);
  $('mixer').append(row);
  c.canvas = element('canvas', '', 'wave ' + c.id);
  c.canvas.width = 2400;
  c.canvas.height = 64;
  $('waves').append(c.canvas);
  $('labels').append(element('strong', name, c.id));
  return c;
}
async function setupAudio(snapshot) {
  context?.close();
  context = null;
  $('mixer').replaceChildren();
  $('waves').replaceChildren();
  $('labels').querySelectorAll('strong').forEach(n => n.remove());
  channels = snapshot.tracks.map(channel);
  sound(false);
  $('sound').disabled = !snapshot.preview || channels.length > 0;
  $('audioStatus').textContent = channels.length ? '正在读取音轨…' : '使用样片原声';
  if (!channels.length) return;
  try {
    context = new AudioContext();
    await Promise.all(channels.map(c => loadAudio(snapshot, c)));
    if (snapshot !== project) return;
    mix();
    $('sound').disabled = !snapshot.preview;
    $('audioStatus').textContent = '';
  } catch {
    if (snapshot === project) $('audioStatus').textContent = '音轨读取失败，暂时无法试听。';
  }
}

function playback() {
  $('play').setAttribute('aria-label', video.paused ? '播放' : '暂停');
  $('symbol').setAttribute('d', video.paused ? 'M6 4l14 8-14 8Z' : 'M6 5h4v14H6ZM14 5h4v14h-4Z');
}
function tick() {
  if (video.paused) return;
  const n = Math.floor(video.currentTime * project.fps + .0001);
  if (looping && !video.seeking && (n >= end || n < start)) seek(start, false);
  else if (n !== frame) position(n);
  animation = requestAnimationFrame(tick);
}
async function play() {
  if (!project?.preview) return;
  if (!video.paused) return video.pause();
  if (video.ended || (looping && (frame < start || frame >= end))) seek(looping ? start : 0);
  try { await video.play(); }
  catch (e) { if (e.name !== 'AbortError') notice('无法播放样片，请检查本地媒体。'); }
}
video.onclick = $('play').onclick = play;
video.onplay = () => {
  playback();
  cancelAnimationFrame(animation);
  tick();
};
video.onpause = () => {
  cancelAnimationFrame(animation);
  stopAudio();
  playback();
};
video.onwaiting = video.onseeking = stopAudio;
video.onplaying = video.onseeked = syncAudio;
video.onended = () => {
  if (looping) {
    seek(start);
    play();
  } else position(project.frames - 1);
};
video.onerror = () => {
  if (project?.preview) notice('样片加载失败，请在工作台核对媒体。');
};

const dialog = document.querySelector('dialog');
$('close').onclick = () => dialog.close();
dialog.onclose = () => {
  $('take').pause();
  $('take').removeAttribute('src');
  $('take').load();
};
function versions(list) {
  const rows = list.map(v => {
    const button = element('button', v.id.slice(0, 12));
    button.append(element('span', '查看版本 ›'));
    button.title = v.id;
    button.onclick = () => {
      video.pause();
      $('versionTitle').textContent = '版本 ' + v.id.slice(0, 12);
      $('digest').textContent = 'SHA-256  ' + v.sha256;
      $('take').muted = true;
      $('take').src = v.media;
      dialog.showModal();
    };
    return button;
  });
  $('versions').replaceChildren(...(rows.length ? rows : ['暂无历史版本']));
}
function load(snapshot) {
  video.pause();
  stopAudio();
  drag = null;
  project?.abort.abort();
  dialog.close();
  project = snapshot;
  project.abort = new AbortController();
  project.submitting = false;
  $('task').textContent = '';
  $('download').hidden = true;
  $('download').removeAttribute('href');
  $('download').removeAttribute('download');
  document.querySelector('main').hidden = false;
  document.title = project.title + ' · AVS 剪辑台';
  $('title').textContent = project.title;
  $('spec').textContent = project.width + ' × ' + project.height + '  ·  ' + project.fps + ' fps';
  $('revision').textContent = project.revision.slice(0, 10);
  $('duration').textContent = clock(project.frames);
  $('scrub').max = project.frames - 1;
  $('empty').hidden = !!project.preview;
  $('play').disabled = !project.preview;
  $('export').disabled = !project.preview;
  video.muted = true;
  if (project.preview) video.src = project.preview;
  else video.removeAttribute('src');
  video.load();
  looping = false;
  $('loop').setAttribute('aria-pressed', false);
  frame = 0;
  range(0, project.frames);
  drawShots(project.shots);
  drawRuler();
  playback();
  setupAudio(project);
  versions(project.versions);
}
let editorTag;
async function get(path) {
  const headers = path === endpoint && editorTag && !stale ? {'If-None-Match':editorTag} : {};
  const response = await fetch(path, {cache:'no-store', headers, signal:AbortSignal.timeout(15000)});
  if (response.status === 304) return null;
  if (!response.ok) throw Error();
  const snapshot = await response.json();
  if (path === endpoint) editorTag = response.headers.get('ETag');
  return snapshot;
}
async function refresh() {
  try {
    const data = await get(endpoint);
    if (data === null) return;
    if (project && data.revision !== project.revision && !data.preview) {
      stale = true;
      $('stage').textContent = data.stage;
      $('export').disabled = true;
      notice('新版样片尚未就绪，暂时保留当前预览。');
      return;
    }
    if (!project || data.revision !== project.revision || data.preview !== project.preview) {
      const previous = project;
      load(data);
      if (previous) notice('已载入新样片，选区与混音已重置。');
      else notice('');
    } else {
      if (JSON.stringify(data.shots) !== JSON.stringify(project.shots)) drawShots(data.shots);
      if (JSON.stringify(data.versions) !== JSON.stringify(project.versions)) {
        project.versions = data.versions;
        versions(data.versions);
      }
    }
    stale = false;
    $('stage').textContent = data.stage;
    $('export').disabled = project.submitting || !project.preview;
  } catch {
    stale = true;
    $('stage').textContent = '连接失败，正在重试';
    $('export').disabled = true;
    if (!project) notice('无法读取工程，请检查工程 ID 和本地服务。');
  } finally {
    setTimeout(refresh, 5000);
  }
}
const states = {queued:'排队中', running:'导出中', failed:'失败', interrupted:'已中断',
                succeeded:'已完成', cancelled:'已取消', needs_review:'待复核'};
async function follow(id, source) {
  const label = '版本 ' + source.revision.slice(0, 8) + ' · ';
  while (source === project) {
    try {
      const job = await get('/api/jobs/' + encodeURIComponent(id));
      if (source !== project) return;
      $('task').textContent = label + (states[job.state] || job.state);
      if (!['queued','running'].includes(job.state)) {
        if (job.state === 'succeeded' && job.result?.media) {
          $('download').href = job.result.media;
          $('download').download = source.title + '-' + id.slice(0, 8) + '.mp4';
          $('download').hidden = false;
        } else if (job.error) $('task').textContent += ' · ' + job.error;
        return;
      }
    } catch {
      if (source !== project) return;
      $('task').textContent = label + '等待重新连接 · ' + id.slice(0, 8);
    }
    await new Promise(resolve => setTimeout(resolve, 1800));
  }
}
$('export').onclick = async () => {
  if (stale || !project?.preview || project.submitting) return;
  const source = project;
  const payload = {revision:source.revision, start, end, gains:gains()};
  const requestKey = endpoint + '/' + JSON.stringify(payload);
  source.submitting = true;
  $('export').disabled = true;
  $('download').hidden = true;
  $('task').textContent = '提交中…';
  try {
    const request_id = sessionStorage.getItem(requestKey) || crypto.randomUUID();
    sessionStorage.setItem(requestKey, request_id);
    const response = await fetch(endpoint, {
      method:'POST', headers:{'Content-Type':'application/json', 'X-AVS-Client':'studio'},
      body:JSON.stringify({...payload, request_id}), signal:AbortSignal.timeout(20000)
    });
    if (response.status !== 202) throw Error();
    const {id} = await response.json();
    if (!id) throw Error();
    sessionStorage.removeItem(requestKey);
    await follow(id, source);
  } catch {
    if (source === project) $('task').textContent = '提交未确认，请核对工作台队列。相同参数重试将沿用请求 ID。';
  } finally {
    source.submitting = false;
    if (source === project) $('export').disabled = stale || !project.preview;
  }
};
if (key && /^[A-Za-z0-9_-]{1,64}$/.test(key)) refresh();
else {
  $('stage').textContent = '无效工程';
  notice('请从工作台选择工程。');
}
