 /* REVIVA uses only the browser platform: serve these files from the FastAPI root or any static host. */
const API_BASE = window.REVIVA_API_BASE || '';
const $ = (selector) => document.querySelector(selector);
const state = { demo: false, run: null, incidents: [] };

const demoIncidents = [
  { id: 'INC-2841', title: 'Checkout timeout cascade', strategy: 'Retry + queue drain', outcome: 'Recovered', when: '18 min ago', lesson: 'Idempotency preserved' },
  { id: 'INC-2837', title: 'Payment webhook lag', strategy: 'Replay learned actions', outcome: 'Recovered', when: 'Yesterday', lesson: 'Backoff tuned to 2.4s' },
  { id: 'INC-2829', title: 'Inventory sync drift', strategy: 'Compensating transaction', outcome: 'Recovered', when: '2 days ago', lesson: 'Duplicate guard held' }
];

function escapeHtml(value) { const div = document.createElement('div'); div.textContent = value ?? ''; return div.innerHTML; }
function formatDuration(value) { if (!value && value !== 0) return '—'; if (typeof value === 'string') return value; return `${Number(value).toFixed(1)}s`; }
function showAlert(title, message) { $('#alert-title').textContent = title; $('#alert-message').textContent = message; $('#global-alert').classList.remove('hidden'); }
function hideAlert() { $('#global-alert').classList.add('hidden'); }

async function api(path, options = {}) {
  const response = await fetch(`${API_BASE}${path}`, { headers: { 'Content-Type': 'application/json', ...(options.headers || {}) }, ...options });
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
  return response.status === 204 ? null : response.json();
}

function setConnection(online) {
  $('#connection-dot').classList.toggle('online', online);
  $('#connection-label').textContent = online ? 'API connected' : 'Demo mode';
  $('#api-label').textContent = API_BASE ? `${API_BASE}/api` : '/api';
}

function normalizeIncidents(payload) {
  const rows = Array.isArray(payload) ? payload : (payload?.incidents || payload?.items || payload?.data || []);
  return rows.map((item, index) => ({
    id: item.id || item.incident_id || `INC-${String(index + 1).padStart(4, '0')}`,
    title: item.title || item.name || item.summary || 'Operational incident',
    strategy: item.strategy || item.recovery_strategy || 'Recovery workflow',
    outcome: item.outcome || item.status || 'Recovered',
    when: item.when || item.created_at || 'Recently',
    lesson: item.lesson || item.learning || 'Pattern retained in memory'
  }));
}

function renderIncidents(items) {
  state.incidents = items;
  const list = $('#incident-list');
  if (!items.length) { list.innerHTML = '<div class="run-empty" style="min-height:130px"><strong>No incident memory yet</strong><span>Recovered patterns will appear here.</span></div>'; }
  else list.innerHTML = items.slice(0, 3).map((item, i) => `<div class="incident"><span class="incident-dot ${i ? 'green' : ''}"></span><div><b>${escapeHtml(item.title)}</b><small>${escapeHtml(item.strategy)} · ${escapeHtml(item.lesson)}</small></div><time>${escapeHtml(item.when)}</time></div>`).join('');
  $('#history-body').innerHTML = items.length ? items.map(item => `<tr><td><b>${escapeHtml(item.id)}</b> · ${escapeHtml(item.title)}</td><td>${escapeHtml(item.strategy)}</td><td class="outcome ${/fail|error/i.test(item.outcome) ? 'failed' : ''}">${escapeHtml(item.outcome)}</td><td>${escapeHtml(item.when)}</td><td class="lesson">${escapeHtml(item.lesson)}</td></tr>`).join('') : '<tr><td colspan="5" class="table-loading">No incidents recorded yet.</td></tr>';
}

