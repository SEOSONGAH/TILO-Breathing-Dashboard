/* TILO admin console — plain JS, no build step. State arrives over WebSocket ~10 Hz. */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const fmt = (v, d = 1) => (typeof v === 'number' && isFinite(v) ? v.toFixed(d) : '–');
const clock = s => { s = Math.max(0, Math.ceil(s || 0)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; };
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const SHORT = { Static: 'Static', Motion: 'M', Light: 'L', 'Light+Motion': 'ML' };
const KO = { Static: 'Static (가이드 없음)', Motion: 'Motion (움직임)', Light: 'Lighting (빛)', 'Light+Motion': 'Lighting + Motion' };
const P_URL = `${location.origin}/p`;

let S = null, ws = null, connected = false;
let view = 'home', step = 0, ctrlPage = 'menu', ctrlKind = 'motion';
let orderMode = 'random', manualOrder = [], ctrlRatio = 70, routed = false;
const history = [];
const onceKeys = new Map();

/* ---------- connection ---------- */
function connect() {
  ws = new WebSocket(`ws://${location.hostname || '127.0.0.1'}:8765`);
  ws.onopen = () => { connected = true; paintConn(); };
  ws.onmessage = e => { S = JSON.parse(e.data); update(); };
  ws.onclose = () => { connected = false; paintConn(); setTimeout(connect, 1200); };
  ws.onerror = () => ws.close();
}
function send(command, extra = {}) {
  if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ command, ...extra }));
  else toast('서버와 연결되어 있지 않습니다. run_dashboard.bat 창이 켜져 있는지 확인하세요.', true);
}
function paintConn() {
  $('#serverDot').className = `dot ${connected ? 'ok' : 'bad'}`;
  $('#serverText').textContent = connected ? '서버 연결' : '서버 연결 끊김';
}

/* ---------- small helpers ---------- */
let toastTimer, lastError = '', lastNotice = '';
function toast(message, error = false) {
  const el = $('#toast');
  el.textContent = message; el.className = `toast ${error ? 'error' : ''}`; el.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { el.hidden = true; }, error ? 9000 : 4500);
}
function once(el, key, html) {             // re-render only when the content key changes
  if (onceKeys.get(el) === key) return;
  onceKeys.set(el, key); el.innerHTML = html;
}
function setText(sel, text) { $$(sel).forEach(el => { if (el.textContent !== text) el.textContent = text; }); }
function setStatus(name, text, cls) { $$(`[data-bind="${name}"]`).forEach(el => { el.textContent = text; el.className = `status ${cls || ''}`; }); }
function setVal(el, value) { if (el && document.activeElement !== el && el.value !== String(value)) el.value = value; }

function ring(el, fraction, label) {      // the arc is drawn in CSS from the Figma spec; --p is the share left
  el.style.setProperty('--p', Math.max(0, Math.min(1, fraction)).toFixed(4));
  const span = el.firstElementChild; if (span.textContent !== label) span.textContent = label;
}
function fit() { document.documentElement.style.setProperty('--s', Math.min(innerWidth / 992, innerHeight / 719).toFixed(4)); }
addEventListener('resize', fit); fit();

/* ---------- navigation ---------- */
function go(next) {
  if (view === 'control' && S?.mode === 'control') send('tilo_control_stop');
  view = next; if (next === 'control') showCtrl('menu');
  render();
}
function showCtrl(page, kind) {
  ctrlPage = page; if (kind) ctrlKind = kind;
  if (page === 'params') fillParams();
  if (page === 'run') fillRun();
  render();
}
$$('[data-go]').forEach(b => b.addEventListener('click', () => go(b.dataset.go)));
$$('[data-ctrl]').forEach(b => b.addEventListener('click', () => {
  const k = b.dataset.ctrl; k === 'params' ? showCtrl('params') : showCtrl('run', k);
}));
$('#ctrlBack').addEventListener('click', () => {
  if (S?.mode === 'control') send('tilo_control_stop');
  ctrlPage === 'menu' ? go('home') : showCtrl('menu');
});
$('#prevStep').addEventListener('click', () => { step > 0 ? step-- : (view = 'home'); render(); });
$('#nextStep').addEventListener('click', () => { if (step < 3) step++; render(); });
$$('#dots i, #dotsSmall i').forEach((d, i) => d.addEventListener('click', () => { step = i % 4; render(); }));

