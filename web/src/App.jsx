import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity, AppWindow, ArrowRight, Check, ChevronDown, ChevronRight, CircleDot, Database, Gauge,
  FolderOpen, HeartPulse, Info, Play, RotateCcw, Save, Settings2, SlidersHorizontal,
  Square, Timer, Usb, Waves,
} from 'lucide-react'
import { Line, LineChart, ResponsiveContainer, Tooltip, YAxis } from 'recharts'
import './App.css'

const WS_URL = 'ws://127.0.0.1:8765'
const CONDITIONS = [
  { id: 'Static', title: 'Static', desc: '움직임과 조명 없이 기록' },
  { id: 'Light', title: 'Light', desc: '조명 조건만 기록' },
  { id: 'Motion', title: 'Motion', desc: 'TILO 호흡 움직임' },
  { id: 'Light+Motion', title: 'Light + Motion', desc: '조명과 움직임 결합' },
]
const STEPS = [
  { id: 'setup', label: '장치 준비', icon: Usb },
  { id: 'design', label: '실험 설계', icon: SlidersHorizontal },
  { id: 'baseline', label: 'Baseline', icon: Waves },
  { id: 'run', label: '실험 실행', icon: Play },
]

const fmt = (value, digits = 2) => typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '--'
const clock = (seconds = 0) => `${Math.floor(seconds / 60).toString().padStart(2, '0')}:${Math.floor(seconds % 60).toString().padStart(2, '0')}`
const safeLabel = value => (value || 'session').trim().replace(/[^0-9A-Za-z가-힣_.-]+/g, '_').replace(/^[._]+|[._]+$/g, '') || 'session'
const compactPath = value => {
  if (!value) return '선택되지 않음'
  const parts = value.replace(/\\/g, '/').split('/').filter(Boolean)
  return parts.length > 2 ? `…/${parts.slice(-2).join('/')}` : value
}

function InfoTip({ children }) {
  return <span className="info-tip" tabIndex="0" aria-label={children}><Info size={13}/><span className="tooltip-card">{children}</span></span>
}
function Field({ label, children, hint, tooltip }) {
  return <label className="field"><span className="field-label">{label}{tooltip && <InfoTip>{tooltip}</InfoTip>}</span>{children}{hint && <small>{hint}</small>}</label>
}
function StatusDot({ ok, warn = false }) { return <span className={`dot ${ok ? 'ok' : ''} ${warn ? 'warn' : ''}`} /> }
function Metric({ label, value, unit, icon: Icon, live = false }) {
  return <div className={`metric ${live ? 'live' : ''}`}><div className="metric-label">{Icon && <Icon size={15}/>} {label}</div><strong>{value}<small>{unit}</small></strong></div>
}

