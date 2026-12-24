import { createServer } from 'node:net'
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'

type El = { ref: number; id: string; parent: number; depth: number; role: string; name: string; states: string[]; bounds?: [number, number, number, number]; value?: string }
type Call = { tool: string; args: Record<string, any> }

const args = JSON.parse(process.argv[2] ?? '{}')
const ROOT = process.env.SKYDIVE_ROOT ?? process.cwd()
const SHUTTLE = process.env.LOOMHAND_SHUTTLE ?? `${process.env.HOME}/.capy/work/loomhand/shuttle`
const trees = JSON.parse(readFileSync(`${ROOT}/results/policy-trees.json`, 'utf8'))
const pins = JSON.parse(readFileSync(`${ROOT}/results/policy-pins.json`, 'utf8'))
const surface = trees.surfaces[args.window]
const pin = pins.steps[args.step]
const SHOT = `${ROOT}/${surface.shot}`
const shotB64 = readFileSync(SHOT).toString('base64')

function pathKey(p: number[]) { return p.join('/') }
const idxByPath = new Map<string, number>()
const idxByLabel = new Map<string, number[]>()
const nodes: El[] = surface.nodes.map((n: any, i: number) => {
  const p = n.path as number[]
  idxByPath.set(pathKey(p), i)
  const role = n.role === 'editor' ? 'textbox' : n.role
  const parentPath = p.slice(0, -1)
  let parent = -1
  if (p.length) parent = idxByPath.get(pathKey(parentPath)) ?? -1
  return { ref: i, id: `n${i}`, parent, depth: p.length, role, name: n.label ?? '',
    states: ['showing'], bounds: [n.x, n.y, n.w, n.h], value: n.value ?? '' }
})
const pinIdx = idxByPath.get(pathKey(pin.path))
const win = { id: 'w1', title: surface.title, role: 'window', pid: 4242, active: true, app: surface.app, bounds: surface.frame }

const MODEL = args.model ?? 'gemini-3.1-flash-lite'
const BASE = 'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions'
const KEY = process.env.GEMINI_API_KEY ?? ''
const usageLog: any[] = []
let pressed: any = null
let clicked: any = null