/* ---------- step 1: participant ---------- */
$$('#orderMode button').forEach(b => b.addEventListener('click', () => {
  orderMode = b.dataset.v; manualOrder = [];
  $$('#orderMode button').forEach(x => x.classList.toggle('on', x === b));
  $('#orderPick').hidden = orderMode !== 'manual'; paintOrderPick();
}));
function paintOrderPick() {
  $('#orderPool').innerHTML = Object.keys(SHORT).map(c =>
    `<button class="chip ${manualOrder.includes(c) ? 'used' : ''}" data-c="${c}">${KO[c]}</button>`).join('');
  $('#orderResult').textContent = manualOrder.length ? manualOrder.map(c => SHORT[c]).join(' → ') : '순서대로 눌러 주세요';
  $$('#orderPool .chip').forEach(ch => ch.addEventListener('click', () => {
    if (!manualOrder.includes(ch.dataset.c)) manualOrder.push(ch.dataset.c); paintOrderPick();
  }));
}
$('#orderReset').addEventListener('click', () => { manualOrder = []; paintOrderPick(); });
$('#sessionStart').addEventListener('click', () => {
  const participant = $('#pid').value.trim().toUpperCase();
  if (!participant) return toast('참가자 ID를 입력하세요 (예: P01)', true);
  if (orderMode === 'manual' && manualOrder.length !== 4) return toast('네 조건의 순서를 모두 지정하세요', true);
  send('session_start', { participant, order: orderMode === 'manual' ? manualOrder : null });
});
$('#pid').addEventListener('keydown', e => { if (e.key === 'Enter') $('#sessionStart').click(); });
$('#sessionEnd').addEventListener('click', () => {
  if (confirm('이 참가자의 세션을 종료할까요?\n종료하면 같은 ID로 이어서 진행할 수 없습니다.')) send('session_end', { reason: 'ended_by_admin' });
});
$('#rePre').addEventListener('click', () => send('session_goto', { stage: 'pre_survey' }));
$('#copyUrl').addEventListener('click', () => navigator.clipboard?.writeText(P_URL).then(() => toast('주소를 복사했습니다')));
$('#openP').addEventListener('click', () => window.open(P_URL, 'tilo_participant', 'popup,width=1280,height=800'));
$('#saveSheets').addEventListener('click', () => send('set_settings', { values: { sheets_url: $('#sheetsUrl').value.trim() } }));
$('#testSheets').addEventListener('click', () => { send('set_settings', { values: { sheets_url: $('#sheetsUrl').value.trim() } }); setTimeout(() => send('cloud_test'), 150); });

/* ---------- step 2: devices (shared with control pages) ---------- */
const motorArgs = root => ({ port: $('.js-motor-port', root).value, id: $('.js-motor-id', root).value.trim() || 'auto' });
function quickTest(extra) {
  const st = S.settings;
  send('tilo_control_start', { baseline_rr: 12, ratio_percent: 100, min_angle: st.min_angle, max_angle: st.max_angle,
    light_min: st.light_min, light_max: st.light_max, ...extra });
  setTimeout(() => { if (S?.mode === 'control') send('tilo_control_stop'); }, 10000);
}
document.addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return;
  const root = b.closest('.dev-block') || document;
  if (b.classList.contains('js-motor-connect')) send('connect_motor', motorArgs(root));
  else if (b.classList.contains('js-motor-off')) send('disconnect_motor');
  else if (b.classList.contains('js-motor-home')) send('return_home');
  else if (b.classList.contains('js-motor-test')) quickTest({ motion: true, light: false });
  else if (b.classList.contains('js-light-connect')) send('connect_light', { port: $('.js-light-port', root).value });
  else if (b.classList.contains('js-light-off')) send('disconnect_light');
  else if (b.classList.contains('js-light-test')) quickTest({ motion: false, light: true });
});
$('#bioLaunch').addEventListener('click', () => S?.biosync_exe ? send('launch_biosync', { path: S.biosync_exe }) : send('choose_biosync_exe'));
$('#bioExe').addEventListener('click', () => send('choose_biosync_exe'));
$('#bioFolder').addEventListener('click', () => send('choose_biosync_root'));
$('#requireEda').addEventListener('change', e => send('set_settings', { values: { require_eda: e.target.checked } }));

