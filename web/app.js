'use strict';

const $ = (id) => document.getElementById(id);
const state = { path: null, info: null, task: null, result: null, timer: null };

const fmtMB = (n) => (n / 1048576).toFixed(2) + ' MB';
const fmtKB = (n) => (n / 1024).toFixed(1) + ' KB';
const enc = (s) => encodeURIComponent(s);

/* ---------------------------------------------------------------- 环境 */
async function checkEnv() {
  const el = $('env');
  try {
    const r = await fetch('/api/probe', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: '' })
    });
    // 用一个必然失败但能证明服务在跑的请求
    el.textContent = r.status === 400 ? '服务运行中' : '服务运行中';
    el.className = 'env ok';
  } catch (e) {
    el.textContent = '后端未响应';
    el.className = 'env bad';
  }
}

/* ---------------------------------------------------------------- 上传 */
const drop = $('drop');
const fileInput = $('file');

drop.addEventListener('click', () => fileInput.click());
drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('over'); });
drop.addEventListener('dragleave', () => drop.classList.remove('over'));
drop.addEventListener('drop', (e) => {
  e.preventDefault(); drop.classList.remove('over');
  const f = e.dataTransfer.files[0];
  if (f) upload(f);
});
fileInput.addEventListener('change', () => { if (fileInput.files[0]) upload(fileInput.files[0]); });

async function upload(file) {
  if (!/\.pdf$/i.test(file.name)) return alert('请选择 PDF 文件');
  const hint = $('go-hint');
  drop.querySelector('.drop-inner strong').textContent = '上传中…';
  try {
    const r = await fetch('/api/upload?name=' + enc(file.name), {
      method: 'POST', body: file
    });
    const j = await r.json();
    if (!j.ok) throw new Error(j.error);
    state.path = j.path;
    await loadInfo();
  } catch (e) {
    alert('上传失败: ' + e.message);
    drop.querySelector('.drop-inner strong').textContent = '拖入 PDF';
  }
}

async function loadInfo() {
  const r = await fetch('/api/probe', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path: state.path })
  });
  const j = await r.json();
  if (!j.ok) return alert('读取失败: ' + j.error);
  state.info = j.info;
  state.cpu = j.cpu || 4;
  state.defaultJobs = j.default_jobs || Math.min(state.cpu, 8);
  renderInfo(j.info, j.advise);
  const auto = $('jobs').querySelector('option[value="0"]');
  if (auto) auto.textContent = `自动（${state.defaultJobs} 路 / 共 ${state.cpu} 核）`;
  $('jobs-hint').textContent = Number($('chunk').value) === 0
    ? `当前是单组模式，并行不生效。要提速把「字典分组」改成每 100 页或更小。`
    : `每 ${$('chunk').value} 页一组；并行 ${state.defaultJobs} 路（本机 ${state.cpu} 核，上限 8）。`;

  $('fileinfo').classList.remove('hidden');
  $('param-card').classList.remove('hidden');
  $('idle').classList.add('hidden');
  $('result-card').classList.add('hidden');
  $('progress-card').classList.add('hidden');

  // 阈值完全手动：只提示一下这本的参考值，不自动填
  const sug = j.info.suggest_threshold;
  $('thr-hint').textContent = sug
    ? `这本的 Otsu 参考值是 ${sug}，可作起点自己微调`
    : '阈值越高黑得越多。灰度扫描 165–185 通常合适；纯二值原件填什么都一样。';

  $('fileinfo').classList.remove('hidden');
  $('param-card').classList.remove('hidden');
  $('idle').classList.add('hidden');
  $('result-card').classList.add('hidden');
  $('progress-card').classList.add('hidden');

  $('go').disabled = false;
  $('go').textContent = '开始压缩';
  $('go-hint').textContent = j.advise.expect !== 'n/a'
    ? `预估可省 ${j.advise.expect}` : '';
}

function renderInfo(info, adv) {
  $('fname').textContent = info.path.split(/[\\/]/).pop();
  const n8 = info.bit_depths['8'] || 0;
  const n1 = info.bit_depths['1'] || 0;
  const facts = [
    ['大小', fmtMB(info.size)],
    ['页数', info.pages + ' 页'],
    ['图像页', info.image_pages + (n8 ? `（${n8} 页 8bit）` : n1 ? `（${n1} 页 1bit）` : '')],
    ['每页均', fmtKB(info.avg_page_bytes)],
  ];
  $('facts').innerHTML = facts.map(([k, v]) =>
    `<div class="fact"><b>${k}</b><span>${v}</span></div>`).join('');

  const names = {
    'already-optimized': '已经高度优化',
    'good': '适合压缩',
    'text': '文字版 PDF'
  };
  $('verdict').innerHTML =
    `<b>${names[adv.verdict] || adv.verdict}</b>` +
    (adv.reasons.length ? '<ul>' + adv.reasons.map(r => `<li>${r}</li>`).join('') + '</ul>' : '');
}