async function callModel(body: any, timeoutMs: number) {
  let lastErr = ''
  for (let attempt = 0; attempt < 4; attempt++) {
    const ctl = new AbortController()
    const timer = setTimeout(() => ctl.abort(), timeoutMs)
    const t0 = Date.now()
    try {
      const res = await fetch(BASE, { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${KEY}` }, body: JSON.stringify(body), signal: ctl.signal })
      clearTimeout(timer)
      const text = await res.text()
      if (res.status === 503 || res.status === 429 || res.status >= 500) { lastErr = `${res.status}: ${text.slice(0, 160)}`; await new Promise(r => setTimeout(r, 1200)); continue }
      if (!res.ok) throw new Error(`${res.status}: ${text.slice(0, 300)}`)
      const j = JSON.parse(text)
      const u = j.usage ?? {}
      usageLog.push({ model: body.model, input_tokens: u.prompt_tokens ?? 0, output_tokens: u.completion_tokens ?? 0, ms: Date.now() - t0, image: JSON.stringify(body).includes('image_url') })
      return j
    } catch (e: any) {
      clearTimeout(timer)
      lastErr = e?.name === 'AbortError' ? `timeout after ${timeoutMs}ms` : String(e?.message ?? e)
      if (e?.name === 'AbortError') throw new Error(lastErr)
      await new Promise(r => setTimeout(r, 1200))
    }
  }
  throw new Error(lastErr || 'model call failed')
}

function parseJsonObject(text: string) {
  const s = text.indexOf('{'), e = text.lastIndexOf('}')
  if (s < 0 || e <= s) throw new Error('no JSON object in reply: ' + text.slice(0, 120))
  return JSON.parse(text.slice(s, e + 1))
}

function stateParts(state: any) {
  const items = Array.isArray(state) ? state : [state]
  return items.map((v: any) => {
    if (typeof v === 'string') return { type: 'text', text: v }
    const url = v?.image_url?.url
    if (typeof url === 'string' && url.startsWith('data:image/png;base64,')) return { type: 'image_url', image_url: { url } }
    return { type: 'text', text: JSON.stringify(v) }
  })
}

const INSTRUCTIONS = 'You judge the state of a computer screen. Answer each question below and reply with one JSON object and nothing else, keyed by question. A "noul" question is a yes/no question: answer {"noul": P}, P from 0 to 1 that the answer is yes. A "choice" question picks one of its criteria keys: answer {"choice": KEY, "probabilities": {KEY: P, ...}} over all its keys, summing to 1.'

async function modelDecide(a: any) {
  const questions = a.questions as Record<string, any>
  const content: any[] = [{ type: 'text', text: `${INSTRUCTIONS}\nQuestions: ${JSON.stringify(questions)}` }, { type: 'text', text: 'State:' }, ...stateParts(a.state)]
  const timeout = a.timeout_ms ? Math.max(1000, a.timeout_ms - 50) : 60000
  const reply = await callModel({ model: MODEL, max_tokens: 800, messages: [{ role: 'user', content }] }, timeout)
  const text = reply.choices?.[0]?.message?.content
  if (!text) throw new Error('the reply holds no message text')
  const given = parseJsonObject(text)
  const answers: Record<string, any> = {}
  for (const [k, q] of Object.entries(questions)) {
    const g = given[k]
    if (!g) throw new Error(`${MODEL}: no answer for ${k}`)
    if (q.type === 'noul') {
      const p = Number(g.noul)
      if (!Number.isFinite(p)) throw new Error(`${MODEL}: ${k} has no noul`)
      answers[k] = { probability: Math.min(1, Math.max(0, p)) }
    } else {
      let choice = g.choice as string
      const probs = g.probabilities ?? {}
      if (!probs[choice]) {
        const best = Object.entries(probs).filter(([c]) => q.criteria && c in q.criteria).sort((x: any, y: any) => y[1] - x[1])[0]
        if (!best) throw new Error(`${MODEL}: ${k} chose ${choice}, not one of its criteria`)
        choice = best[0] as string
      }
      const conf = Number(g.confidence ?? probs[choice] ?? 0)
      answers[k] = { choice, confidence: conf, probabilities: probs }
    }
  }
  const u = reply.usage ?? {}
  return { answers, served: { model: MODEL, build: reply.model ?? null, id: reply.id ?? null }, usage: { model: MODEL, input_tokens: u.prompt_tokens ?? 0, output_tokens: u.completion_tokens ?? 0, cached_tokens: 0 } }
}

async function modelGround(a: any) {
  const prompt = `Locate the ${a.target} in this screenshot. Answer with one JSON object and nothing else: {"point_2d": [x, y]}, the centre of the element in coordinates from 0 to 1000 across and down the image.`
  const reply = await callModel({ model: MODEL, max_tokens: 100, messages: [{ role: 'user', content: [{ type: 'image_url', image_url: { url: 'data:image/png;base64,' + a.png_b64 } }, { type: 'text', text: prompt }] }] }, 60000)
  const text = reply.choices?.[0]?.message?.content
  if (!text) throw new Error('the reply holds no message text')
  const nums = [...text.matchAll(/\d+(?:\.\d+)?/g)].map(m => Number(m[0]))
  let px: number | undefined, py: number | undefined
  for (let i = 0; i + 1 < nums.length; i++) { const between = text.slice(nums[i] === undefined ? 0 : text.indexOf(String(nums[i])), text.indexOf(String(nums[i + 1]))); if (between.includes(',')) { px = nums[i]; py = nums[i + 1]; break } }
  if (px === undefined || py === undefined) throw new Error('grounding found no point: ' + text.slice(0, 120))
  if (px < 0 || px > 1000 || py < 0 || py > 1000) throw new Error(`grounding put point outside 0-1000: ${px},${py}`)
  const area = a.area ?? { left: 0, top: 0, width: 1512, height: 982 }
  const place = (start: number, len: number, at: number) => Math.max(Math.round(start), Math.min(Math.round(start + len) - 1, Math.round(start + at / 1000 * len)))
  const u = reply.usage ?? {}
  return { x: place(area.left ?? 0, area.width, px), y: place(area.top ?? 0, area.height, py), usage: { model: MODEL, input_tokens: u.prompt_tokens ?? 0, output_tokens: u.completion_tokens ?? 0, cached_tokens: 0 } }
}

async function modelAsk(a: any) {
  const content: any[] = [{ type: 'text', text: a.prompt }]
  for (const b64 of a.images ?? []) content.push({ type: 'image_url', image_url: { url: 'data:image/png;base64,' + b64 } })
  const reply = await callModel({ model: MODEL, max_tokens: 400, messages: [{ role: 'user', content }] }, 60000)
  const u = reply.usage ?? {}
  return { text: reply.choices?.[0]?.message?.content ?? '', usage: { model: MODEL, input_tokens: u.prompt_tokens ?? 0, output_tokens: u.completion_tokens ?? 0, cached_tokens: 0 } }
}

function answer(c: Call): any {
  const { tool, args } = c
  if (tool === 'desk_windows') return JSON.stringify([win])
  if (tool === 'desk_snapshot') return JSON.stringify({ window: win, nodes, truncated: false, ms: 1 })
  if (tool === 'desk_find') {
    const found = nodes.filter(n => n.name.toLowerCase().includes(String(args.name).toLowerCase()))
    return JSON.stringify({ window: win, found })
  }
  if (tool === 'desk_read') return JSON.stringify(nodes.find(n => n.id === args.id) ?? nodes[0])
  if (tool === 'desk_screen') return JSON.stringify({ width: trees.screen[0], height: trees.screen[1] })
  if (tool === 'desk_shot') return { text: '{}', image: shotB64 }
  if (tool === 'desk_press') { pressed = { kind: 'press', id: args.id, at: Date.now() }; return JSON.stringify({ ok: true, how: 'click' }) }
  if (tool === 'desk_act') { pressed = { kind: 'act', id: args.id, action: args.action, at: Date.now() }; return JSON.stringify({ ok: true }) }
  if (tool === 'desk_click') { clicked = { kind: 'click', x: args.x, y: args.y, at: Date.now() }; return JSON.stringify({ ok: true }) }
  if (tool === 'desk_type') return JSON.stringify({ ok: true, chars: String(args.text ?? '').length, typed: true })
  if (tool === 'desk_key') return JSON.stringify({ ok: true })
  if (tool === 'desk_focus') return JSON.stringify({ ok: true, title: win.title, pid: win.pid })
  if (tool === 'desk_at') {
    const hit = nodes.find(n => n.bounds && args.x >= n.bounds[0] && args.x < n.bounds[0] + n.bounds[2] && args.y >= n.bounds[1] && args.y < n.bounds[1] + n.bounds[3])
    return JSON.stringify({ found: hit ?? null, path: hit ? [{ id: hit.id, role: hit.role, name: hit.name }] : undefined, pid: win.pid })
  }
  if (tool === 'desk_unanswered') return 'null'
  if (tool === 'desk_wait') return JSON.stringify({ changed: false, windows: [win] })
  if (tool.startsWith('model_')) {
    const fn = tool === 'model_decide' ? modelDecide : tool === 'model_ground' ? modelGround : modelAsk
    return fn(args).then(r => ({ text: JSON.stringify(r) }))
  }
  return JSON.stringify({ ok: true })
}

const dir = mkdtempSync(`${tmpdir()}/loom-`)
const sock = `${dir}/daemon.sock`
const sockets: any[] = []
const server = createServer((s) => {
  sockets.push(s)
  let buf = Buffer.alloc(0)
  s.on('error', () => {})
  s.on('data', async (d: Buffer) => {
    buf = Buffer.concat([buf, d])
    if (buf.length < 4 || buf.length < 4 + buf.readUInt32BE(0)) return
    const c = JSON.parse(buf.subarray(4).toString()) as Call
    let out: any
    try { out = await answer(c) } catch (e: any) { out = { text: String(e?.message ?? e), error: true } }
    const payload = typeof out === 'string' ? { text: out, is_error: false } : { text: out.text, is_error: out.error ?? false, image_b64: out.image }
    const body = Buffer.from(JSON.stringify(payload))
    const head = Buffer.alloc(4); head.writeUInt32BE(body.length)
    s.end(Buffer.concat([head, body]))
  })
})
await new Promise<void>(r => server.listen(sock, r))
Object.assign(process.env, { SHUTTLE_SOCKET: sock, SHUTTLE_FLOWS: `${dir}/flows`, HOME: dir })
process.env.SHUTTLE_INPUT = 'foreground'

const mainMod = await import(`${SHUTTLE}/runtime/lib/gui_plan.mts`)
const started = Date.now()
let result: any
try { result = await mainMod.main({ steps: args.steps }) } catch (e: any) { result = { ok: false, error: String(e?.stack ?? e) } }
const ms = Date.now() - started
await new Promise(r => setTimeout(r, 50))
server.close(); for (const s of sockets) s.destroy()

let landed = false, errPx: number | null = null, point: number[] | null = null, chosenIdx = -1
if (pressed?.id && nodes.some(n => n.id === pressed.id)) {
  chosenIdx = nodes.findIndex(n => n.id === pressed.id)
  landed = chosenIdx === pinIdx
  const b = nodes[chosenIdx].bounds!
  point = [Math.round(b[0] + b[2] / 2), Math.round(b[1] + b[3] / 2)]
} else if (clicked) {
  point = [clicked.x, clicked.y]
  landed = clicked.x >= pin.x && clicked.x < pin.x + pin.w && clicked.y >= pin.y && clicked.y < pin.y + pin.h
}
if (point) errPx = Math.round(Math.hypot(point[0] - (pin.x + pin.w / 2), point[1] - (pin.y + pin.h / 2)))
const tokensIn = usageLog.reduce((a, u) => a + u.input_tokens, 0)
const tokensOut = usageLog.reduce((a, u) => a + u.output_tokens, 0)
const out = { step: args.step, target: args.target, window: args.window, ok: result?.ok, ms,
  landed, chosen: chosenIdx >= 0 ? { idx: chosenIdx, role: nodes[chosenIdx].role, name: nodes[chosenIdx].name, bounds: nodes[chosenIdx].bounds } : null,
  pin: { idx: pinIdx, role: pin.role, label: pin.label, bounds: [pin.x, pin.y, pin.w, pin.h] },
  pressed, clicked, errPx, model_calls: usageLog.length, tokens_in: tokensIn, tokens_out: tokensOut, usage: usageLog,
  escalate: result?.escalate ? { step: result.escalate.step, reason: result.escalate.reason } : undefined,
  trace: result?.trace, raw: args.raw ? result : undefined }
writeFileSync(args.out, JSON.stringify(out, null, 1))
console.log(JSON.stringify({ step: out.step, landed, chosen: out.chosen && `${out.chosen.role}:${out.chosen.name}`, ok: out.ok, ms, calls: out.model_calls, tokens_in: tokensIn, tokens_out: tokensOut, escalate: out.escalate?.reason?.slice(0, 200), how: out.trace?.[0]?.how }))
process.exit(0)