let portsKey = '';
function paintPorts() {
  const key = JSON.stringify([S.ports, S.settings.motor_port, S.settings.light_port]);
  if (key === portsKey) return; portsKey = key;
  const fill = (sel, saved) => $$(sel).forEach(el => {
    const current = el.value || saved;
    const names = S.ports.map(p => p.device);
    if (current && !names.includes(current)) names.unshift(current);
    if (!names.length) names.push('COM6');
    el.innerHTML = names.map(n => {
      const d = S.ports.find(p => p.device === n)?.description || '';
      return `<option value="${esc(n)}">${esc(n)}${d ? ' · ' + esc(d.replace(`(${n})`, '').trim()) : ''}</option>`;
    }).join('');
    if (current) el.value = current;
  });
  fill('.js-motor-port', S.settings.motor_port); fill('.js-light-port', S.settings.light_port);
  $$('.js-motor-id').forEach(el => setVal(el, S.settings.motor_id || '1'));
}

/* ---------- step 3 / 4 actions ---------- */
$('#baseStart').addEventListener('click', () => send('baseline_start'));
$('#blockStartFirst').addEventListener('click', () => send('block_start'));
$('#tmStop').onclick = () => {
  if (S.session.stage === 'baseline') {
    if (confirm('베이스라인 측정을 취소할까요? 지금까지의 값은 쓰지 않고, Start로 처음부터 다시 잴 수 있어요.')) send('baseline_cancel');
  } else if (S.session.stage === 'task') {
    if (confirm('현재 과제를 중단할까요? 시도 기록을 저장하고 같은 조건을 처음부터 다시 시작할 수 있어요.')) send('block_abort');
  } else if (['baseline_done','block_ready'].includes(S.session.stage)) send('block_start');
};
$('#lpActions').addEventListener('click', e => {
  const a = e.target.closest('button')?.dataset.act; if (!a) return;
  if (a === 'block_abort') { if (confirm('진행 중인 블록을 중단할까요?\n이 블록의 기록은 "중단"으로 남고, 같은 조건을 다시 시작할 수 있습니다.')) send('block_abort'); }
  else if (a === 'session_end') { if (confirm('세션을 종료하고 저장을 마무리할까요?')) send('session_end', { reason: 'completed' }); }
  else if (a === 'post') send('session_goto', { stage: 'post_survey' });
  else if (a === 'new') { step = 0; render(); }
  else send(a);
});

/* ---------- control pages ---------- */
const P_KEYS = ['target_ratio_percent', 'min_angle', 'max_angle', 'light_base', 'light_min', 'light_max', 'baseline_seconds', 'task_seconds', 'rest_seconds'];
function fillParams() { if (!S) return; P_KEYS.forEach(k => { $(`#p_${k}`).value = S.settings[k]; }); paintRatio(); }
function paintRatio() {
  const v = Number($('#p_target_ratio_percent').value);
  $('#pRatioLabel').textContent = v;
  $$('#pRatioSeg button').forEach(b => b.classList.toggle('on', Number(b.dataset.v) === v));
  $('#pWarn').textContent = v === 70 ? '' : 'IRB 계획서 기준은 70%입니다';
}
$('#p_target_ratio_percent').addEventListener('input', paintRatio);
$$('#pRatioSeg button').forEach(b => b.addEventListener('click', () => { $('#p_target_ratio_percent').value = b.dataset.v; paintRatio(); }));
$('#pIrb').addEventListener('click', () => {
  Object.entries({ target_ratio_percent: 70, baseline_seconds: 300, task_seconds: 300, rest_seconds: 60 }).forEach(([k, v]) => { $(`#p_${k}`).value = v; });
  paintRatio();
});
$('#pSave').addEventListener('click', () => send('set_settings', { values: Object.fromEntries(P_KEYS.map(k => [k, Number($(`#p_${k}`).value)])) }));

