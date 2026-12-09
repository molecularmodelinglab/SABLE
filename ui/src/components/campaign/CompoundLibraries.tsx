import { useEffect, useRef, useState } from 'react'
import { API_BASE, getAccessToken } from '../../api'

type Library = { id: string; name: string; filename: string; size_bytes: number; uploaded_bytes: number; status: string; processed: number; candidate_count: number; invalid_count: number; duplicate_count: number; error: string | null }
type LibraryPage = { items: Library[]; next_cursor: string | null }
type Limits = { max_upload_bytes: number; max_excel_bytes: number; max_pool_size: number; chunk_bytes: number }
export type LibrarySelection = { library_id?: string; sample_size?: number; sample_seed?: number }

async function api<T>(path = '', options?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}/v2/libraries${path}`, { ...options, headers: { Authorization: `Bearer ${getAccessToken() || ''}`, ...options?.headers } })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `Library request failed (${response.status})`)
  return data
}
const post = (body: unknown = {}) => ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })

export function LibraryBrowser({ libraryId }: { libraryId: string }) {
  const [records, setRecords] = useState(false)
  const [page, setPage] = useState<{ items: Record<string, unknown>[]; next_cursor: number | null; total_count: number } | null>(null)
  const [after, setAfter] = useState(0)
  const [error, setError] = useState('')
  useEffect(() => { setAfter(0); setPage(null) }, [libraryId, records])
  useEffect(() => {
    let active = true
    setError(''); setPage(null)
    api<{ items: Record<string, unknown>[]; next_cursor: number | null; total_count: number }>(`/${libraryId}/${records ? 'records' : 'compounds'}?after=${after}&limit=25`)
      .then(value => { if (active) setPage(value) }).catch(e => { if (active) setError(e.message) })
    return () => { active = false }
  }, [libraryId, records, after])
  return <section className="library-browser" aria-label="Source library records">
    <p>Browse the source library, including compounds outside a campaign's selected search space.</p>
    <label><input type="checkbox" checked={records} onChange={e => setRecords(e.target.checked)} /> Show original records and import issues</label>
    {error && <p role="alert">{error}</p>}
    {!page && !error && <p role="status">Loading records…</p>}
    {page && <>
      <p>{page.total_count.toLocaleString()} {records ? 'source records' : 'unique compounds'}</p>
      <div className="library-table-scroll"><table><thead><tr><th>Record</th><th>{records ? 'Source ID' : 'Compound ID'}</th><th>SMILES</th>{records && <th>Import result</th>}</tr></thead><tbody>{page.items.map(row => <tr key={String(row.record_number ?? row.ordinal)}>
        <td>{String(row.record_number ?? row.ordinal)}</td><td>{String(row.source_id ?? row.id ?? '')}</td><td><code>{String(row.input_smiles ?? row.smiles ?? '')}</code></td>
        {records && <td>{String(row.error ?? 'Accepted')}{row.candidate_id != null && <small> · {String(row.candidate_id)}</small>}{row.properties != null && <details><summary>Source properties</summary><pre>{JSON.stringify(row.properties, null, 2)}</pre></details>}</td>}
      </tr>)}</tbody></table></div>
      <button type="button" disabled={after === 0} onClick={() => setAfter(0)}>First page</button>{' '}
      <button type="button" disabled={page.next_cursor === null} onClick={() => setAfter(page.next_cursor || 0)}>Next page</button>
    </>}
  </section>
}

export function CompoundLibraries({ disabled, onChange }: { disabled: boolean; onChange: (selection: LibrarySelection, valid: boolean) => void }) {
  const [libraries, setLibraries] = useState<Library[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [limits, setLimits] = useState<Limits | null>(null)
  const [selected, setSelected] = useState('')
  const [sample, setSample] = useState(false)
  const [size, setSize] = useState(1000)
  const [seed, setSeed] = useState(42)
  const [name, setName] = useState('')
  const [smilesColumn, setSmilesColumn] = useState('')
  const [idColumn, setIdColumn] = useState('')
  const [worksheet, setWorksheet] = useState('')
  const [pasted, setPasted] = useState('')
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState('')
  const [error, setError] = useState('')
  const [browse, setBrowse] = useState('')
  const mounted = useRef(true)
  const controller = useRef<AbortController | null>(null)
  const library = libraries.find(item => item.id === selected)
  const max = Math.min(limits?.max_pool_size || 0, library?.candidate_count || 0)
  const needsSample = !!library && !!limits && library.candidate_count > limits.max_pool_size
  const valid = !busy && (!selected || (!!library && library.status === 'ready' && !!limits &&
    (!needsSample || sample) && (!sample || (Number.isInteger(size) && size >= 1 && size <= max && Number.isInteger(seed) && seed >= 0 && seed <= 2147483647))))
  useEffect(() => {
    onChange(selected ? { library_id: selected, ...(sample ? { sample_size: size, sample_seed: seed } : {}) } : {}, valid)
  }, [selected, sample, size, seed, valid, onChange])
  async function refresh(before?: string) {
    const page = await api<LibraryPage>(before ? `?before=${encodeURIComponent(before)}` : '')
    if (!mounted.current) return
    setLibraries(old => {
      const merged = new Map(old.map(item => [item.id, item]))
      for (const item of page.items) merged.set(item.id, item)
      return [...merged.values()]
    })
    if (before || libraries.length <= 25) setCursor(page.next_cursor)
  }
  useEffect(() => {
    mounted.current = true
    void Promise.all([refresh(), api<Limits>('/settings').then(value => { if (mounted.current) setLimits(value) })]).catch(e => { if (mounted.current) setError(e.message) })
    return () => { mounted.current = false; controller.current?.abort() }
  }, [])
  const pending = libraries.filter(item => ['queued', 'importing'].includes(item.status)).map(item => item.id).join(',')
  useEffect(() => {
    if (!pending) return
    let polling = false
    const timer = window.setInterval(async () => {
      if (polling) return
      polling = true
      try {
        const changed = await Promise.all(pending.split(',').map(id => api<Library>(`/${id}`)))
        if (mounted.current) setLibraries(old => old.map(item => changed.find(row => row.id === item.id) || item))
      } catch (e) { if (mounted.current) setError(e instanceof Error ? e.message : 'Import refresh failed') }
      finally { polling = false }
    }, 2500)
    return () => window.clearInterval(timer)
  }, [pending])
  async function upload(file: File, resume?: Library) {
    if (!limits || busy) return
    setBusy(true); setError('')
    const abort = new AbortController(); controller.current = abort
    try {
      if (file.size > limits.max_upload_bytes) throw new Error('File exceeds the configured library upload allowance.')
      const isExcel = /\.(xlsx|xls)$/i.test(file.name)
      if (isExcel && file.size > limits.max_excel_bytes) throw new Error(`Excel workbooks can be at most ${Math.floor(limits.max_excel_bytes / 1024 / 1024)} MiB. Export a larger worksheet as CSV.`)
      if (resume && (file.name !== resume.filename || file.size !== resume.size_bytes)) throw new Error('Select the original file with the same name and size to resume.')
      const row = resume || await api<Library>('', { ...post({ name: name.trim() || file.name, filename: file.name, size_bytes: file.size, smiles_column: smilesColumn, id_column: idColumn, ...(isExcel && worksheet ? { worksheet } : {}) }), signal: abort.signal })
      if (mounted.current) setLibraries(old => [row, ...old.filter(item => item.id !== row.id)])
      // Recheck existing chunks against the original file, including after a browser restart.
      for (let offset = 0; offset < file.size; offset += limits.chunk_bytes) {
        if (abort.signal.aborted) throw new Error('Upload stopped; select the original file to resume.')
        await api<Library>(`/${row.id}/content?offset=${offset}`, { method: 'PUT', body: file.slice(offset, offset + limits.chunk_bytes), signal: abort.signal, headers: { 'Content-Type': 'application/octet-stream' } })
        if (mounted.current) setProgress(`${offset < row.uploaded_bytes ? 'Verifying uploaded data' : 'Uploading'}: ${Math.min(100, Math.round((offset + limits.chunk_bytes) / file.size * 100))}%`)
      }
      const queued = await api<Library>(`/${row.id}/complete`, post())
      if (mounted.current) { setLibraries(old => old.map(item => item.id === row.id ? queued : item)); setSelected(row.id); setSample(false); setProgress('Upload complete. Import continues in the background.'); setPasted('') }
    } catch (e) { if (mounted.current) setError(e instanceof Error ? e.message : 'Upload failed') }
    finally { if (mounted.current) setBusy(false); controller.current = null }
  }
  async function control(row: Library, operation: 'cancel' | 'retry') {
    setError('')
    try {
      const next = await api<Library>(`/${row.id}/${operation}`, post())
      if (mounted.current) setLibraries(old => old.map(item => item.id === row.id ? next : item))
    } catch (e) { if (mounted.current) setError(e instanceof Error ? e.message : 'Import operation failed') }
  }
  return <details className="compound-libraries">
    <summary>Use an existing compound library</summary>
    <p>Import compounds once and reuse them in campaigns with your chosen objectives and scoring tools.</p>
    <label>Campaign library <select disabled={disabled || busy} value={selected} onChange={e => { setSelected(e.target.value); setSample(false) }}><option value="">No imported library</option>{libraries.map(item => <option key={item.id} value={item.id} disabled={item.status !== 'ready'}>{item.name} · {item.status}{item.status === 'ready' ? ` · ${item.candidate_count.toLocaleString()} compounds` : ''}</option>)}</select></label>
    {library && <div>
      <p>{library.candidate_count.toLocaleString()} unique compounds. {library.invalid_count.toLocaleString()} invalid records; {library.duplicate_count.toLocaleString()} duplicate structures retained in the source records.</p>
      {library.status !== 'ready' && <p role="status">Wait for import completion before creating this campaign.</p>}
      {needsSample && <p>The optimizer is configured for at most {limits?.max_pool_size.toLocaleString()} compounds. Choose a sample to define this campaign's search space.</p>}
      <label><input type="checkbox" disabled={disabled} checked={sample} onChange={e => { setSample(e.target.checked); setSize(Math.min(1000, max)) }} /> Use a reproducible random sample</label>
      {sample && <div><label>Search space size <input type="number" min={1} max={max} disabled={disabled} value={size} onChange={e => setSize(Number(e.target.value))} /></label><label>Sampling seed <input type="number" min={0} max={2147483647} disabled={disabled} value={seed} onChange={e => setSeed(Number(e.target.value))} /></label><p>This campaign will optimize only the selected sample. Evaluation batch size and budget are specified in your campaign objective.</p></div>}
    </div>}
    <details><summary>Import a library</summary>
      <label>Library name (optional) <input disabled={busy || disabled} value={name} maxLength={200} onChange={e => setName(e.target.value)} /></label>
      <details><summary>Source columns and worksheet</summary><p>CSV and Excel default to the SMILES column and a recognized ID column. SDF defaults to the molecule title; enter an SDF property name to use it as the source ID.</p><label>SMILES column <input disabled={busy || disabled} value={smilesColumn} maxLength={200} onChange={e => setSmilesColumn(e.target.value)} /></label><label>Compound ID column or SDF property <input disabled={busy || disabled} value={idColumn} maxLength={200} onChange={e => setIdColumn(e.target.value)} /></label><label>Excel worksheet name (optional) <input disabled={busy || disabled} value={worksheet} maxLength={200} onChange={e => setWorksheet(e.target.value)} /></label><p>Leave the worksheet name empty to use the first worksheet. Its first populated row must contain column headers. Save SMILES and compound IDs as values.</p></details>
      <label>Upload Excel (.xlsx/.xls), SDF, CSV, or SMILES <input type="file" accept=".xlsx,.xls,.sdf,.sdf.gz,.csv,.csv.gz,.smi,.smiles,.txt,.gz" disabled={busy || disabled || !limits} onChange={e => { const file = e.target.files?.[0]; e.target.value = ''; if (file) void upload(file) }} /></label>
      <p>Gzip is supported for SDF, CSV and SMILES files.{limits && ` Excel workbook limit: ${Math.floor(limits.max_excel_bytes / 1024 / 1024)} MiB.`}</p>
      <label>Or paste SMILES, one per line with an optional ID <textarea disabled={busy || disabled} value={pasted} onChange={e => setPasted(e.target.value)} rows={4} /></label>
      <button type="button" disabled={busy || disabled || !limits || !pasted.trim()} onClick={() => void upload(new File([pasted], 'compounds.smi', { type: 'text/plain' }))}>Import pasted compounds</button>
      {busy && <button type="button" onClick={() => controller.current?.abort()}>Stop upload</button>}
      {progress && <p role="status">{progress}</p>}
    </details>
    {error && <p role="alert">{error}</p>}
    <ul>{libraries.map(row => <li key={row.id}>
      <strong>{row.name}</strong> · {row.status} · {row.processed.toLocaleString()} records processed
      {row.error && <p role="alert">{row.error}</p>}
      {row.status === 'uploading' && <label>Resume with original file <input type="file" disabled={busy || disabled} onChange={e => { const file = e.target.files?.[0]; e.target.value = ''; if (file) void upload(file, row) }} /></label>}
      {['uploading', 'queued', 'importing', 'failed'].includes(row.status) && <button type="button" disabled={busy || disabled} onClick={() => void control(row, 'cancel')}>Cancel import</button>}
      {row.status === 'failed' && <button type="button" disabled={busy || disabled} onClick={() => void control(row, 'retry')}>Retry import</button>}
      {row.processed > 0 && <button type="button" onClick={() => setBrowse(browse === row.id ? '' : row.id)}>{browse === row.id ? 'Close records' : 'Browse records'}</button>}
      {browse === row.id && <LibraryBrowser libraryId={row.id} />}
    </li>)}</ul>
    {cursor && <button type="button" onClick={() => void refresh(cursor).catch(e => setError(e.message))}>Load older libraries</button>}
  </details>
}