function renderTimeline(events = []) {
  const fallback = [
    { name: 'Detect signal', detail: 'Incident fingerprint matched', status: 'done', time: '09:41:02' },
    { name: 'Select recovery strategy', detail: 'Replay learned actions', status: 'done', time: '09:41:03' },
    { name: 'Execute guarded actions', detail: 'Waiting for run', status: 'current', time: '—' },
    { name: 'Verify & close', detail: 'Pending verification', status: '', time: '—' }
  ];
  const rows = events.length ? events : fallback;
  $('#timeline').innerHTML = rows.map(event => `<div class="timeline-item ${event.status || event.state || ''}"><span class="timeline-mark"></span><div><strong>${escapeHtml(event.name || event.step || event.event || event.event_type || 'Run event')}</strong><small>${escapeHtml(event.detail || event.message || '')}</small></div><span class="timeline-time">${escapeHtml(event.time || event.timestamp || event.created_at || '—')}</span></div>`).join('');
}

function renderOrders(orders = []) {
  const grid = $('#order-grid');
  if (!grid) return;
  if (!orders.length) {
    $('#orders-total').textContent = '0 / 20';
    grid.innerHTML = '<div class="orders-empty">Run the workflow to inspect all 20 orders.</div>';
    return;
  }
  const completed = orders.filter(order => Number(order.effects || 0) === 3 && Number(order.committed || 0) === 3).length;
  $('#orders-total').textContent = `${completed} / ${orders.length}`;
  grid.innerHTML = orders.map(order => {
    const effects = Number(order.effects || 0);
    const complete = effects === 3 && Number(order.committed || 0) === 3;
    return `<div class="order-cell ${complete ? 'complete' : 'partial'}"><span class="order-number">${String(order.order_no).padStart(2, '0')}</span><div><strong>Order ${escapeHtml(order.order_no)}</strong><small>${effects} / 3 effects committed</small></div><b>${complete ? 'PASS' : 'OPEN'}</b></div>`;
  }).join('');
}

function renderRun(run, events = []) {
  state.run = run;
  if (!run) { $('#run-empty').classList.remove('hidden'); $('#run-detail').classList.add('hidden'); return; }
  $('#run-empty').classList.add('hidden'); $('#run-detail').classList.remove('hidden');
  const status = String(run.status || run.state || 'running').toLowerCase();
  $('#run-status-badge').textContent = status.toUpperCase(); $('#run-status-badge').className = `status-badge ${status === 'completed' || status === 'success' || status === 'succeeded' ? 'success' : status === 'failed' || status === 'error' ? 'error' : 'running'}`;
  $('#run-subtitle').textContent = run.operation || run.workflow || 'Recovery workflow';
  $('#run-id').textContent = run.id || run.run_id || '—'; $('#run-duration').textContent = formatDuration(run.duration || run.duration_seconds); $('#run-strategy').textContent = run.strategy || run.recovery_strategy || (run.replay_of ? 'Verified lesson · reconcile then resume' : 'Reconcile then resume');
  $('#replay-button').classList.toggle('hidden', !(status === 'completed' || status === 'success' || status === 'succeeded'));
  renderTimeline(events);
  renderOrders(Array.isArray(run.orders) ? run.orders : []);
  const verification = run.verification || {};
  const passed = Array.isArray(verification.checks) ? verification.checks.filter(check => check.passed).length : ((status === 'completed' || status === 'success' || status === 'succeeded') ? 4 : 2);
  const total = Array.isArray(verification.checks) ? verification.checks.length : 4;
  $('#check-count').textContent = `${passed} / ${total}`;
  if (run.verification) {
    $('#metric-duplicates').textContent = String(run.verification.duplicate_effects ?? 0);
    $('#metric-recovered').textContent = String(run.verification.effect_count ?? 0);
    $('#metric-success').textContent = verification.passed ? '1' : '0';
    $('#metric-duration').textContent = 'Verified';
    const checks = run.verification.checks;
    if (Array.isArray(checks)) $('#checklist').innerHTML = checks.map(check => `<label><input type="checkbox" ${check.passed ? 'checked' : ''} disabled><span><b>${escapeHtml(check.label)}</b><small>${check.passed ? 'Actual state check passed' : 'Actual state check failed'}</small></span><i>${check.passed ? '✓' : '!'}</i></label>`).join('');
  }
}