function fillRun() {
  if (!S) return; const st = S.settings;
  $('#cBase').value = st.control_baseline_rr; $('#cMin').value = st.min_angle; $('#cMax').value = st.max_angle;
  $('#cLmin').value = st.light_min; $('#cLmax').value = st.light_max; ctrlRatio = st.target_ratio_percent; paintRun();
}
function paintRun() {
  const motion = ctrlKind !== 'light', light = ctrlKind !== 'motion';
  $('#runTitle').textContent = { motion: 'Motion', light: 'Lighting', both: 'Motion+Lighting' }[ctrlKind];
  $$('[data-for="motion"]').forEach(el => { el.hidden = !motion; }); $$('[data-for="light"]').forEach(el => { el.hidden = !light; });
  $('#runMotorDev').hidden = !motion; $('#runLightDev').hidden = !light;
  $$('#cRatioSeg button').forEach(b => b.classList.toggle('on', Number(b.dataset.v) === Number(ctrlRatio)));
  const target = Number($('#cBase').value) * ctrlRatio / 100;
  $('#cTarget').textContent = fmt(target, 2); $('#cCycle').textContent = target > 0 ? fmt(60 / target, 2) : '–';
}
$$('#cRatioSeg button').forEach(b => b.addEventListener('click', () => { ctrlRatio = Number(b.dataset.v); paintRun(); }));
$('#cBase').addEventListener('input', paintRun);
$('#cToggle').addEventListener('click', () => {
  if (S.mode === 'control') return send('tilo_control_stop');
  send('set_settings', { values: { control_baseline_rr: Number($('#cBase').value) } });
  setTimeout(() => send('tilo_control_start', {
    baseline_rr: Number($('#cBase').value), ratio_percent: ctrlRatio,
    min_angle: Number($('#cMin').value), max_angle: Number($('#cMax').value),
    motion: ctrlKind !== 'light', light: ctrlKind !== 'motion',
    light_min: Number($('#cLmin').value), light_max: Number($('#cLmax').value),
  }), 120);
});

/* ---------- chart ---------- */
let lastSample = 0;
function sample() {
  const now = Date.now(); if (now - lastSample < 500) return; lastSample = now;
  history.push({ rr: S.sensor.respiration_rate, hr: S.sensor.hr }); if (history.length > 240) history.shift();
  const cv = $('#chart'), g = cv.getContext('2d'), W = cv.width, H = cv.height;
  g.clearRect(0, 0, W, H);
  const line = (key, color) => {
    const vals = history.map(h => h[key]).filter(v => typeof v === 'number');
    if (vals.length < 2) return;
    const lo = Math.min(...vals), hi = Math.max(...vals), span = Math.max(hi - lo, 1e-6);
    g.beginPath(); g.lineWidth = 5; g.strokeStyle = color; g.lineJoin = 'round';
    let started = false;
    history.forEach((h, i) => {
      if (typeof h[key] !== 'number') return;
      const x = (i / 239) * W, y = H - 24 - ((h[key] - lo) / span) * (H - 48);
      started ? g.lineTo(x, y) : g.moveTo(x, y); started = true;
    });
    g.stroke();
  };
  line('hr', '#ec6c7a'); line('rr', '#40b0e0');
}

/* ---------- main paint ---------- */
function stageStep(stage) { return stage === 'pre_survey' ? 0 : stage === 'setup' ? 1 : ['baseline', 'baseline_done'].includes(stage) ? 2 : 3; }
function blockNeeds(cond) {
  const miss = [];
  if (!S.checks.sensors_ok) miss.push('센서 신호');
  if (cond?.includes('Motion') && !S.motor.connected) miss.push('모터');
  if (cond?.includes('Light') && !S.light.connected) miss.push('조명');
  return miss;
}
function tile(label, value) { return `<div><small>${label}</small><b>${value}</b></div>`; }

function update() {
  if (!routed) {                       // after a refresh, land where the session currently is
    routed = true;
    if (S.session.active) { view = 'eval'; step = stageStep(S.session.stage); }
    $('#sheetsUrl').value = S.settings.sheets_url || '';
  }
  if (S.error && S.error !== lastError) toast(S.error, true);
  else if (S.notice && S.notice !== lastNotice && !S.error) toast(S.notice);
  lastError = S.error; lastNotice = S.notice;
  $('#simBadge').hidden = !S.simulated;
  taskMonitor.sample(S); sample(); render();
}

