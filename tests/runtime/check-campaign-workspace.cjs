// Exercise the conversation workspace and its collapsible supporting panels.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const ts = require('/workspace/ui/node_modules/typescript')
const source = fs.readFileSync('/workspace/ui/src/pages/CampaignsPage.tsx', 'utf8')
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 } }).outputText

async function view(scenario) {
  const state = [], effects = [], refs = []; if (scenario.campaign) state[1] = scenario.campaign
  let index = 0, pending = [], dirty = false, tree; const posts = [], deletes = [], timers = [], reads = []
  const react = {
    useState(value) { const i = index++; if (!(i in state)) state[i] = value; return [state[i], value => { state[i] = typeof value === 'function' ? value(state[i]) : value; dirty = true }] },
    useCallback(fn) { index++; return fn },
    useRef(value) { return refs[index++] ||= { current: value } },
    useEffect(fn, deps) { const i = index++; if (!effects[i] || deps.some((v, n) => effects[i][n] !== v)) pending.push(() => { effects[i] = deps; fn() }) },
  }
  const exports = {}
  vm.runInNewContext(code, { exports, console, TextEncoder, window: { setInterval(fn) { timers.push(fn); return timers.length }, clearInterval() {}, setTimeout() {}, clearTimeout() {} }, require(name) {
    if (name === 'react') return react
    if (name === 'react/jsx-runtime') return { jsx: (type, props) => ({ type, props }), jsxs: (type, props) => ({ type, props }) }
    if (name === '../hooks/useAuthProfile') return { useAuthProfile: () => ({ data: null }) }
    if (name === '../components/campaign/CampaignResult') return { CampaignResult: 'CampaignResult' }
    if (name === '../components/campaign/CompoundLibraries') return { CompoundLibraries: 'CompoundLibraries' }
    if (name === '../components/StructureViewer') return { StructureViewer: 'StructureViewer' }
    if (name === '../components/campaign/presentation') return { readable: value => value.replace(/_/g, ' '), present: value => ({ title: 'Molecular properties' }) }
    if (name === '../api') return { API_BASE: '', getAccessToken: () => 'test-token' }
    throw Error(name)
  }, fetch: async (url, options) => {
    if (!options.method || options.method === 'GET') reads.push(url)
    if (url.endsWith('/status')) return { ok: true, json: async () => ({ revision: scenario.revision ?? 1 }) }
    if (options.method === 'DELETE') { deletes.push(url); return { ok: !scenario.deleteError, status: scenario.deleteError ? 409 : 200, json: async () => scenario.deleteError ? { detail: scenario.deleteError } : { deleted: true } } }
    if (options.method === 'POST') { posts.push({ url, body: JSON.parse(options.body) }); return { ok: true, json: async () => scenario.nextCampaign || scenario.campaign } }
    if (url.endsWith('/capabilities')) {
      if (scenario.loading) return new Promise(() => {})
      return { ok: !scenario.status, status: scenario.status || 200, json: async () => scenario.status ? { detail: scenario.detail || 'Not Found' } : scenario.catalog }
    }
    if (url.includes('/events')) return { ok: true, json: async () => scenario.events || [] }
    if (url.startsWith('/v2/campaigns?')) return { ok: true, json: async () => url.includes('before=') ? { items: scenario.olderCampaigns || [], next_cursor: null } : { items: scenario.campaigns || [], next_cursor: scenario.nextCursor || null } }
    return { ok: true, json: async () => scenario.nextCampaign || scenario.campaign }
  } })
  function render() { index = 0; dirty = false; tree = exports.CampaignsPage(); const tasks = pending; pending = []; tasks.forEach(fn => fn()) }
  async function settle() { for (let n = 0; n < 20; n++) { await Promise.resolve(); if (dirty) render() } }
  function nodes(node) { if (arguments.length === 0) node = tree; if (!node || typeof node !== 'object') return []; if (Array.isArray(node)) return node.flatMap(n => nodes(n)); return [node, ...nodes(node.props?.children || [])] }
  function text(node) { if (arguments.length === 0) node = tree; if (node == null || typeof node === 'boolean') return ''; if (typeof node !== 'object') return String(node); if (Array.isArray(node)) return node.map(n => text(n)).join(' '); return text(node.props?.children || '') }
  render(); await settle()
  return { nodes, text, posts, deletes, reads, async remove() { nodes().find(node => node.props?.title === 'Delete campaign').props.onClick(); await settle() }, async tick() { for (const fn of timers) await fn(); await settle() }, async click(label) { const button = nodes().find(node => node.type === 'button' && text(node).replace(/\s+/g, ' ').trim() === label.replace(/\s+/g, ' ').trim()); assert.ok(button, label); button.props.onClick(); await settle() } }

}