/* ---------------------------------------------------------------- 参数 */
const bindRange = (id, out, fmt = (v) => v) => {
  const el = $(id), o = $(out);
  const upd = () => { o.textContent = fmt(el.value); };
  el.addEventListener('input', upd); upd();
};
bindRange('threshold', 'threshold-v');
bindRange('t', 't-v', (v) => Number(v).toFixed(2));

$('adaptive').addEventListener('change', (e) => {
  $('threshold').disabled = e.target.checked;
});
$('chunk').addEventListener('change', () => {
  const c = Number($('chunk').value);
  const dj = (state && state.defaultJobs) || 8;
  const cpu = (state && state.cpu) || 4;
  $('jobs-hint').textContent = c === 0
    ? `当前是单组模式，并行不生效。要提速把「字典分组」改成每 100 页或更小。`
    : `每 ${c} 页一组；并行 ${dj} 路（本机 ${cpu} 核，上限 8）。`;
});
$('t').addEventListener('input', (e) => {
  const v = Number(e.target.value);
  $('t-hint').textContent = v >= 0.82
    ? '0.85 为默认，笔画损失可忽略。'
    : v >= 0.70 ? '笔画会明显变瘦，但字形仍然正确。'
      : '接近 0.6 以下：大量字形被合并，细节开始丢失。';
});

$('reset').addEventListener('click', () => {
  $('threshold').value = 150; $('threshold').dispatchEvent(new Event('input'));
  $('jobs').value = '0';
  $('outdir').value = '';
  $('adaptive').checked = false; $('threshold').disabled = false;
  $('dpi').value = '0';

  $('t').value = 0.85; $('t').dispatchEvent(new Event('input'));
  $('symbol').checked = true; $('refine').checked = false; $('duplicate').checked = false;
  $('cover').value = 'bw'; $('crop').checked = false; $('crop_margin').value = 30;
  $('text_pages').value = 'raster'; $('chunk').value = '0'; $('pages').value = '';
});

$('clear').addEventListener('click', () => {
  state.path = null; state.info = null; state.result = null;
  $('fileinfo').classList.add('hidden');
  $('param-card').classList.add('hidden');
  $('result-card').classList.add('hidden');
  $('progress-card').classList.add('hidden');
  $('idle').classList.remove('hidden');
  drop.querySelector('.drop-inner strong').textContent = '拖入 PDF';
  fileInput.value = '';
});

/* ---------------------------------------------------------------- 路径直读 */
$('path-go').addEventListener('click', async () => {
  const raw = $('localpath').value.trim().replace(/^["']|["']$/g, '');
  if (!raw) return;
  state.path = raw;
  try {
    await loadInfo();
  } catch (e) {
    alert('读取失败: ' + e.message);
  }
});
$('localpath').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') $('path-go').click();
});

/* ---------------------------------------------------------------- 压缩 */
$('go').addEventListener('click', async () => {
  if (!state.path) return;
  const opts = {
    threshold: $('adaptive').checked ? 'adaptive' : Number($('threshold').value),
    dpi: Number($('dpi').value),
    t: Number($('t').value),
    symbol: $('symbol').checked,
    refine: $('refine').checked,
    duplicate: $('duplicate').checked,
    cover: $('cover').value,
    crop: $('crop').checked,
    crop_margin: Number($('crop_margin').value),
    text_pages: $('text_pages').value,
    chunk: Number($('chunk').value),
    jobs: Number($('jobs').value),
    pages: $('pages').value.trim(),
    outdir: $('outdir').value.trim(),
  };

  $('go').disabled = true;
  $('go').textContent = '压缩中…';
  $('result-card').classList.add('hidden');
  $('progress-card').classList.remove('hidden');
  $('p-title').textContent = '压缩中';
  $('p-msg').textContent = '准备中';
  $('p-fill').style.width = '0%';
  $('p-pct').textContent = '0%';

  try {
    const r = await fetch('/api/compress', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: state.path, options: opts })
    });
    const j = await r.json();
    if (!j.ok) throw new Error(j.error);
    state.task = j.id;
    poll(j.id);
  } catch (e) {
    alert('启动失败: ' + e.message);
    $('go').disabled = false;
    $('progress-card').classList.add('hidden');
  }
});

