/* Measurement monitor for the baseline and the four task blocks. The server owns the timer. */
const taskMonitor = (() => {
  const stages = ['baseline','baseline_done','task_ready','task','block_survey','rest','block_ready','post_survey'];
  const signals = [
    {key:'respiration_rate', label:'호흡수', color:'#ffffff', unit:'회/분', digits:1, span:2},
    {key:'hr', label:'심박수', color:'#496e83', unit:'bpm', digits:0, span:6},
    {key:'eda', label:'EDA', color:'#456856', unit:'µS', digits:3, span:.1}
  ];
  const W = 360, H = 237;
  const filter = document.querySelector('#tmFilter');
  const chart = document.querySelector('#tmChart');
  const tip = document.querySelector('#tmTip');
  let block = '', rows = [], revision = 0, lastPaint = '', duration = 300, hoverX = null;

  function sample(state) {
    const session = state.session;
    if (!session.active || !stages.includes(session.stage)) {
      block = ''; rows = []; return;
    }
    const id = JSON.stringify([session.dir, session.participant, session.block_index, session.stage]);
    const t = Math.floor(session.stage_elapsed);
    if (!Number.isFinite(t)) return;
    if (id !== block || t < rows.at(-1)?.t) {
      block = id; rows = []; revision++;
    }
    if (rows.at(-1)?.t === t) return;
    const row = {t};
    for (const {key} of signals) row[key] = state.checks[key] ? state.sensor[key] : null;
    rows.push(row);
    if (rows.length > 61) rows.shift();
    revision++;
  }

  /* Smooth line through points (Catmull-Rom → Bézier), so the trace reads like a breath, not a staircase. */
  function curve(path, pts) {
    path.moveTo(pts[0].x, pts[0].y);
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[i-1] || pts[i], p1 = pts[i], p2 = pts[i+1], p3 = pts[i+2] || p2;
      path.bezierCurveTo(p1.x+(p2.x-p0.x)/6, p1.y+(p2.y-p0.y)/6, p2.x-(p3.x-p1.x)/6, p2.y-(p3.y-p1.y)/6, p2.x, p2.y);
    }
  }

  function draw() {
    const keys = filter.value.split(',');
    const selected = signals.filter(s => filter.value === 'all' || keys.includes(s.key));
    const ctx = chart.getContext('2d');
    chart.width = W * 3; chart.height = H * 3;
    ctx.scale(3, 3);
    const end = rows.at(-1)?.t ?? 0;
    const windowSize = Math.min(60, duration);
    const start = Math.max(0, end - windowSize);
    const visible = rows.filter(row => row.t >= start);
    const xOf = t => 4 + (W - 8) * (t - start) / windowSize;
    const lane = H / selected.length;
    // vertical guides every quarter of the window
    ctx.strokeStyle = '#ffffff55'; ctx.lineWidth = .5;
    for (let i = 1; i < 4; i++) { const x = 4 + (W - 8) * i / 4; ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, H); ctx.stroke(); }
    const hoverRow = hoverX == null || !visible.length ? null
      : visible.reduce((a, b) => Math.abs(xOf(b.t) - hoverX) < Math.abs(xOf(a.t) - hoverX) ? b : a);
    const lanes = [];
    selected.forEach(({key,color,label,unit,digits,span}, index) => {
      const top = index * lane;
      const yTop = top + 29, yBottom = top + lane - 11;
      const values = visible.map(row => row[key]).filter(Number.isFinite);
      const current = visible.at(-1)?.[key];
      ctx.font = '500 12px Pretendard, sans-serif';
      ctx.fillStyle = '#26332e'; ctx.textAlign = 'left';
      ctx.fillText(label, 3, top + 16);
      ctx.textAlign = 'right';
      ctx.fillText(Number.isFinite(current) ? current.toFixed(digits)+' '+unit : '수신 대기', W-3, top+16);
      ctx.lineWidth = .6; ctx.strokeStyle = '#ffffff99'; ctx.setLineDash([2,4]);
      ctx.beginPath(); ctx.moveTo(3,yBottom); ctx.lineTo(W-3,yBottom); ctx.stroke(); ctx.setLineDash([]);
      if (!values.length) { lanes.push(null); return; }
      const low = Math.min(...values), high = Math.max(...values);
      const range = Math.max(span, (high-low)*1.25);
      const middle = (low+high)/2;
      const yOf = v => (yTop+yBottom)/2-(v-middle)/range*(yBottom-yTop);
      lanes.push({key, color, unit, digits, label, yOf});
      const fill = ctx.createLinearGradient(0,yTop,0,yBottom);
      fill.addColorStop(0,color+'40'); fill.addColorStop(1,color+'00');
      let points = [];
      function flush() {
        if (!points.length) return;
        const line = new Path2D();
        curve(line, points);
        const last = points.at(-1);
        const area = new Path2D(line);
        area.lineTo(last.x,yBottom); area.lineTo(points[0].x,yBottom); area.closePath();
        ctx.fillStyle = fill; ctx.fill(area);
        ctx.strokeStyle = color; ctx.lineWidth = 1.7; ctx.lineJoin = 'round'; ctx.lineCap = 'round'; ctx.stroke(line);
        if (last.t === end || points.length === 1) {
          ctx.beginPath(); ctx.arc(last.x,last.y,6,0,2*Math.PI); ctx.fillStyle = color+'33'; ctx.fill();
          ctx.beginPath(); ctx.arc(last.x,last.y,3,0,2*Math.PI);
          ctx.fillStyle = color; ctx.fill(); ctx.strokeStyle = '#fff'; ctx.lineWidth = 1; ctx.stroke();
        }
        points = [];
      }
      for (const row of visible) {
        if (!Number.isFinite(row[key])) { flush(); continue; }
        if (points.length && row.t !== points.at(-1).t+1) flush();
        points.push({x:xOf(row.t), y:yOf(row[key]), t:row.t});
      }
      flush();
    });
    // hover crosshair + readout
    if (hoverRow) {
      const x = xOf(hoverRow.t);
      ctx.strokeStyle = '#26332e66'; ctx.lineWidth = .8; ctx.setLineDash([3,3]);
      ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, H); ctx.stroke(); ctx.setLineDash([]);
      const lines = [];
      lanes.forEach(l => {
        if (!l) return;
        const v = hoverRow[l.key];
        if (Number.isFinite(v)) {
          ctx.beginPath(); ctx.arc(x, l.yOf(v), 3.2, 0, 2*Math.PI);
          ctx.fillStyle = l.color; ctx.fill(); ctx.strokeStyle = '#26332e'; ctx.lineWidth = .8; ctx.stroke();
        }
        lines.push('<span><i style="background:'+l.color+'"></i>'+l.label+'<b>'+(Number.isFinite(v) ? v.toFixed(l.digits)+' '+l.unit : '—')+'</b></span>');
      });
      tip.innerHTML = '<time>'+clock(hoverRow.t)+'</time>'+lines.join('');
      tip.hidden = false;
      const box = chart.getBoundingClientRect(), scale = box.width / W;
      const left = x * scale;
      tip.style.left = (left > box.width - 150 ? left - 142 : left + 12) + 'px';
    } else tip.hidden = true;
    $('.tm-axis span').textContent = clock(start);
    setText('#tmMid',clock(start+windowSize/2)); setText('#tmEnd',clock(start+windowSize));
    $('#tmLegend').textContent = selected.length === 1 ? selected[0].label : '신호별 독립 축';
  }
  filter.addEventListener('change', () => { draw(); filter.blur(); });
  chart.addEventListener('pointermove', e => {
    const box = chart.getBoundingClientRect();
    hoverX = (e.clientX - box.left) / box.width * W; draw();
  });
  chart.addEventListener('pointerleave', () => { hoverX = null; draw(); });

  function bump(sel, text) {             // brief lift when a live value changes
    const el = $(sel); if (!el || el.textContent === text) return;
    el.textContent = text;
    el.classList.remove('tick'); void el.offsetWidth; el.classList.add('tick');
  }

  function paint(state) {
    const {checks,sensor,session,settings} = state;
    const stage = session.stage;
    const baseline = stage === 'baseline';
    duration = Math.max(1, baseline ? settings.baseline_seconds : settings.task_seconds);
    bump('#tmRR',fmt(checks.respiration_rate ? sensor.respiration_rate : null));
    const base = session.baseline_rr, live = checks.respiration_rate ? sensor.respiration_rate : null;
    setText('#tmBase', base != null ? '베이스라인 '+fmt(base) : '');
    bump('#tmHR',fmt(checks.hr ? sensor.hr : null,0));
    bump('#tmEDA',fmt(checks.eda ? sensor.eda : null,3));
    const quality = state.signal_lost ? 'LOST' : checks.sensors_ok ? 'GOOD' : 'WAIT';
    setText('#tmQuality', quality);
    $('#tmQualityCard').dataset.q = quality.toLowerCase();

    const running = stage === 'task' || baseline;
    const survey = stage === 'block_survey' || stage === 'post_survey';
    const ready = stage === 'baseline_done' || stage === 'block_ready';
    const rest = stage === 'rest', armed = stage === 'task_ready';
    $('#taskMonitor').classList.toggle('is-baseline', baseline);
    $('#tmTitle').hidden = !baseline; $('#tmOrder').hidden = baseline;
    const status = $('#tmStage');
    status.dataset.state = running ? 'task' : survey ? 'survey' : 'wait';
    setText('#tmStage', baseline ? '측정 중' : running ? '과제 진행 중' : survey ? '설문 중'
      : armed ? '참가자 시작 대기' : rest ? '휴식 중' : '대기 중');
    const n = session.block_index + 1;
    const name = nameOf(session, session.block_index), nb = session.order.length;
    const stopped = session.blocks[session.block_index]?.status === 'aborted';
    setText('#tmTaskLabel', baseline ? 'Time' : stage === 'post_survey' ? '사후 설문' : '과제 '+n+' / '+nb);
    const restOver = rest && session.remaining_s === 0;
    // during rest: how far the live rate is from this participant's baseline (within 10 % counts as recovered)
    const diff = rest && base != null && live != null ? live - base : null;
    const calm = diff != null && Math.abs(diff) <= base * 0.1;
    setText('#tmSub', baseline ? '자연 호흡 · 말하지 않기'
      : rest ? (diff != null ? '베이스라인 대비 '+(diff >= 0 ? '+' : '')+fmt(diff)+' bpm'+(calm ? ' · 회복' : '')
                             : restOver ? '안정되면 대기 종료' : '휴식 · 기본 1분')
      : armed ? '참가자가 과제 시작을 누르면 시작' : stage === 'post_survey' ? '' : name || '');
    $('#tmSub').classList.toggle('calm', diff != null && calm);
    $('#tmSub').classList.toggle('high', diff != null && !calm);
    const remaining = running || rest ? session.remaining_s : null;   // timer off during survey
    setText('#tmTime', remaining != null ? clock(remaining) : armed ? clock(settings.task_seconds) : '—');
    const dial = $('.tm-dial');
    dial.classList.toggle('inactive', !running);
    dial.classList.toggle('running', running);
    const total = baseline ? settings.baseline_seconds : rest ? settings.rest_seconds : settings.task_seconds;
    const fraction = remaining != null && total ? Math.max(0, Math.min(1, remaining / total)) : running ? 1 : 0;
    dial.style.setProperty('--left', (fraction * 100).toFixed(2));

    const button = $('#tmStop');
    const missing = ready ? blockNeeds(session.order[session.block_index]) : [];
    button.disabled = !running && !rest && !armed && (!ready || missing.length > 0);
    setText('#tmStop', running ? 'STOP' : rest ? '대기 종료' : armed ? '취소' : ready ? 'START' : '대기');
    button.classList.toggle('go', (ready && !missing.length) || restOver);
    button.classList.toggle('wide', rest || armed);
    const action = baseline ? '베이스라인 측정 취소' : running ? '현재 과제 중단' : rest ? '휴식 끝내고 다음 과제 준비'
      : armed ? '참가자 시작 대기 취소' : ready ? (stopped ? '같은 과제 다시 시작' : '과제 시작') : '대기 중';
    button.setAttribute('aria-label',action);
    button.title = missing.length ? '연결 확인: '+missing.join(', ') : action;

    if (!baseline) {
      const symbols = {Static:'S', Motion:'M', Light:'L', 'Light+Motion':'LM'};
      const waiting = !running && !survey;
      const position = waiting ? Math.max(0, session.block_index - 0.5) : session.block_index;
      const progress = position / Math.max(1, session.order.length - 1);
      $('#tmOrder').style.setProperty('--progress', (100 * progress) + '%');
      once($('#tmOrder'),session.order.join()+session.labels+session.block_index+stage,session.order.map((c,i) =>
        '<li title="'+(i+1)+' / '+nb+' · '+nameOf(session,i)+'" aria-label="'+(i+1)+' / '+nb+' · '+nameOf(session,i)+'" '+
        (i===session.block_index?(waiting?'class="upcoming"':'aria-current="step"'):i<session.block_index?'class="complete"':'')+'>'+(isTT(session) ? String(nameOf(session,i)).slice(0,2) : symbols[c])+'</li>').join(''));
    }
    const signature = revision+'/'+duration+'/'+hoverX;
    if (lastPaint !== signature) { draw(); lastPaint = signature; }
  }
  return {sample,paint,stages};
})();