;(async () => {
  const catalog = [{ id: 'descriptors', version: '1.0.0', available: true, operations: [] }]
  const fresh = await view({ catalog })
  assert.equal(fresh.nodes().filter(node => node.type === 'textarea').length, 1)
  assert.equal(fresh.nodes().find(node => node.props?.id === 'campaign-details').props.hidden, true)
  await fresh.click('Campaign details')
  assert.equal(fresh.nodes().find(node => node.props?.id === 'campaign-details').props.hidden, false)
  await fresh.click('Hide details')
  assert.equal(fresh.nodes().find(node => node.props?.id === 'campaign-details').props.hidden, true)
  await fresh.click('Compare the properties of these molecules  ↗')
  assert.equal(fresh.nodes().find(node => node.props?.id === 'agent-prompt').props.value, 'Compare the properties of these molecules')
  const campaign = { id: 'test-campaign', status: 'awaiting_user', question: 'Which property matters most?', busy: false, turns: 1, max_turns: 24, results: {}, history: [{ role: 'user', content: 'Compare my molecules' }, { role: 'assistant', decision: { name: 'ask_user', arguments: { question: 'Which property matters most?' } } }] }
  const submissionRejected = await view({ catalog, campaign: { ...campaign, status: 'waiting_jobs', jobs: [{ id: 'rejected-job', skill_id: 'healer-api', status: 'failed', error: 'submission_rejected', diagnostics: { phase: 'submit', http_status: 400, provider_error: { detail: 'Unknown building block library: US_stock' } } }] } })
  assert.match(submissionRejected.text(), /provider rejected this submission before accepting a job/)
  assert.match(submissionRejected.text(), /Unknown building block library: US_stock/)
  assert.doesNotMatch(submissionRejected.text(), /submission outcome is unknown/)
  const modelErrored = await view({ catalog, campaign: { ...campaign, status: 'failed', error: 'agent_step_failed', diagnostics: { phase: 'agent_step', http_status: 401, message: 'Model authentication failed' } } })
  assert.match(modelErrored.text(), /Error details/)
  assert.match(modelErrored.text(), /Model authentication failed/)
  const active = await view({ catalog, campaign })
  assert.equal(active.nodes().filter(node => node.type === 'textarea').length, 1)
  assert.ok(active.nodes().find(node => node.props?.id === 'agent-reply'))
  assert.equal(active.nodes().filter(node => node.type === 'p' && active.text(node) === campaign.question).length, 1)
  assert.match(active.text(), /Compare my molecules/)
  assert.equal(active.nodes().find(node => node.type === 'details' && active.text(node.props.children[0]).startsWith('Activity')).props.open, undefined)
  const complete = await view({ catalog, campaign: { ...campaign, question: null, status: 'completed', report: { summary: 'The comparison is complete.', evidence: [] } } })
  assert.match(complete.text(), /The comparison is complete/)
  assert.equal(complete.nodes().filter(node => node.type === 'textarea').length, 0)
  assert.ok(complete.nodes().find(node => node.props?.['aria-label'] === 'Report evidence'))
  const running = await view({ catalog, campaign: { ...campaign, question: null, status: 'ready', execution_mode: 'running' } })
  assert.match(running.text(), /Pause campaign/); assert.doesNotMatch(running.text(), /Continue campaign/)
  const paused = await view({ catalog, campaign: { ...campaign, question: null, status: 'ready', execution_mode: 'paused' } })
  assert.match(paused.text(), /Resume campaign/)
  const exhausted = await view({ catalog, campaign: { ...campaign, question: null, status: 'budget_exhausted' } })
  await exhausted.click('Review budget increase')
  assert.match(exhausted.text(), /Approve limits and resume/)
  const drafted = { ...campaign, question: null, status: 'ready', execution_mode: 'draft' }
  const reportReview = await view({ catalog, campaign: { ...drafted, execution_mode: 'paused', execution_error: 'Report validation failed repeatedly. Review the latest report feedback before resuming.' }, events: [
    { event_id: 'report-attempt', sequence: 1, timestamp: '2026-12-07T23:00:00Z', action: 'turn-20', kind: 'model_decision', payload: { name: 'finish', arguments: { summary: 'Draft report', evidence: ['ranking'] } } },
    { event_id: 'report-feedback', sequence: 2, timestamp: '2026-12-07T23:00:01Z', action: 'turn-20', kind: 'report_rejected', payload: { error: 'ranking_required' } },
  ] })
  assert.match(reportReview.text(), /Checking the report/)
  assert.match(reportReview.text(), /Report needs a ranking with the latest measurements/)
  assert.match(reportReview.text(), /Report validation failed repeatedly/)
  assert.match(reportReview.text(), /Resume campaign/)
  assert.doesNotMatch(reportReview.text(), /Prepared the report/)
  const started = await view({ catalog, campaign: drafted, nextCampaign: { ...drafted, execution_mode: 'running' } })
  await started.click('Start campaign')
  assert.equal(started.posts.length, 1); assert.match(started.posts[0].url, /\/start$/)
  await started.tick(); assert.equal(started.posts.length, 1)
  assert.doesNotMatch(started.text(), /Continue campaign/)
  const snapshots = started.reads.filter(url => url === '/v2/campaigns/test-campaign').length
  await started.tick()
  assert.equal(started.reads.filter(url => url === '/v2/campaigns/test-campaign').length, snapshots, 'Unchanged status must not download the full campaign again')
  const pausing = await view({ catalog, campaign: { ...drafted, execution_mode: 'running' }, nextCampaign: { ...drafted, execution_mode: 'paused' } })
  await pausing.click('Pause campaign')
  assert.match(pausing.posts[0].url, /\/pause$/); assert.match(pausing.text(), /Resume campaign/)
  const deleting = await view({ catalog, campaign: drafted, campaigns: [drafted] })
  await deleting.remove()
  assert.equal(deleting.deletes.length, 0)
  assert.match(deleting.text(), /This cannot be undone/)
  await deleting.click('Delete campaign')
  assert.deepEqual(deleting.deletes, ['/v2/campaigns/test-campaign'])
  assert.match(deleting.text(), /What would you like to investigate/)
  assert.equal(deleting.nodes().filter(node => node.props?.title === 'Delete campaign').length, 0)
  const paged = await view({ catalog, campaigns: [{ id: 'new', title: 'Newest campaign', status: 'completed' }], nextCursor: '42', olderCampaigns: [{ id: 'old', title: 'Older campaign', status: 'completed' }] })
  assert.match(paged.text(), /Newest campaign/)
  await paged.click('Load older campaigns')
  assert.match(paged.text(), /Older campaign/)
  assert.match(paged.text(), /Newest campaign/)
  assert.doesNotMatch(paged.text(), /Load older campaigns/)
  assert.ok(paged.reads.some(url => url.endsWith('before=42')))
  const cancelled = await view({ catalog, campaign: drafted, campaigns: [drafted] })
  await cancelled.remove(); await cancelled.click('Cancel'); assert.equal(cancelled.deletes.length, 0)
  assert.doesNotMatch(cancelled.text(), /This cannot be undone/)
  for (const jobStatus of ['queued', 'running', 'unknown', 'timed_out']) {
    const unfinished = { ...drafted, status: 'waiting_jobs', busy: true, execution_mode: 'running', jobs: [{ id: 'job', skill_id: 'openfe', status: jobStatus }] }
    const removing = await view({ catalog, campaign: unfinished, campaigns: [unfinished] })
    assert.equal(removing.nodes().find(node => node.props?.title === 'Delete campaign').props.disabled, false)
    await removing.remove()
    assert.equal(removing.deletes.length, 0)
    assert.match(removing.text(), /Calculations already sent to external services may keep running after deletion/)
    assert.match(removing.text(), /SABLE will stop tracking their results/)
    await removing.click('Cancel')
    assert.equal(removing.deletes.length, 0)
    await removing.remove(); await removing.click('Delete campaign')
    assert.deepEqual(removing.deletes, ['/v2/campaigns/test-campaign'])
    await removing.tick()
    assert.equal(removing.nodes().filter(node => node.props?.title === 'Delete campaign').length, 0)
    assert.match(removing.text(), /What would you like to investigate/)
    assert.equal(removing.posts.length, 0)
  }
  const rejected = await view({ catalog, campaign: drafted, campaigns: [drafted], deleteError: 'Deletion temporarily unavailable' })
  await rejected.remove(); await rejected.click('Delete campaign')
  assert.match(rejected.text(), /Deletion temporarily unavailable/)
  assert.match(rejected.text(), /This cannot be undone/)
  assert.equal(rejected.nodes().filter(node => node.props?.title === 'Delete campaign').length, 1)
  console.log('PASS: collapsed details, example prompts, single conversation composer, durable question history, and report access.')
})().catch(error => { console.error(error); process.exitCode = 1 })