function App() {
  const socketRef = useRef(null)
  const hydratedRef = useRef(false)
  const biosyncRootEditingRef = useRef(false)
  const biosyncExeEditingRef = useRef(false)
  const previousModeRef = useRef('idle')
  const lastHistoryRef = useRef(-1)
  const [connected, setConnected] = useState(false)
  const [workspaceMode, setWorkspaceMode] = useState('experiment')
  const [step, setStep] = useState('setup')
  const [state, setState] = useState({ mode: 'idle', elapsed_s: 0, config: {}, sensor: {}, motor: {}, notice: '', error: '' })
  const [config, setConfig] = useState({ participant: 'pilot', session_name: 'pilot_motion', condition: 'Motion', direction: 'slower', percent: 30, min_angle: -10, max_angle: 0, motor_velocity: 65 })
  const [biosyncRoot, setBiosyncRoot] = useState('')
  const [biosyncExe, setBiosyncExe] = useState('')
  const [motorPort, setMotorPort] = useState('COM6')
  const [motorId, setMotorId] = useState('1')
  const [manualRR, setManualRR] = useState(12)
  const [history, setHistory] = useState([])
  const [configSaved, setConfigSaved] = useState(false)
  const [controlBaseline, setControlBaseline] = useState(12)
  const [controlRatio, setControlRatio] = useState(100)
  const [controlMinAngle, setControlMinAngle] = useState(-10)
  const [controlMaxAngle, setControlMaxAngle] = useState(0)
  const [controlCycle, setControlCycle] = useState(5)

  useEffect(() => {
    let retry
    const open = () => {
      const ws = new WebSocket(WS_URL)
      socketRef.current = ws
      ws.onopen = () => setConnected(true)
      ws.onmessage = event => {
        const next = JSON.parse(event.data)
        setState(next)
        if (!biosyncRootEditingRef.current && next.biosync_root) setBiosyncRoot(next.biosync_root)
        if (!biosyncExeEditingRef.current && next.biosync_exe !== undefined) setBiosyncExe(next.biosync_exe || '')
        if (!hydratedRef.current && next.config) {
          setConfig(current => ({ ...current, ...next.config }))
          hydratedRef.current = true
        }
        const tick = Math.floor((next.elapsed_s || 0) * 2)
        if (next.mode !== 'idle' && tick !== lastHistoryRef.current) {
          lastHistoryRef.current = tick
          setHistory(items => [...items.slice(-119), { t: next.elapsed_s, rr: next.sensor?.respiration_rate, hr: next.sensor?.hr, eda: next.sensor?.eda, angle: next.angle_deg }])
        }
        if (previousModeRef.current === 'baseline' && next.mode === 'idle' && next.baseline_rr) setStep('design')
        previousModeRef.current = next.mode
      }
      ws.onclose = () => { setConnected(false); retry = setTimeout(open, 1200) }
      ws.onerror = () => ws.close()
    }
    open()
    return () => { clearTimeout(retry); socketRef.current?.close() }
  }, [])

  const send = (command, extra = {}) => {
    if (socketRef.current?.readyState === WebSocket.OPEN) socketRef.current.send(JSON.stringify({ command, ...extra }))
  }
  const syncConfig = () => { send('set_config', config); setConfigSaved(true); setTimeout(() => setConfigSaved(false), 1800) }
  const act = (command, extra = {}) => { send('set_config', config); setTimeout(() => send(command, extra), 80) }
  const update = key => event => {
    const value = event.target.type === 'number' ? Number(event.target.value) : event.target.value
    setConfig(v => ({ ...v, [key]: value })); setConfigSaved(false)
  }

  const controlTarget = Number(controlBaseline) * Number(controlRatio) / 100
  const calculatedControlCycle = controlTarget > 0 ? 60 / controlTarget : 0
  const applyControlRatio = (ratio, baseline = controlBaseline) => {
    const nextTarget = Number(baseline) * Number(ratio) / 100
    setControlRatio(ratio)
    if (nextTarget > 0) setControlCycle(Number((60 / nextTarget).toFixed(2)))
  }
  const updateControlBaseline = event => {
    const next = Number(event.target.value)
    setControlBaseline(next)
    const nextTarget = next * Number(controlRatio) / 100
    if (nextTarget > 0) setControlCycle(Number((60 / nextTarget).toFixed(2)))
  }
  const activeCycleDuration = state.mode === 'control' ? state.control?.cycle_duration : state.cycle_duration
  const cycleProgress = useMemo(() => !activeCycleDuration || !['test', 'control'].includes(state.mode) ? 0 : (state.elapsed_s % activeCycleDuration) / activeCycleDuration, [state.elapsed_s, activeCycleDuration, state.mode])
  const breathScale = 0.72 + Math.max(0, Math.min(1, cycleProgress <= .458 ? cycleProgress / .458 : 1 - (cycleProgress - .458) / .542)) * .28
  const modeLabel = state.mode === 'baseline' ? 'Baseline 기록 중' : state.mode === 'test' ? '실험 진행 중' : state.mode === 'control' ? 'TILO 제어 중' : '대기'
  const phaseLabel = state.phase === 'inspiration' ? '팽창 · 들숨' : state.phase === 'expiration' ? '수축 · 날숨' : state.phase === 'returning_home' ? '초기 위치 복귀' : modeLabel
  const motionRequired = ['Motion', 'Light+Motion'].includes(config.condition)
  const setupReady = connected && (!motionRequired || state.motor?.connected)
  const baselineReady = Boolean(state.baseline_rr)
  const testReady = setupReady && baselineReady && state.mode === 'idle'
  const outputPreview = `${state.results_root || '...\\results'}\\YYYY-MM-DD_HH-MM-SS_${safeLabel(config.session_name)}\\test_log.csv`
  const go = next => { if (next === 'design') syncConfig(); setStep(next); window.scrollTo({ top: 0, behavior: 'smooth' }) }

  const startDirectControl = () => send('tilo_control_start', {
    baseline_rr: Number(controlBaseline),
    ratio_percent: Number(controlRatio),
    min_angle: Number(controlMinAngle),
    max_angle: Number(controlMaxAngle),
    cycle_duration: Number(controlCycle),
  })

  const stepContent = {
    setup: <>
      <div className="page-heading"><div><span className="kicker">STEP 1</span><h2>장치를 먼저 준비해요</h2><p>한 번 연결하면 이후 단계에서는 실험 설정과 기록에만 집중할 수 있어요.</p></div><Settings2 size={25}/></div>
      <div className="device-stack">
        <section className="device-card">
          <div className="device-head"><div className="device-icon"><Database size={20}/></div><div><h3>BioSync</h3><p>원본 센서 기록 세션을 실시간으로 읽습니다.</p></div><span className={`status-chip ${state.biosync_alive ? 'ready' : ''}`}><StatusDot ok={state.biosync_alive}/>{state.biosync_alive ? '세션 연결됨' : '세션 대기'}</span></div>
          <div className="picker-label">Recordings 폴더 <InfoTip>BioSync 원본 기록 폴더입니다. Zephyr의 호흡 파형·호흡수·심박수와 E4의 EDA CSV가 세션별로 저장됩니다. 대시보드는 이 파일을 읽기만 하며 통합 로그는 results 폴더에 별도로 저장합니다.</InfoTip></div>
          <button className="picker-button" onClick={() => send('choose_biosync_root')}><span className="picker-icon"><FolderOpen size={20}/></span><span className="picker-copy"><b>폴더 선택</b><small>{compactPath(biosyncRoot)}</small></span><ChevronRight size={17}/></button>
          <div className="quick-actions"><button className="secondary" onClick={() => send('choose_biosync_exe')}><AppWindow size={16}/>BioSync 앱 선택</button><button disabled={!biosyncExe} onClick={() => send('launch_biosync', { path: biosyncExe })}>BioSync 열기</button></div>
          <details className="manual-path"><summary><ChevronDown size={13}/>직접 경로 입력</summary><Field label="Recordings 경로"><div className="inline"><input value={biosyncRoot} onFocus={() => { biosyncRootEditingRef.current = true }} onBlur={() => { biosyncRootEditingRef.current = false }} onChange={e => setBiosyncRoot(e.target.value)}/><button onClick={() => send('set_biosync_root', { path: biosyncRoot })}>적용</button></div></Field><Field label="BioSync.exe 경로"><input value={biosyncExe} onFocus={() => { biosyncExeEditingRef.current = true }} onBlur={() => { biosyncExeEditingRef.current = false }} onChange={e => setBiosyncExe(e.target.value)} placeholder="C:\...\BioSync.exe"/></Field></details>
          <div className="card-footer"><span>{state.biosync_status}</span><button className="text-button" onClick={() => send('attach_biosync')}>최신 세션 다시 찾기</button></div>
        </section>
        <section className="device-card">
          <div className="device-head"><div className="device-icon blue"><Usb size={20}/></div><div><h3>U2D2 · Dynamixel</h3><p>Protocol 2.0 · 1 Mbps · 현재 위치를 초기 위치로 저장</p></div><span className={`status-chip ${state.motor?.connected ? 'ready' : ''}`}><StatusDot ok={state.motor?.connected}/>{state.motor?.connected ? `ID ${state.motor.id} 연결됨` : '연결 필요'}</span></div>
          <div className="form-grid compact"><Field label="COM 포트" tooltip="U2D2가 연결된 Windows 포트입니다. 현재 장비는 COM6으로 확인했습니다. Dynamixel Wizard와 동시에 사용할 수 없습니다."><input value={motorPort} onChange={e => setMotorPort(e.target.value)}/></Field><Field label="Motor ID" tooltip="제어할 Dynamixel의 장치 ID입니다. 현재 XM540-W270은 ID 1입니다. auto를 입력하면 ID 0–9를 순서대로 탐색합니다."><input value={motorId} onChange={e => setMotorId(e.target.value)} placeholder="auto"/></Field></div>
          <div className="button-row"><button onClick={() => act('connect_motor', { port: motorPort, id: motorId })}>모터 연결</button><button className="secondary" onClick={() => send('return_home')}><RotateCcw size={15}/>초기 위치 복귀</button><button className="text-button" onClick={() => send('disconnect_motor')}>연결 해제</button></div>
          <div className="card-footer"><span>{state.motor?.status || 'Disconnected'}</span><span>Position {state.motor?.present ?? '--'}</span></div>
        </section>
      </div>
      <div className="next-row"><div className="readiness"><Check size={16}/>{setupReady ? '실험 설계를 시작할 준비가 됐어요.' : 'Motion 조건은 모터 연결이 필요해요.'}</div><button disabled={!setupReady} onClick={() => go('design')}>실험 설계로<ArrowRight size={16}/></button></div>
    </>,
    design: <>
      <div className="page-heading"><div><span className="kicker">STEP 2</span><h2>이번 세션을 설계해요</h2><p>조건과 호흡 유도 강도를 정하면 목표 리듬을 자동으로 계산합니다.</p></div><SlidersHorizontal size={25}/></div>
      <section className="form-section"><div className="section-label"><span>01</span><div><h3>세션 정보</h3><p>저장 폴더를 나중에도 알아보기 쉽게 지정하세요.</p></div></div><div className="form-grid"><Field label="참가자 ID" tooltip="로그와 metadata.json에 기록되는 익명 참가자 식별자입니다."><input value={config.participant} onChange={update('participant')}/></Field><Field label="저장 이름" tooltip="TEST START 시 생성되는 결과 폴더 이름입니다. 실제 폴더는 날짜_시간_저장이름 형식이며 내부에 test_log.csv와 metadata.json이 저장됩니다."><input value={config.session_name} onChange={update('session_name')}/></Field></div><div className="path-preview"><Save size={16}/><div><small>저장 예정 위치</small><code>{outputPreview}</code></div></div></section>
      <section className="form-section"><div className="section-label"><span>02</span><div><h3>실험 조건</h3><p>현재 조명 제어는 로그 구조만 준비되어 있습니다.</p></div></div><div className="condition-grid">{CONDITIONS.map(item => <button key={item.id} className={`condition-card ${config.condition === item.id ? 'selected' : ''}`} onClick={() => { setConfig(v => ({ ...v, condition: item.id })); setConfigSaved(false) }}><span className="radio">{config.condition === item.id && <i/>}</span><b>{item.title}</b><small>{item.desc}</small></button>)}</div></section>
      <section className="form-section"><div className="section-label"><span>03</span><div><h3>호흡 유도와 움직임</h3><p>변화율은 호흡수(breaths/min)에 적용됩니다.</p></div></div><div className="form-grid"><Field label="Baseline 대비" tooltip="느리게를 선택하면 Baseline 호흡수에서 설정 비율만큼 낮추고, 빠르게는 높입니다."><select value={config.direction} onChange={update('direction')}><option value="slower">느리게</option><option value="faster">빠르게</option></select></Field><Field label="변화율 (%)" tooltip="호흡 주기 시간이 아니라 breaths/min 값에 적용합니다. 예: 12회/분을 30% 느리게 하면 8.4회/분, 한 주기는 약 7.14초입니다."><input type="number" min="0" max="94" step="1" value={config.percent} onChange={update('percent')}/></Field><Field label="최소 상대각 (°)" tooltip="한 주기에서 가장 많이 팽창하는 지점입니다. 현재 TILO 조립 방향은 음수일수록 더 크게 팽창합니다. -65°는 초기 위치에서 65° 역방향 회전하는 큰 범위이므로 -10°~-30°부터 시험한 뒤 조정하세요."><input type="number" value={config.min_angle} onChange={update('min_angle')}/></Field><Field label="최대 상대각 (°)" tooltip="한 주기에서 가장 수축한 지점입니다. 0°는 모터 연결 시 저장한 초기 위치입니다. 예: 최소 -20°, 최대 0°이면 초기 위치와 20° 팽창 위치 사이를 왕복합니다."><input type="number" value={config.max_angle} onChange={update('max_angle')}/></Field></div><div className="angle-note"><Info size={14}/><span><b>현재 방향:</b> 음수 = 팽창 · 0° = 연결 시 초기 위치. 처음에는 작은 범위로 확인하세요.</span></div><div className="calculation"><span>Baseline RR × {config.direction === 'slower' ? `(1 − ${config.percent}/100)` : `(1 + ${config.percent}/100)`}</span><strong>{state.baseline_rr ? `${fmt(state.target_rr)} breaths/min · ${fmt(state.cycle_duration)} sec/cycle` : 'Baseline 이후 자동 계산'}</strong></div></section>
      <div className="next-row"><button className="secondary" onClick={syncConfig}>{configSaved ? <><Check size={16}/>저장됨</> : '설정 적용'}</button><button onClick={() => { syncConfig(); go('baseline') }}>Baseline으로<ArrowRight size={16}/></button></div>
    </>,
    baseline: <>
      <div className="page-heading"><div><span className="kicker">STEP 3</span><h2>자연 호흡을 측정해요</h2><p>권장 시간은 3–5분입니다. 같은 버튼으로 시작하고 종료합니다.</p></div><Waves size={25}/></div>
      <section className={`baseline-hero ${state.mode === 'baseline' ? 'recording' : ''}`}><div className="recording-ring"><Waves size={30}/><span>{clock(state.mode === 'baseline' ? state.elapsed_s : 0)}</span><small>{state.mode === 'baseline' ? 'RECORDING' : 'READY'}</small></div><div className="baseline-copy"><span className="status-chip"><StatusDot ok={state.biosync_alive} warn={!state.biosync_alive}/>{state.biosync_alive ? 'BioSync 데이터 수신 중' : 'BioSync 세션을 먼저 연결하세요'}</span><h3>{state.mode === 'baseline' ? '편안하게 자연스럽게 호흡해 주세요.' : baselineReady ? `측정값 ${fmt(state.baseline_rr)} breaths/min` : '측정을 시작할 준비가 됐어요.'}</h3><p>Baseline 동안 호흡수·심박수·EDA를 함께 기록하고, 종료 시 평균 호흡수와 목표 주기를 계산합니다.</p>{state.mode === 'baseline' ? <button className="danger big" onClick={() => send('baseline_stop')}><Square size={16}/>BASELINE END</button> : <button className="big" disabled={state.mode !== 'idle' || !state.biosync_alive} onClick={() => { setHistory([]); act('baseline_start') }}><CircleDot size={17}/>BASELINE START</button>}</div></section>
      <section className="manual-panel"><div><b>장비 동작만 먼저 확인할까요?</b><p>BioSync 없이 임시 호흡수를 적용합니다. 정식 참가자 Baseline으로 사용하지 마세요.</p></div><div className="manual-controls"><input type="number" min="6" max="30" value={manualRR} onChange={e => setManualRR(Number(e.target.value))}/><span>breaths/min</span><button className="secondary" onClick={() => act('manual_baseline', { rr: manualRR })}>임시값 적용</button></div></section>
      <div className="baseline-result"><Metric label="Baseline RR" value={fmt(state.baseline_rr)} unit="breaths/min"/><ChevronRight/><Metric label="Target RR" value={fmt(state.target_rr)} unit="breaths/min"/><ChevronRight/><Metric label="한 주기" value={fmt(state.cycle_duration)} unit="sec"/></div>
      <div className="next-row"><button className="secondary" onClick={() => go('design')}>설정 다시 보기</button><button disabled={!baselineReady || state.mode !== 'idle'} onClick={() => go('run')}>실험 실행으로<ArrowRight size={16}/></button></div>
    </>,
    run: <>
      <div className="page-heading"><div><span className="kicker">STEP 4</span><h2>세션을 실행하고 모니터링해요</h2><p>START부터 END까지 센서와 TILO 상태가 하나의 타임라인으로 저장됩니다.</p></div><Activity size={25}/></div>
      <section className={`run-hero ${state.mode === 'test' ? 'running' : ''}`}><div><span className="run-state"><StatusDot ok={state.mode === 'test'}/>{state.mode === 'test' ? 'RECORDING' : 'SESSION READY'}</span><h3>{state.mode === 'test' ? clock(state.elapsed_s) : config.session_name}</h3><p>{config.condition} · Target {fmt(state.target_rr)} breaths/min · {fmt(state.cycle_duration)} sec/cycle</p></div>{state.mode === 'test' ? <button className="danger launch" onClick={() => send('test_stop')}><Square size={18}/>TEST END</button> : <button className="launch" disabled={!testReady} onClick={() => { setHistory([]); act('test_start') }}><Play size={18}/>TEST START</button>}</section>
      <div className="session-grid"><section className="session-card"><h3>현재 설정</h3><dl><div><dt>참가자</dt><dd>{config.participant}</dd></div><div><dt>조건</dt><dd>{config.condition}</dd></div><div><dt>호흡 유도</dt><dd>{config.direction === 'slower' ? '느리게' : '빠르게'} {config.percent}%</dd></div><div><dt>움직임</dt><dd>{config.min_angle}° → {config.max_angle}°</dd></div></dl><button className="text-button" disabled={state.mode === 'test'} onClick={() => go('design')}>설정 수정</button></section><section className={`session-card output-card ${state.mode === 'test' || state.last_saved_path ? 'active' : ''}`}><h3><Save size={17}/>기록 파일</h3><p>{state.mode === 'test' ? '현재 실시간으로 기록 중입니다.' : state.last_saved_path ? '마지막 세션이 안전하게 저장됐습니다.' : 'TEST START를 누르면 이 영역이 활성화됩니다.'}</p><code>{state.active_output_path || state.last_saved_path || outputPreview}</code><div className="save-items"><span><Check/>센서 원본 값</span><span><Check/>TILO phase·position</span><span><Check/>condition·timestamp</span></div></section></div>
      <section className="trend-card"><div className="trend-head"><div><h3>실시간 추세</h3><p>최근 60초 · 호흡수와 심박수</p></div><span>{history.length ? `${history.length} samples` : '데이터 대기'}</span></div><div className="chart-wrap">{history.length > 1 ? <ResponsiveContainer width="100%" height="100%"><LineChart data={history}><YAxis yAxisId="rr" hide domain={['auto','auto']}/><YAxis yAxisId="hr" hide orientation="right" domain={['auto','auto']}/><Tooltip contentStyle={{ borderRadius: 12, border: '1px solid #e4e8ef', fontSize: 12 }} labelFormatter={v => `${Number(v).toFixed(1)} sec`}/><Line yAxisId="rr" type="monotone" dataKey="rr" name="호흡수" stroke="#5b65e8" strokeWidth={2.4} dot={false} connectNulls/><Line yAxisId="hr" type="monotone" dataKey="hr" name="심박수" stroke="#ec6c7a" strokeWidth={2.1} dot={false} connectNulls/></LineChart></ResponsiveContainer> : <div className="empty-chart"><Activity/><span>세션이 시작되면 실시간 추세가 표시됩니다.</span></div>}</div></section>
    </>,
  }

  return <main className="app-shell">
    <header className="app-header"><div className="brand"><div className="brand-mark">T</div><div><span>TILO RESEARCH CONSOLE</span><h1>호흡유도 실험</h1></div></div><div className="header-status"><span><StatusDot ok={connected}/>{connected ? '서버 연결됨' : '서버 연결 중'}</span><b>{modeLabel}</b></div></header>
    {(state.error || state.notice) && <div className={`banner ${state.error ? 'error' : ''}`}><span>{state.error ? '확인 필요' : '안내'}</span>{state.error || state.notice}</div>}
    <nav className="mode-switch" aria-label="작업 모드">
      <button className={workspaceMode === 'experiment' ? 'active' : ''} onClick={() => setWorkspaceMode('experiment')}><Activity size={17}/>실험</button>
      <button className={workspaceMode === 'control' ? 'active' : ''} onClick={() => setWorkspaceMode('control')}><Gauge size={17}/>TILO 제어</button>
    </nav>
    {workspaceMode === 'experiment' ? <>
      <nav className="step-nav">{STEPS.map((item, index) => { const Icon = item.icon; const active = step === item.id; const complete = (item.id === 'setup' && setupReady) || (item.id === 'design' && configSaved) || (item.id === 'baseline' && baselineReady) || (item.id === 'run' && Boolean(state.last_saved_path)); return <button key={item.id} className={`${active ? 'active' : ''} ${complete ? 'complete' : ''}`} onClick={() => go(item.id)}><span className="step-number">{complete ? <Check size={14}/> : index + 1}</span><Icon size={17}/><b>{item.label}</b></button> })}</nav>
      <div className="workspace"><section className="content-panel">{stepContent[step]}</section><aside className="monitor-panel"><div className="monitor-head"><div><span>LIVE MONITOR</span><h2>{phaseLabel}</h2></div><span className={`live-pill ${state.mode !== 'idle' ? 'on' : ''}`}>{state.mode !== 'idle' ? 'LIVE' : 'STANDBY'}</span></div><div className="orb-stage"><div className={`orb ${state.mode === 'test' ? 'active' : ''}`} style={{ transform: `scale(${breathScale})` }}><span>TILO</span></div><small>Cycle {state.cycle || 0} · {fmt(state.angle_deg)}° · Position {state.motor?.present ?? '--'}</small><div className="progress"><i style={{ width: `${cycleProgress * 100}%` }}/></div></div><div className="monitor-metrics"><Metric icon={Waves} label="현재 호흡수" value={fmt(state.sensor?.respiration_rate, 1)} unit="/min" live/><Metric icon={HeartPulse} label="현재 심박수" value={fmt(state.sensor?.hr, 1)} unit="bpm" live/><Metric label="EDA" value={fmt(state.sensor?.eda, 3)} unit="µS"/><Metric label="Resp. waveform" value={fmt(state.sensor?.respiration, 3)} unit=""/></div><div className="monitor-summary"><h3>세션 요약</h3><div><span>Baseline</span><b>{fmt(state.baseline_rr)} /min</b></div><div><span>Target</span><b>{fmt(state.target_rr)} /min</b></div><div><span>Cycle</span><b>{fmt(state.cycle_duration)} sec</b></div><div><span>Elapsed</span><b>{clock(state.elapsed_s)}</b></div></div><div className="connection-mini"><span><StatusDot ok={state.biosync_alive}/>BioSync</span><span><StatusDot ok={state.motor?.connected}/>TILO motor</span></div></aside></div>
      <footer>Light 조건은 현재 로그 구조만 준비되어 있으며 조명 하드웨어 출력은 연결되지 않았습니다.</footer>
    </> : <div className="control-workspace">
      <section className="control-panel">
        <div className="page-heading"><div><span className="kicker">DIRECT CONTROL</span><h2>TILO만 바로 움직여요</h2><p>센서를 측정하거나 실험 파일을 기록하지 않습니다. 입력한 리듬과 각도로 기존 TILO 모션을 반복합니다.</p></div><Gauge size={27}/></div>
        <section className="control-section">
          <div className="control-section-head"><span>01</span><div><h3>모터 연결</h3><p>연결 순간의 위치가 0° 초기 위치로 저장됩니다.</p></div></div>
          <div className="form-grid compact"><Field label="COM 포트" tooltip="노트북에서 U2D2에 할당된 포트입니다. Dynamixel Wizard가 열려 있으면 먼저 연결을 해제하세요."><input value={motorPort} disabled={state.mode === 'control'} onChange={e => setMotorPort(e.target.value)}/></Field><Field label="Motor ID"><input value={motorId} disabled={state.mode === 'control'} onChange={e => setMotorId(e.target.value)} placeholder="auto"/></Field></div>
          <div className="button-row"><button disabled={state.mode === 'control'} onClick={() => act('connect_motor', { port: motorPort, id: motorId })}>모터 연결</button><button className="secondary" disabled={state.mode === 'control'} onClick={() => send('return_home')}><RotateCcw size={15}/>초기 위치 복귀</button><span className="inline-status"><StatusDot ok={state.motor?.connected}/>{state.motor?.connected ? `ID ${state.motor.id} · Position ${state.motor.present}` : '연결 필요'}</span></div>
        </section>
        <section className="control-section">
          <div className="control-section-head"><span>02</span><div><h3>호흡 리듬</h3><p>Baseline 호흡수는 1분 동안의 호흡 횟수입니다.</p></div></div>
          <div className="control-rhythm-grid">
            <Field label="Baseline 호흡수" hint="회/분"><input type="number" min="1" max="60" step="0.1" disabled={state.mode === 'control'} value={controlBaseline} onChange={updateControlBaseline}/></Field>
            <div className="field"><span className="field-label">목표 비율 <InfoTip>Baseline 호흡수의 몇 %로 움직일지 정합니다. 70%는 더 느리게, 100%는 동일하게, 120%는 더 빠르게 움직입니다.</InfoTip></span><div className="ratio-segment">{[70, 100, 120].map(ratio => <button key={ratio} disabled={state.mode === 'control'} className={controlRatio === ratio ? 'active' : ''} onClick={() => applyControlRatio(ratio)}>{ratio}%</button>)}</div></div>
          </div>
          <div className="control-calculation"><div><small>목표 호흡수</small><strong>{fmt(controlTarget)}<span>회/분</span></strong></div><ArrowRight/><div><small>자동 계산 주기</small><strong>{fmt(calculatedControlCycle)}<span>초</span></strong></div></div>
          <Field label="실행 주기 (초)" hint="비율 선택 시 자동 계산되며, 필요하면 직접 수정할 수 있습니다." tooltip="한 번 팽창하고 다시 수축해 초기 위치로 돌아오는 전체 시간입니다."><div className="cycle-input"><Timer size={18}/><input type="number" min="1" max="60" step="0.01" disabled={state.mode === 'control'} value={controlCycle} onChange={e => setControlCycle(Number(e.target.value))}/><button className="text-button" disabled={state.mode === 'control'} onClick={() => setControlCycle(Number(calculatedControlCycle.toFixed(2)))}>자동값 복원</button></div></Field>
        </section>
        <section className="control-section">
          <div className="control-section-head"><span>03</span><div><h3>움직임 범위</h3><p>현재 조립 방향에서 음수 각도가 팽창 방향입니다.</p></div></div>
          <div className="form-grid"><Field label="최대 팽창 각도" hint="권장 시작값 −10°" tooltip="한 cycle에서 가장 크게 팽창하는 위치입니다. -65°는 매우 큰 범위이므로 -10°부터 확인하세요."><input type="number" disabled={state.mode === 'control'} value={controlMinAngle} onChange={e => setControlMinAngle(Number(e.target.value))}/></Field><Field label="수축 / 초기 각도" hint="일반적으로 0°" tooltip="모터 연결 시 저장한 초기 위치를 기준으로 합니다. 보통 0°로 둡니다."><input type="number" disabled={state.mode === 'control'} value={controlMaxAngle} onChange={e => setControlMaxAngle(Number(e.target.value))}/></Field></div>
          <div className="angle-note"><Info size={14}/><span>기존 Fourier 모션 사용 · 들숨 : 날숨 = 1 : 1.2 (원본 TILO 코드 기준)</span></div>
        </section>
        <div className="control-actions">{state.mode === 'control' ? <button className="danger launch" onClick={() => send('tilo_control_stop')}><Square size={18}/>TILO 정지 · 초기 위치 복귀</button> : <button className="launch" disabled={!connected || !state.motor?.connected || state.mode !== 'idle'} onClick={startDirectControl}><Play size={18}/>설정대로 움직이기</button>}<small>센서 측정과 실험 로그 저장은 시작되지 않습니다.</small></div>
      </section>
      <aside className="control-monitor">
        <div className="monitor-head"><div><span>TILO PREVIEW</span><h2>{state.mode === 'control' ? phaseLabel : '준비'}</h2></div><span className={`live-pill ${state.mode === 'control' ? 'on' : ''}`}>{state.mode === 'control' ? 'RUNNING' : 'STANDBY'}</span></div>
        <div className="orb-stage control-orb"><div className={`orb ${state.mode === 'control' ? 'active' : ''}`} style={{ transform: `scale(${breathScale})` }}><span>TILO</span></div><small>Cycle {state.cycle || 0} · {fmt(state.angle_deg)}°</small><div className="progress"><i style={{ width: `${cycleProgress * 100}%` }}/></div></div>
        <div className="control-summary"><div><span>Baseline</span><b>{fmt(state.mode === 'control' ? state.control?.baseline_rr : controlBaseline)} 회/분</b></div><div><span>비율</span><b>{state.mode === 'control' ? state.control?.ratio_percent : controlRatio}%</b></div><div><span>목표</span><b>{fmt(state.mode === 'control' ? state.control?.target_rr : 60 / Number(controlCycle))} 회/분</b></div><div><span>주기</span><b>{fmt(state.mode === 'control' ? state.control?.cycle_duration : Number(controlCycle))}초</b></div><div><span>각도</span><b>{state.mode === 'control' ? `${state.control?.min_angle}° → ${state.control?.max_angle}°` : `${controlMinAngle}° → ${controlMaxAngle}°`}</b></div><div><span>경과</span><b>{clock(state.mode === 'control' ? state.elapsed_s : 0)}</b></div></div>
        <div className="control-no-sensor"><Waves size={18}/><div><b>센서 사용 안 함</b><span>호흡수·심박수·EDA를 읽거나 저장하지 않습니다.</span></div></div>
      </aside>
    </div>}
  </main>
}

export default App