function poll(id) {
  clearInterval(state.timer);
  state.timer = setInterval(async () => {
    try {
      const r = await fetch('/api/task?id=' + id);
      const j = await r.json();
      if (!j.ok) return;
      const pct = Math.round((j.frac || 0) * 100);
      $('p-fill').style.width = pct + '%';
      $('p-pct').textContent = pct + '%';
      $('p-msg').textContent = j.msg || j.stage;
      if (j.status === 'done') { clearInterval(state.timer); showResult(j.result, id); }
      if (j.status === 'error') {
        clearInterval(state.timer);
        $('p-title').textContent = '失败';
        $('p-msg').textContent = j.result && j.result.error ? j.result.error : '未知错误';
        $('go').disabled = false;
      }
    } catch (e) { /* 忽略单次失败 */ }
  }, 400);
}

function showResult(res, taskId) {
  state.result = res;
  $('go').disabled = false;
  $('go').textContent = '再压一次';
  $('progress-card').classList.add('hidden');
  $('result-card').classList.remove('hidden');

  $('r-ratio').textContent = res.ratio.toFixed(1) + '%';
  const max = Math.max(res.src_size, res.dst_size) || 1;
  $('r-old').style.width = (res.src_size / max * 100) + '%';
  $('r-new').style.width = (res.dst_size / max * 100) + '%';
  $('r-old-v').textContent = fmtMB(res.src_size);
  $('r-new-v').textContent = fmtMB(res.dst_size);

  const stats = [
    ['页数', res.pages],
    ['每页', fmtKB(res.dst_size / Math.max(1, res.pages))],
    ['耗时', res.seconds + ' s'],
    ['符号数', res.symbols.toLocaleString()],
    ['字典', fmtKB(res.dict_bytes)],
    ['分组', res.groups.length + ' 组'],
  ];
  $('r-stats').innerHTML = stats.map(([k, v]) =>
    `<div class="stat"><b>${k}</b><span>${v}</span></div>`).join('');

  $('download').href = '/api/download?id=' + taskId;
  const outDir = (res.dst || '').replace(/[\/][^\/]*$/, '');
  const inTmp = /Temp|tmp/i.test(outDir);
  $('r-path').textContent = res.dst || '—';
  $('r-path').title = res.dst || '';
  $('r-auto').textContent = inTmp
    ? '已写入临时目录，点上面按钮另存到你想要的位置'
    : '已直接写好，不需要再下载；上传的副本将在 5 分钟后自动删除';
  $('cleanup-msg').textContent = '';
  $('pv-page').max = res.pages;
  $('pv-page').value = Math.min(3, res.pages);
  preview(taskId);
}

$('pv-go').addEventListener('click', () => preview(state.result && state.task));
$('again').addEventListener('click', () => {
  $('result-card').classList.add('hidden');
  $('go').disabled = false;
});

function preview(taskId) {
  if (!state.path) return;
  const page = Math.max(1, Number($('pv-page').value) || 1);
  $('pv-a').src = `/api/preview?src=${enc(state.path)}&page=${page}&dpi=105`;
  // 压缩后的文件从任务目录读
  const out = state.result && state.result.dst;
  $('pv-b').src = `/api/preview?src=${enc(out || '')}&page=${page}&dpi=105`;
}

/* ---------------------------------------------------------------- 输出管理 */
$('reveal').addEventListener('click', async () => {
  if (!state.task) return;
  try {
    const r = await fetch('/api/reveal?id=' + state.task);
    const j = await r.json();
    if (!j.ok) alert('无法定位: ' + j.error);
  } catch (e) { alert('无法定位: ' + e.message); }
});

$('cleanup').addEventListener('click', async () => {
  if (!state.task) return;
  if (!confirm('删除这次压缩的输出文件和上传的副本？原 PDF 不受影响。')) return;
  try {
    const r = await fetch('/api/cleanup', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: state.task })
    });
    const j = await r.json();
    $('cleanup-msg').textContent = j.ok
      ? `已删除 ${j.removed} 个临时文件` : '清理失败: ' + (j.error || '');
  } catch (e) { $('cleanup-msg').textContent = '清理失败: ' + e.message; }
});

/* ---------------------------------------------------------------- 启动 */
checkEnv();