function render() {
  document.body.classList.toggle('home', view === 'home');
  $('#view-home').hidden = view !== 'home'; $('#view-eval').hidden = view !== 'eval'; $('#view-control').hidden = view !== 'control';
  if (!S) return;
  paintPorts();
  const st = S.settings, sess = S.session, stage = sess.stage, ck = S.checks;
  setStatus('motorStatus', S.motor.connected ? `ID ${S.motor.id ?? ''} 연결됨` : '연결 필요', S.motor.connected ? 'ok' : '');
  setStatus('lightStatus', S.light.connected ? '연결됨' : '연결 필요', S.light.connected ? 'ok' : '');
  setStatus('bioStatus', ck.sensors_ok ? '수신 중' : S.biosync_alive ? '일부만 수신' : '세션 대기', ck.sensors_ok ? 'ok' : S.biosync_alive ? 'warn' : '');
  setText('[data-bind="motorDetail"]', S.motor.status || ''); setText('[data-bind="lightDetail"]', S.light.status || '');

  const baselineLive = stage === 'baseline' && S.mode === 'baseline';
  const taskVisible = view === 'eval' && sess.active && (
    (step === 2 && baselineLive) || (step === 3 && stage !== 'baseline' && taskMonitor.stages.includes(stage)));
  document.body.classList.toggle('task-live', Boolean(taskVisible));
  $('#taskMonitor').hidden = !taskVisible;
  if (taskVisible) taskMonitor.paint(S);
  if (view === 'eval') renderEval(st, sess, stage, ck);
  if (view === 'control') renderControl();
  document.body.classList.toggle('soft', view === 'eval' && !$('#split').hidden);
  document.body.classList.toggle('home', view === 'home');
}