function loadDemo() {
  state.demo = true; setConnection(false); hideAlert(); renderIncidents(demoIncidents); renderRun({ id: 'run_demo_7f21', operation: 'Checkout recovery', status: 'success', duration_seconds: 3.8, strategy: 'Replay learned actions' }, [
    { name: 'Detect signal', detail: 'Checkout timeout fingerprint matched', status: 'done', time: '09:41:02' }, { name: 'Select recovery strategy', detail: 'Replay learned actions', status: 'done', time: '09:41:03' }, { name: 'Execute guarded actions', detail: '3 actions completed · 0 duplicates', status: 'done', time: '09:41:05' }, { name: 'Verify & close', detail: 'All downstream checks passed', status: 'done', time: '09:41:06' }
  ]);
  $('#metric-success').textContent = '248'; $('#metric-recovered').textContent = '1,429'; $('#metric-duplicates').textContent = '3,812'; $('#metric-duration').textContent = '4.2s'; $('#last-sync').textContent = 'just now';
}

async function refresh() {
  if (state.demo) return loadDemo();
  try {
    await api('/health'); setConnection(true); hideAlert();
    const incidents = normalizeIncidents(await api('/api/incidents')); renderIncidents(incidents);
    $('#last-sync').textContent = 'just now';
  } catch (error) { setConnection(false); showAlert('API unavailable', 'Showing the demo flow. Start the FastAPI backend to load live run data.'); loadDemo(); }
}

async function startRun(event) {
  event.preventDefault();
  const payload = { operation: $('#operation').value, environment: $('#environment').value };
  if (state.demo) { renderRun({ id: `run_demo_${Date.now().toString(36)}`, operation: 'Checkout recovery', status: 'running', strategy: 'Guarded replay' }); setTimeout(() => renderRun({ id: state.run.id, operation: 'Checkout recovery', status: 'success', duration_seconds: 4.1, strategy: 'Guarded replay' }, []), 1200); return; }
  $('#run-status-badge').textContent = 'STARTING';
  try { const run = await api('/api/runs', { method: 'POST', body: JSON.stringify(payload) }); renderRun(run); await loadRunDetails(run); } catch (error) { showAlert('Could not start run', 'Check the API response and try again.'); }
}

async function loadRunDetails(run) {
  const id = run?.id || run?.run_id;
  if (!id || state.demo) return;
  try {
    const [latest, timeline] = await Promise.all([
      api(`/api/runs/${encodeURIComponent(id)}`),
      api(`/api/runs/${encodeURIComponent(id)}/timeline`)
    ]);
    const events = Array.isArray(timeline) ? timeline : (timeline?.events || timeline?.timeline || []);
    renderRun(latest || run, events);
  } catch (error) {
    // The create response remains useful when an older backend has no detail route yet.
    renderRun(run);
  }
}

async function replay() {
  if (!state.run) return;
  if (state.demo) { showAlert('Replay queued', 'REVIVA replayed the learned action sequence in demo mode.'); setTimeout(hideAlert, 2600); return; }
  try { const run = await api(`/api/runs/${encodeURIComponent(state.run.id || state.run.run_id)}/replay`, { method: 'POST', body: JSON.stringify({}) }); renderRun(run); } catch (error) { showAlert('Replay unavailable', 'This run cannot be replayed yet.'); }
}

$('#run-form').addEventListener('submit', startRun); $('#replay-button').addEventListener('click', replay); $('#refresh-button').addEventListener('click', refresh); $('#incident-refresh').addEventListener('click', refresh); $('#alert-close').addEventListener('click', hideAlert); $('#demo-button').addEventListener('click', loadDemo);
refresh();
