// Archived runs keep authenticated downloads and stored logs without execution controls.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const ts = require('/workspace/ui/node_modules/typescript')
const code = ts.transpileModule(fs.readFileSync('/workspace/ui/src/pages/RunDetailPage.tsx', 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 },
}).outputText

function view(status, available = true) {
  const exports = {}, queries = [], downloads = []
  const run = { id: 'archived', status, created_at: '2026-01-01', updated_at: '2026-01-02',
    results_available: available, summary_available: available, starting_molecules: [] }
  const logs = [{ ts: '2026-01-01', event: 'stored event' }]
  const data = { checkpoints: ['saved.json'], summary: 'Saved summary', results: {}, logs,
    'provider-jobs': [], plots: [] }
  const jsx = (type, props) => typeof type === 'function' ? type(props) : { type, props }
  vm.runInNewContext(code, { exports, console,
    window: { URL: { createObjectURL: () => 'blob:saved', revokeObjectURL() {} } },
    document: { createElement: () => ({ click() {} }), body: { appendChild() {}, removeChild() {} } },
    fetch: async (url, options) => { downloads.push({ url, options }); return { ok: true, blob: async () => ({}) } },
    require(name) {
      if (name === 'react') return { useState: value => [value, () => {}], useMemo: fn => fn(), useEffect() {} }
      if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx }
      if (name === 'react-router-dom') return { useParams: () => ({ id: run.id }), useNavigate: () => () => {}, Link: 'Link' }
      if (name === '@tanstack/react-query') return {
        useQuery(options) { queries.push(options); return { data: options.queryKey[2] ? data[options.queryKey[2]] : run } },
        useQueryClient: () => ({ invalidateQueries() {} }),
      }
      if (name === '../api') return { API_BASE: '/api', getAccessToken: () => 'test-token' }
      if (name === '../utils/results') return { extractMoleculeRecords: () => [], extractNumericSeries: () => ({}) }
      if (name.startsWith('../components/')) return new Proxy({}, { get: (_, key) => String(key) })
      throw Error('Unexpected dependency: ' + name)
    },
  })
  const tree = exports.RunDetailPage()
  function nodes(node) {
    if (arguments.length === 0) node = tree
    if (!node || typeof node !== 'object') return []
    if (Array.isArray(node)) return node.flatMap(item => nodes(item))
    return [node, ...nodes(node.props?.children || [])]
  }
  function text(node) {
    if (arguments.length === 0) node = tree
    if (node == null || typeof node === 'boolean') return ''
    if (typeof node !== 'object') return String(node)
    if (Array.isArray(node)) return node.map(item => text(item)).join(' ')
    return text(node.props?.children || '')
  }
  return { nodes, text, queries, downloads, logs }
}

;(async () => {
  for (const status of ['queued', 'running', 'completed']) {
    const page = view(status)
    assert.match(page.text(), /Historical run \(read-only\)/)
    assert.match(page.text(), /last recorded state/)
    assert.match(page.text(), /Saved event log/)
    assert.doesNotMatch(page.text(), /Delete run|Generate plots|Live event stream|Not yet/)
    assert.ok(page.nodes().some(node => node.type === 'Link' && node.props.to === '/campaigns'))
    assert.equal(JSON.stringify(page.nodes().find(node => node.type === 'EventLog').props.events), JSON.stringify(page.logs))
    assert.ok(page.queries.every(query => !query.refetchInterval), 'Historical records must not poll for execution')
    for (const label of ['Download results', 'Download summary']) {
      const button = page.nodes().find(node => node.type === 'button' && page.text(node).trim() === label)
      assert.equal(button.props.disabled, false)
      button.props.onClick()
    }
    assert.equal(page.downloads.length, 2)
    assert.ok(page.downloads.every(download => download.options.headers.Authorization === 'Bearer test-token'))
    assert.ok(page.downloads[0].url.endsWith('/runs/archived/artifacts/results.json'))
    assert.ok(page.downloads[1].url.endsWith('/runs/archived/artifacts/summary.txt'))
  }
  const missing = view('queued', false)
  assert.match(missing.text(), /Not saved/)
  assert.ok(missing.nodes().filter(node => node.type === 'button' && /^Download (results|summary)$/.test(missing.text(node).trim()))
    .every(button => button.props.disabled))
  console.log('PASS: historical runs retain saved logs and authenticated downloads, with no execution controls or polling.')
})().catch(error => { console.error(error); process.exitCode = 1 })