function renderEval(st, sess, stage, ck) {
  const baselineLive = S.mode === 'baseline';
  const blockLive = sess.active && ['task', 'block_survey', 'rest', 'block_ready', 'post_survey'].includes(stage);
  // the baseline and blocks run inside the measurement monitor; the finish screen lives in step 4
  const split = !baselineLive && step === 3 && blockLive;
  $('#wizard').hidden = split; $('#split').hidden = !split;
  $$('.step').forEach(s => { s.hidden = Number(s.dataset.step) !== step; });
  const done = [sess.surveys?.pre, ck.sensors_ok && S.motor.connected && S.light.connected, sess.baseline_rr != null,
    sess.blocks?.every(b => b.status === 'completed')];
  $$('.dots').forEach(group => $$('i', group).forEach((d, i) => { d.className = i === step ? 'on' : ''; d.title = ['참가자 정보', '장치 연결', '베이스라인', '본실험'][i] + (done[i] ? ' · 완료' : ''); }));
  $('#nextStep').hidden = step === 3; $('#prevStep').disabled = S.mode === 'baseline' || S.mode === 'test';
  $('#nextStep').disabled = $('#prevStep').disabled;

  /* step 1 */
  const live = Boolean(sess.participant) && sess.active;
  $('#sessionNew').hidden = live; $('#sessionLive').hidden = !live;
  if (live) {
    $('#livePid').textContent = sess.participant; $('#pUrl').textContent = P_URL;
    once($('#liveOrder'), sess.order.join(), sess.order.map((c, i) => `<span class="chip">${i + 1}. ${SHORT[c]}</span>`).join('') +
      `<span class="hint" style="margin:0 0 0 6px">${sess.order_source === 'random' ? '무작위 배정' : '직접 지정'}</span>`);
    const pre = $('#preStatus');
    pre.textContent = sess.surveys.pre ? '제출 완료' : stage === 'pre_survey' ? '참가자 응답 중' : '미제출';
    pre.className = `status ${sess.surveys.pre ? 'ok' : stage === 'pre_survey' ? 'warn' : 'bad'}`;
  }
  const c = S.cloud;
  $('#cloudDot').className = `dot ${!c.configured ? '' : c.last_error ? 'warn' : 'ok'}`;
  $('#cloudText').textContent = !c.configured ? 'Google Sheets 미설정 · 이 PC에만 저장 중'
    : c.pending ? `Google Sheets · 업로드 대기 ${c.pending}건` : `Google Sheets 연결 · ${c.uploaded}건 업로드 완료`;
  $('#cloudDetail').textContent = c.last_error ? `마지막 오류: ${c.last_error} — 인터넷이 돌아오면 자동으로 다시 보냅니다. 로컬 저장은 정상입니다.`
    : '응답과 요약은 먼저 이 PC의 results 폴더에 저장된 뒤 시트로 전송됩니다.';

  /* step 2 */
  const vals = { respiration: fmt(S.sensor.respiration, 0), respiration_rate: `${fmt(S.sensor.respiration_rate)} /min`,
    hr: `${fmt(S.sensor.hr, 0)} bpm`, eda: `${fmt(S.sensor.eda, 3)} µS` };
  $$('#checks li').forEach(li => { const k = li.dataset.k; $('.dot', li).className = `dot ${ck[k] ? 'ok' : ''}`; $('b', li).textContent = ck[k] ? vals[k] : '–'; });
  $('#requireEda').checked = Boolean(st.require_eda);
  $('#bioHint').textContent = S.simulated_sensors ? '시뮬레이션 센서 값입니다. 실제 측정이 아닙니다.' : (S.biosync_status || '');
  const miss = [...(ck.sensors_ok ? [] : ['센서 신호']), ...(S.motor.connected ? [] : ['모터']), ...(S.light.connected ? [] : ['조명'])];
  const rl = $('#readyLine');
  rl.textContent = miss.length ? `아직 확인되지 않음: ${miss.join(' · ')}` : '모든 장치가 연결되었고 값이 들어오고 있습니다. 다음 단계로 넘어가세요.';
  rl.className = `ready-line ${miss.length ? 'bad' : 'ok'}`;

  /* step 3 */
  ring($('#ringBase'), 1, clock(st.baseline_seconds));
  const canBase = sess.active && ck.sensors_ok && S.mode === 'idle' && ['pre_survey', 'setup', 'baseline_done'].includes(stage);
  $('#baseStart').disabled = !canBase;
  $('#baseHint').textContent = !sess.active ? '먼저 1단계에서 참가자 세션을 시작하세요.'
    : !ck.sensors_ok ? '센서 값이 모두 들어와야 시작할 수 있습니다. 2단계를 확인하세요.'
    : sess.baseline_rr != null ? `측정 완료 · 평균 ${fmt(sess.baseline_rr, 2)}회/분 → 목표 ${fmt(sess.target_rr, 2)}회/분 (${st.target_ratio_percent}%). 다시 재려면 Start를 누르세요.`
    : !['pre_survey', 'setup', 'baseline_done'].includes(stage) ? '본실험이 시작된 뒤에는 다시 잴 수 없습니다.'
    : `참가자가 편안히 앉은 상태에서 Start를 누르면 ${clock(st.baseline_seconds)} 뒤 자동으로 끝납니다.`;

  /* step 4 (before first block) */
  const cond = sess.order?.[sess.block_index];
  $('#s4Base').textContent = sess.baseline_rr != null ? `${fmt(sess.baseline_rr, 2)} 회/분` : '–';
  $('#s4Target').textContent = sess.target_rr != null ? `${fmt(sess.target_rr, 2)} 회/분 · ${fmt(S.cycle_duration, 2)}초 주기` : '–';
  const need = cond ? blockNeeds(cond) : [];
  $('#blockStartFirst').disabled = !(sess.active && stage === 'baseline_done' && !need.length && S.mode === 'idle');
  $('#s4Hint').textContent = !sess.active ? '진행 중인 세션이 없습니다.' : sess.baseline_rr == null ? '베이스라인 측정을 먼저 마치세요.'
    : need.length ? `첫 조건(${SHORT[cond]})에 필요: ${need.join(' · ')}` : `첫 조건은 ${KO[cond]}입니다. Start를 누르면 참가자 화면에 과제가 시작됩니다.`;
  renderFinish(sess, stage);
  $$('[data-track]').forEach(el => {
    el.hidden = !sess.order || (step === 2);
    if (!sess.order) return;
    const curOn = ['task', 'block_survey', 'rest', 'block_ready', 'baseline_done'].includes(stage);
    once(el, sess.order.join() + sess.block_index + stage + sess.blocks.map(b => b.status).join(), sess.order.map((cnd, i) =>
      `<div class="node ${sess.blocks[i].status === 'completed' ? 'done' : ''} ${curOn && i === sess.block_index ? 'cur' : ''}">${SHORT[cnd]}<i></i></div>`).join(''));
  });
  if (split) renderSplit(st, sess, stage, cond);
}