// Exercise route compatibility, including bookmarks to an existing campaign.
{
  const appExports = {}
  const appCode = ts.transpileModule(fs.readFileSync('/workspace/ui/src/App.tsx', 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 } }).outputText
  vm.runInNewContext(appCode, { exports: appExports, require(name) {
    if (name === 'react') return { useMemo: fn => fn() }
    if (name === 'react/jsx-runtime') return { jsx: (type, props) => ({ type, props }), jsxs: (type, props) => ({ type, props }) }
    if (name === 'react-router-dom') return { useLocation: () => ({ pathname: '/runs/new', search: '?campaign=campaign-abc', hash: '#results' }), Routes: 'Routes', Route: 'Route', Navigate: 'Navigate' }
    return new Proxy({}, { get: (_, key) => String(key) })
  } })
  function collect(node) {
    if (!node || typeof node !== 'object') return []
    if (Array.isArray(node)) return node.flatMap(collect)
    return [node, ...collect(node.props?.children), ...collect(node.props?.element)]
  }
  const routes = collect(appExports.App()).filter(node => node.type === 'Route')
  assert.equal(routes.find(node => node.props.path === '/campaigns').props.element.type, 'CampaignsPage')
  for (const path of ['/dashboard', '/runs/new', '/agent']) {
    const redirect = routes.find(node => node.props.path === path).props.element
    assert.equal(redirect.props.to, '/campaigns?campaign=campaign-abc#results')
    assert.equal(redirect.props.replace, true)
  }
  assert.ok(routes.some(node => node.props.path === '*' && node.props.element.props.to === '/campaigns'))
  console.log('PASS: Campaigns route and preserved bookmarks from retired workspace URLs.')
}
