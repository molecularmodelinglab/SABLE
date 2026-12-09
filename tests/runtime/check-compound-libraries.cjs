// Exercise library selection, chunked uploads, and resumption without live services.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const ts = require('/workspace/ui/node_modules/typescript')
const source = fs.readFileSync('/workspace/ui/src/components/campaign/CompoundLibraries.tsx', 'utf8')
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 } }).outputText

async function harness() {
  const state = [], effects = [], refs = [], timers = [], selections = [], chunks = [], creations = []
  let index = 0, pending = [], dirty = false, tree, fail = true
  const large = { id: 'library-large', name: 'Large catalog', status: 'ready', candidate_count: 5, processed: 5, invalid_count: 0, duplicate_count: 0 }
  let uploaded = null
  const exports = {}
  const react = {
    useState(value) { const i = index++; if (!(i in state)) state[i] = value; return [state[i], value => { state[i] = typeof value === 'function' ? value(state[i]) : value; dirty = true }] },
    useRef(value) { return refs[index++] ||= { current: value } },
    useEffect(fn, deps) { const i = index++; if (!effects[i] || deps.some((v, n) => effects[i][n] !== v)) pending.push(() => { effects[i] = deps; fn() }) },
  }
  vm.runInNewContext(code, { exports, console, Error, AbortController, File, window: { setInterval(fn) { timers.push(fn); return timers.length }, clearInterval() {} }, require(name) {
    if (name === 'react') return react
    if (name === 'react/jsx-runtime') return { jsx: (type, props) => ({ type, props }), jsxs: (type, props) => ({ type, props }) }
    if (name === '../../api') return { API_BASE: '', getAccessToken: () => 'owned-token' }
    throw Error(name)
  }, fetch: async (url, options = {}) => {
    assert.equal(options.headers.Authorization, 'Bearer owned-token')
    const response = data => ({ ok: true, json: async () => JSON.parse(JSON.stringify(data)) })
    if (url.endsWith('/settings')) return response({ max_pool_size: 3, max_upload_bytes: 1000, max_excel_bytes: 1000, chunk_bytes: 7 })
    if (url === '/v2/libraries' && options.method === 'POST') {
      const data = JSON.parse(options.body)
      creations.push(data)
      uploaded = { ...data, id: 'library-upload', uploaded_bytes: 0, status: 'uploading', processed: 0, candidate_count: 0, invalid_count: 0, duplicate_count: 0 }
      return response(uploaded)
    }
    if (options.method === 'PUT') {
      assert.ok(options.body instanceof Blob)
      assert.ok(options.body.size <= 7)
      const offset = Number(new URL(url, 'http://test').searchParams.get('offset'))
      chunks.push(offset)
      if (offset === 7 && fail) { fail = false; throw Error('connection interrupted') }
      uploaded.uploaded_bytes = Math.max(uploaded.uploaded_bytes, offset + options.body.size)
      return response({ ...uploaded })
    }
    if (url.endsWith('/complete')) { uploaded = { ...uploaded, status: 'queued' }; return response(uploaded) }
    if (url.endsWith('/library-upload')) { uploaded = { ...uploaded, status: 'ready', candidate_count: 2, processed: 2 }; return response(uploaded) }
    return response({ items: [large], next_cursor: null })
  } })
  const onChange = (selection, valid) => selections.push({ ...selection, valid })
  function render() { index = 0; dirty = false; tree = exports.CompoundLibraries({ disabled: false, onChange }); const tasks = pending; pending = []; tasks.forEach(fn => fn()) }
  async function settle() { for (let n = 0; n < 30; n++) { await new Promise(resolve => setImmediate(resolve)); if (dirty) render() } }
  function nodes(node) { if (arguments.length === 0) node = tree; if (!node || typeof node !== 'object') return []; if (Array.isArray(node)) return node.flatMap(n => nodes(n)); return [node, ...nodes(node.props?.children || [])] }
  function text(node) { if (arguments.length === 0) node = tree; if (node == null || typeof node === 'boolean') return ''; if (typeof node !== 'object') return String(node); if (Array.isArray(node)) return node.map(n => text(n)).join(' '); return text(node.props?.children || '') }
  render(); await settle()
  return { nodes, text, selections, chunks, creations, settle, async poll() { for (const fn of timers) await fn(); await settle() } }
}

;(async () => {
  const app = await harness()
  app.nodes().find(n => n.type === 'select').props.onChange({ target: { value: 'library-large' } })
  await app.settle()
  assert.equal(app.selections.at(-1).valid, false)
  assert.match(app.text(), /Choose a sample/)
  app.nodes().find(n => n.props?.type === 'checkbox').props.onChange({ target: { checked: true } })
  await app.settle()
  assert.deepEqual(app.selections.at(-1), { library_id: 'library-large', sample_size: 3, sample_seed: 42, valid: true })
  assert.match(app.text(), /optimize only the selected sample/)
  const file = new File(['CCO ethanol\nCCN amine\n'], 'compounds.smi')
  app.nodes().find(n => n.props?.type === 'file').props.onChange({ target: { files: [file], value: 'file' } })
  await app.settle()
  assert.match(app.text(), /connection interrupted/)
  const resume = app.nodes().find(n => n.type === 'label' && app.text(n).includes('Resume with original file'))
  assert.ok(resume)
  resume.props.children.find(n => n?.type === 'input').props.onChange({ target: { files: [file], value: 'file' } })
  await app.settle()
  assert.deepEqual(app.chunks, [0, 7, 0, 7, 14, 21])
  assert.equal(app.selections.at(-1).valid, false)
  await app.poll()
  assert.equal(app.selections.at(-1).library_id, 'library-upload')
  assert.equal(app.selections.at(-1).valid, true)
  for (const [label, value] of [['Excel worksheet name', 'Enamine compounds'], ['SMILES column', 'Structure'], ['Compound ID column', 'Catalog']]) {
    const field = app.nodes().find(n => n.type === 'label' && app.text(n).startsWith(label))
    field.props.children.find(n => n?.type === 'input').props.onChange({ target: { value } })
    await app.settle()
  }
  const picker = app.nodes().find(n => n.props?.type === 'file')
  assert.match(picker.props.accept, /\.xlsx,\.xls/)
  picker.props.onChange({ target: { files: [new File(['workbook'], 'catalog.xlsx')], value: 'file' } })
  await app.settle()
  const uploaded = app.creations.at(-1)
  assert.equal(uploaded.filename, 'catalog.xlsx')
  assert.equal(uploaded.worksheet, 'Enamine compounds')
  assert.equal(uploaded.smiles_column, 'Structure')
  assert.equal(uploaded.id_column, 'Catalog')
  console.log('PASS: bounded search space, upload recovery, background imports, and Excel worksheet/column selection.')
})().catch(error => { console.error(error); process.exitCode = 1 })