/* step 4 after the last block: "모든 절차 완료" → (세션 종료) → "세션 저장 완료" */
function renderFinish(sess, stage) {
  const finished = sess.active && stage === 'finished', ended = !sess.active && Boolean(sess.ended);
  const show = finished || ended;
  $('#finishBox').hidden = !show;
  $('.pre-block').hidden = show; $('#blockStartFirst').hidden = show; $('#s4Hint').hidden = show;
  setText('#s4Title', finished ? '모든 절차 완료' : ended ? '세션 저장 완료' : '본실험 진행');
  if (!show) return;
  const c = S.cloud, dir = String(sess.dir || '');
  setText('#finishSub', finished ? '네 조건과 사후 설문이 모두 저장되었습니다. 인터뷰를 마친 뒤 세션을 종료하세요.'
    : `${sess.participant || ''} 참가자의 기록이 모두 저장되었습니다.`);
  setText('#finishDir', dir.split(/[\\/]/).slice(-2).join('\\') || '–');
  $('#finishDir').title = dir;
  setText('#finishCloud', !c.configured ? '미설정 · 이 PC에만 저장' : c.pending ? `업로드 대기 ${c.pending}건` : `업로드 완료 ${c.uploaded}건`);
  const actions = finished ? '<button class="btn primary" data-act="session_end">세션 종료</button>'
    : '<button class="btn primary" data-act="new">다음 참가자</button><button class="btn ghost" data-act="shutdown">프로그램 종료</button>';
  once($('#finishActions'), actions, actions);
  setText('#finishHint', finished ? 'BioSync 창에서 ■ Stop을 눌러 센서 원본 저장도 끝내 주세요.'
    : c.configured && c.pending ? '업로드가 남아 있어도 기록은 이 PC에 있습니다. 다음에 프로그램을 켜면 이어서 전송합니다.' : '');
}
$('#openResults').addEventListener('click', () => send('open_results'));
$('#finishActions').addEventListener('click', e => {
  const a = e.target.closest('button')?.dataset.act; if (!a) return;
  if (a === 'session_end') { if (confirm('세션을 종료할까요?\n종료하면 같은 ID로 이어서 진행할 수 없습니다.')) send('session_end', { reason: 'completed' }); }
  else if (a === 'new') { step = 0; render(); }
  else if (a === 'shutdown' && confirm('프로그램을 종료할까요?\n참가자 화면도 함께 닫힙니다.')) {
    send('shutdown');
    setTimeout(() => { document.body.innerHTML = '<p style="position:fixed;inset:0;display:grid;place-items:center;margin:0;font:600 20px var(--body)">프로그램이 종료되었습니다. 이 창을 닫아도 됩니다.</p>'; }, 800);
  }
});

function renderSplit(st, sess, stage, cond) {
  const measuring = S.mode === 'baseline' || S.mode === 'test';
  $('#mDot').className = `dot ${measuring ? (S.signal_lost ? 'bad' : 'live') : ''}`;
  $('#mLabel').textContent = measuring ? (S.signal_lost ? '신호 끊김 감지' : '측정중') : stage === 'rest' ? '휴식' : '대기';
  setText('#vRR', fmt(S.sensor.respiration_rate)); setText('#vHR', fmt(S.sensor.hr, 0)); setText('#vEDA', fmt(S.sensor.eda, 2));
  const total = S.mode === 'baseline' ? st.baseline_seconds : stage === 'rest' ? st.rest_seconds : st.task_seconds;
  const rem = sess.remaining_s;
  ring($('#ringLive'), rem != null ? rem / total : 1, rem != null ? clock(rem) : clock(st.task_seconds));

  let title = '', sub = '', tiles = '', actions = '', hint = '';
  const n = (sess.block_index ?? 0) + 1;
  if (S.mode === 'baseline') {
    title = '베이스라인 측정 중'; sub = '참가자가 말하거나 움직이지 않고 자연스럽게 호흡하도록 해 주세요. 시간이 되면 자동으로 끝납니다.';
    tiles = tile('호흡수', `${fmt(S.sensor.respiration_rate)}`) + tile('심박수', fmt(S.sensor.hr, 0)) + tile('EDA', fmt(S.sensor.eda, 3)) + tile('신호', S.signal_lost ? '끊김 있음' : '정상');
    actions = '<button class="btn ghost danger" data-act="baseline_cancel">측정 취소</button>';
  } else if (stage === 'task') {
    const t = sess.task || {};
    title = `${n}번째 조건 · ${KO[cond]}`; sub = '참가자가 독해 과제를 하고 있습니다. 시간이 되면 자동으로 끝나고 설문이 표시됩니다.';
    tiles = tile('응답 문항', `${t.answered ?? 0} / ${t.total_questions ?? 0}`) + tile('정답', t.correct ?? 0)
      + tile('TILO 각도', `${fmt(S.angle_deg, 1)}°`) + tile('조명', `${fmt(S.light.level, 0)}%`)
      + tile('목표 호흡수', fmt(S.target_rr, 2)) + tile('신호', S.signal_lost ? '끊김 있음' : '정상');
    actions = '<button class="btn ghost danger" data-act="block_abort">블록 중단</button>';
    hint = t.total_questions && t.answered >= t.total_questions ? '준비된 문항을 모두 풀었습니다. 정식 실험 전 지문을 더 넣어 주세요.' : '';
  } else if (stage === 'block_survey') {
    title = `${n}번째 조건 설문`; sub = '참가자가 스트레스·작업부하 설문에 응답하고 있습니다. 제출하면 자동으로 휴식으로 넘어갑니다.';
    tiles = blockTiles(sess.blocks[sess.block_index]);
  } else if (stage === 'rest' || stage === 'block_ready') {
    const need = blockNeeds(cond);
    title = stage === 'rest' ? '휴식 중' : `${n}번째 조건 준비`; sub = `다음 조건: ${KO[cond]} · 참가자의 불편감을 구두로 확인해 주세요.`;
    tiles = blockTiles(sess.blocks[sess.block_index - 1]);
    actions = `<button class="btn primary" data-act="block_start" ${stage === 'rest' || need.length ? 'disabled' : ''}>${n}번째 과제 시작</button>`;
    hint = need.length ? `시작하려면 필요: ${need.join(' · ')}` : stage === 'rest' ? '최소 휴식 시간이 끝나면 다음 과제를 시작할 수 있습니다.' : '';
  } else if (stage === 'post_survey') {
    title = '사후 설문'; sub = '참가자가 사후 설문에 응답하고 있습니다.'; tiles = blockTiles(sess.blocks[3]);
  } else if (stage === 'finished') {
    title = '모든 절차 완료'; sub = '사후 설문까지 저장되었습니다. 인터뷰 후 세션을 종료하세요.';
    actions = '<button class="btn primary" data-act="session_end">세션 종료 · 저장 마무리</button>';
    hint = 'BioSync 창에서 ■ Stop을 눌러 센서 원본 저장을 끝내는 것을 잊지 마세요.';
  } else {
    title = '세션 종료됨'; sub = `저장 위치: ${sess.dir || ''}`;
    tiles = tile('시트 업로드 대기', `${S.cloud.pending}건`) + tile('업로드 완료', `${S.cloud.uploaded}건`);
    actions = '<button class="btn primary" data-act="new">다음 참가자</button>';
  }
  setText('#lpTitle', title); setText('#lpSub', sub); setText('#lpHint', hint);
  $('#lpTiles').innerHTML = tiles;
  once($('#lpActions'), actions, actions);
}
function blockTiles(b) {
  if (!b?.physio) return '';
  return tile('직전 평균 호흡수', fmt(b.physio.mean_rr_bpm, 2)) + tile('목표', fmt(S.session.target_rr, 2))
    + tile('유효 신호', `${b.physio.valid_percent ?? '–'}%`) + tile('정답률', b.task?.accuracy != null ? `${Math.round(b.task.accuracy * 100)}%` : '–');
}

function renderControl() {
  $('#ctrl-menu').hidden = ctrlPage !== 'menu'; $('#ctrl-params').hidden = ctrlPage !== 'params'; $('#ctrl-run').hidden = ctrlPage !== 'run';
  if (ctrlPage !== 'run') return;
  const running = S.mode === 'control', btn = $('#cToggle');
  btn.textContent = running ? 'Stop' : 'Start'; btn.classList.toggle('stop', running);
  btn.disabled = !running && S.mode !== 'idle';
  const lo = running ? S.control.min_angle : Number($('#cMin').value), hi = running ? S.control.max_angle : Number($('#cMax').value);
  const expand = running && S.control.motion && hi !== lo ? (S.angle_deg - hi) / (lo - hi) : 0;
  const level = S.light.level / 100, orb = $('#orb');
  orb.style.transform = `scaleX(${1 + 0.4 * Math.max(0, Math.min(1, expand))})`;
  orb.style.opacity = 0.25 + 0.75 * level; orb.style.boxShadow = `0 0 ${60 * level}px ${18 * level}px rgba(190,225,255,${0.7 * level})`;
  $('#cPhase').textContent = running ? (S.phase === 'inspiration' ? '팽창 · 들숨' : '수축 · 날숨') : '대기';
  $('#cAngle').textContent = `${fmt(S.angle_deg, 1)}°`; $('#cLevel').textContent = `${fmt(S.light.level, 0)}%`; $('#cCount').textContent = running ? S.cycle : 0;
}

paintOrderPick(); paintConn(); connect(); render();


