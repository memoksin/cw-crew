import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'
import type { Engine } from 'claude-code/testing'

const DIR = '/runs'
// The repo's own bin/cw: the plugin under test is loaded from this checkout.
const CW = decodeURIComponent(new URL('../bin/cw', (import.meta as unknown as { url: string }).url).pathname)
const NOW = 1_791_800_000_000
const meta = (name: string) =>
  JSON.stringify({
    role: 'coder',
    model: 'claude-sonnet-5-5',
    session: 's',
    resume: '',
    task: `Task of ${name}`,
    start: NOW / 1000 - 30,
    tmo: 3600,
    web: false,
    pid: 1,
    name,
  })
const FILES: Record<string, string> = {
  'a.meta': meta('alpha'),
  'a.events': '{"e":"init","sid":"sid-a","t":1791799971000}\n{"e":"tool","tool":"Bash","arg":"tests/run.sh x","t":1791799975000}\n',
  'a.jsonl': '{"type":"assistant","message":{"content":[{"type":"text","text":"Running the tests now."}]}}\n',
}

// fs.stat over a test's files; a missing one is denied like a missing path.
const statOf =
  (files: Record<string, string>, mtime: (name: string) => number = () => NOW - 1000) =>
  async (_$: unknown, e: { path: string }) => {
    const name = e.path.slice(e.path.lastIndexOf('/') + 1)
    return (
      name in files ? { value: { kind: 'file', size: files[name]!.length, mtimeMs: mtime(name), isLink: false } } : { deny: `no ${name}` }
    ) as never
  }

test('finished and failed workers raise no toast', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  const files: Record<string, string> = {}
  for (const [id, name, age, failed] of [
    ['a', 'recent', 1000, false],
    ['b', 'old', 20_000, false],
    ['c', 'tested', 1000, true],
  ] as const) {
    files[`${id}.meta`] = meta(name)
    files[`${id}.done`] = '0'
    files[`${id}.events`] =
      JSON.stringify({ e: 'result', ok: true, t: NOW - age }) +
      '\n' +
      (failed ? JSON.stringify({ e: 'accept_end', ok: false, rc: 1, t: NOW - age }) + '\n' : '')
  }
  on(
    'fs.list',
    async () =>
      ({ value: Object.entries(files).map(([name, text]) => ({ name, kind: 'file', size: text.length, mtimeMs: NOW - 1000 })) }) as never,
  )
  on('fs.stat', statOf(files))
  on('fs.read', async (_$, e) => {
    const name = e.path.slice(DIR.length + 1)
    return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
  })
  const toasts: string[] = []
  on('ui.toast', async (_$, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.status', 'ui.log', 'ui.blit'] as const) on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(500)
  expect(toasts).toEqual([])
  await clock.advance(500)
  expect(toasts).toEqual([])
})

test('an empty or invalid .done is retried until it contains an exit code', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  const files: Record<string, string> = {
    ...FILES,
    'a.done': '',
    'a.events': `${FILES['a.events']}\n${JSON.stringify({ e: 'result', ok: true, t: NOW - 1000 })}\n`,
  }
  on(
    'fs.list',
    async (_$, e) =>
      ({
        value:
          e.path === DIR
            ? Object.entries(files).map(([name, text]) => ({ name, kind: 'file', size: text.length, mtimeMs: NOW - 1000 }))
            : [],
      }) as never,
  )
  on('fs.stat', statOf(files))
  on('fs.read', async (_$, e) => {
    const name = e.path.slice(DIR.length + 1)
    return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
  })
  const status: (string | undefined)[] = []
  on('ui.status', async (_$, e) => {
    status.push((e as { text?: string }).text)
    return { value: undefined }
  })
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.toast', 'ui.log', 'ui.blit'] as const) on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(500)
  expect(status.at(-1)).toMatch(/1 working/)
  files['a.done'] = '0junk'
  await clock.advance(500)
  expect(status.at(-1)).toMatch(/1 working/)
  files['a.done'] = '0\n'
  await clock.advance(500)
  expect(status.at(-1)).toBeUndefined()
})

for (const surface of ['terminal', 'desktop'] as const)
  test(`${surface}: the crew pane draws cards with a details button, opens the detail view and goes back`, async ($, on) => {
    const clock = mock.clock(on, { now: NOW })
    mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
    on(
      'fs.list',
      async () =>
        ({ value: Object.entries(FILES).map(([name, text]) => ({ name, kind: 'file', size: text.length, mtimeMs: NOW - 1000 })) }) as never,
    )
    on('fs.stat', statOf(FILES))
    on('fs.read', async (_$, e) => {
      if (e.path.includes('/frames/')) return { value: { base64: 'UE5H' } }
      const name = e.path.slice(DIR.length + 1)
      if (!(name in FILES)) return { deny: `no ${name}` }
      return { value: FILES[name] } as never
    })
    on('session.id', async () => ({ value: 's' }))
    on('session.start', async (_$, e) => e as never)
    for (const ev of ['command.register', 'ui.status', 'ui.toast', 'ui.log'] as const) on(ev, async () => ({ value: undefined }) as never)
    on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
    on('ui.blit', async () => ({ value: {} }))
    const actions: (readonly string[])[] = []
    on('process.run', async (_$, e) => {
      expect(e.init?.env?.['CLAUDE_CODE_SESSION_ID']).toBe('s')
      if (e.argv[2] === '--claude') actions.push(e.argv.slice(2))
      return { value: { exitCode: 0, stdout: 'stopped', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    })
    await $.session.start({ cwd: '/w' } as never)
    await clock.advance(500)
    const ui = await $.ui.mount({
      plugin: 'cw-crew',
      surface,
      component: 'Pane',
      requestId: 'cw-crew',
      props: { title: 'Crew', isFocused: false, bodyColumns: 60, placement: 'dock' } as never,
    })
    await ui.drawn()
    expect(await ui.find({ key: 'open-a' })).toBeDefined()
    if (surface === 'desktop')
      expect(String((await ui.find({ type: 'Svg' }))?.props['source'])).toContain('href="data:image/png;base64,UE5H"')
    await ui.press({ key: 'open-a' })
    await clock.advance(500)
    expect(await ui.find({ type: 'Text', text: /Running the tests now/ })).toBeDefined()
    await ui.press({ key: 'tab-steps' })
    expect(await ui.find({ type: 'Text', text: /tests\/run\.sh x/ })).toBeDefined()
    expect(await ui.find({ key: 'copy' })).toBeDefined()
    await ui.press({ key: 'stop' })
    expect(actions).toEqual([])
    await ui.press({ key: 'stop' })
    await clock.advance(100)
    expect(actions).toEqual([['--claude', 'crew_kill', 'a']])
    await ui.press({ key: 'back' })
    expect(await ui.find({ key: 'open-a' })).toBeDefined()
  })

// A mounted pane over one running worker; `creatures` is what `cw config get creatures` answers.
async function mountCrew($: Engine, on: On, surface: 'terminal' | 'desktop', creatures: boolean) {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  on(
    'fs.list',
    async () =>
      ({ value: Object.entries(FILES).map(([name, text]) => ({ name, kind: 'file', size: text.length, mtimeMs: NOW - 1000 })) }) as never,
  )
  on('fs.stat', statOf(FILES))
  on('fs.read', async (_$, e) => {
    if (e.path.includes('/frames/')) return { value: { base64: `UE5H${e.path.length}` } }
    const name = e.path.slice(DIR.length + 1)
    return name in FILES ? ({ value: FILES[name] } as never) : { deny: `no ${name}` }
  })
  on('process.run', async () => ({
    value: { exitCode: 0, stdout: `creatures = ${creatures}  [user]\n`, stderr: '', isStdoutTruncated: false, isStderrTruncated: false },
  }))
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.status', 'ui.toast', 'ui.log'] as const) on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  const blits: string[] = []
  on('ui.blit', async (_$, e) => {
    blits.push(e.key)
    return { value: {} }
  })
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(500)
  const ui = await $.ui.mount({
    plugin: 'cw-crew',
    surface,
    component: 'Pane',
    requestId: 'cw-crew',
    props: { title: 'Crew', isFocused: false, bodyColumns: 60, placement: 'dock' } as never,
  })
  await ui.drawn()
  return { clock, ui, blits }
}

test('desktop: sprites animate inside one SVG, under the limit, with no per-frame blit', async ($, on) => {
  const { clock, ui, blits } = await mountCrew($, on, 'desktop', true)
  const source = String((await ui.find({ type: 'Svg' }))?.props['source'])
  expect(source).toContain('<animate attributeName="href"')
  expect(source).toContain('repeatCount="indefinite"')
  expect(source.length).toBeLessThan(131_072)
  await clock.advance(2000)
  expect(blits).toEqual([])
})

test('creatures off: no sprites on the desktop and no frame blits on the terminal', async ($, on) => {
  const desk = await mountCrew($, on, 'desktop', false)
  const source = String((await desk.ui.find({ type: 'Svg' }))?.props['source'])
  expect(source).not.toContain('<use')
  expect(source).not.toContain('data:image/png')
  expect(await desk.ui.find({ key: 'open-a' })).toBeDefined()
})

test('creatures off: the terminal draws the cards with no Image and never blits a frame', async ($, on) => {
  const { clock, ui, blits } = await mountCrew($, on, 'terminal', false)
  expect(await ui.find({ type: 'Image' })).toBeUndefined()
  expect(await ui.find({ key: 'open-a' })).toBeDefined()
  await clock.advance(2000)
  expect(blits).toEqual([])
})

test('windows: with only USERPROFILE set the pane reads runs from ~/.claude/cw-runs', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { USERPROFILE: 'C:\\Users\\x' })
  const listed: string[] = []
  on('fs.list', async (_$, e) => {
    listed.push(e.path)
    return { value: Object.entries(FILES).map(([name, text]) => ({ name, kind: 'file', size: text.length, mtimeMs: NOW - 1000 })) } as never
  })
  on('fs.stat', statOf(FILES))
  on('fs.read', async (_$, e) => {
    if (e.path.includes('/frames/')) return { value: { base64: 'UE5H' } }
    const name = e.path.slice(e.path.lastIndexOf('/') + 1)
    if (!(name in FILES) || !e.path.includes('C:/Users/x/.claude/cw-runs/')) return { deny: `no ${e.path}` }
    return { value: FILES[name] } as never
  })
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.status', 'ui.toast', 'ui.log'] as const) on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  on('ui.blit', async () => ({ value: {} }))
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(500)
  // A non-Windows host resolves C:/ as relative to the cwd, so match the tail.
  expect(listed[0]?.endsWith('C:/Users/x/.claude/cw-runs')).toBe(true)
  const ui = await $.ui.mount({
    plugin: 'cw-crew',
    surface: 'terminal',
    component: 'Pane',
    requestId: 'cw-crew',
    props: { title: 'Crew', isFocused: false, bodyColumns: 60, placement: 'dock' } as never,
  })
  await ui.drawn()
  expect(await ui.find({ key: 'open-a' })).toBeDefined()
})

test('a request the lead closed (cwopen -x renames .ask) lowers the hand', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  const files: Record<string, string> = {
    ...FILES,
    'a.done': '0',
    'a.ask': 'PERMISSION: Bash(rm x)',
    'a.events': `${FILES['a.events']}{"e":"result","ok":true,"sub":"success","sid":"sid-a","turns":2,"denied":1,"out":10,"t":1791799990000}\n`,
  }
  on(
    'fs.list',
    async () =>
      ({ value: Object.entries(files).map(([name, text]) => ({ name, kind: 'file', size: text.length, mtimeMs: NOW - 1000 })) }) as never,
  )
  on('fs.stat', statOf(files))
  on('fs.read', async (_$, e) => {
    const name = e.path.slice(DIR.length + 1)
    return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
  })
  const status: (string | undefined)[] = []
  on('ui.status', async (_$, e) => {
    status.push((e as { text?: string }).text)
    return { value: undefined }
  })
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.toast', 'ui.log', 'ui.blit'] as const) on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(500)
  expect(status.at(-1)).toMatch(/waiting for an answer/)
  delete files['a.ask']
  files['a.closed'] = 'PERMISSION: Bash(rm x)'
  await clock.advance(500)
  expect(status.at(-1)).toBeUndefined()
})

test('a run whose heartbeat went stale (cw killed, no .done) stops counting as working, and comes back if it beats again', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  const files: Record<string, string> = { ...FILES, 'a.hb': '' }
  let hbAt = NOW - 200_000
  // cw keeps its live/ marker while its process lives, even when the heartbeat stalls (laptop asleep).
  on(
    'fs.list',
    async (_$, e) =>
      ({
        value:
          e.path === `${DIR}/live`
            ? [{ name: 'a', kind: 'file', size: 0, mtimeMs: NOW - 1000 }]
            : Object.entries(files).map(([name, text]) => ({
                name,
                kind: 'file',
                size: text.length,
                mtimeMs: name === 'a.hb' ? hbAt : NOW - 1000,
              })),
      }) as never,
  )
  on(
    'fs.stat',
    statOf(files, (name) => (name === 'a.hb' ? hbAt : NOW - 1000)),
  )
  on('fs.read', async (_$, e) => {
    const name = e.path.slice(DIR.length + 1)
    return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
  })
  const status: (string | undefined)[] = []
  on('ui.status', async (_$, e) => {
    status.push((e as { text?: string }).text)
    return { value: undefined }
  })
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.toast', 'ui.log', 'ui.blit'] as const) on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(500)
  expect(status.some((s) => s?.includes('working'))).toBe(false)
  hbAt = NOW
  await clock.advance(500)
  expect(status.at(-1)).toMatch(/1 working/)
})

test('a DIED run (stale heartbeat, no .done) is settled: the pane stops stat-ing its files, and a fresh heartbeat wakes it', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  const files: Record<string, string> = { ...FILES, 'a.hb': '' }
  let hbAt = NOW - 200_000
  const listed: string[] = []
  on('fs.list', async (_$, e) => {
    listed.push(e.path)
    return {
      value:
        e.path === DIR
          ? Object.entries(files).map(([name, text]) => ({
              name,
              kind: 'file',
              size: text.length,
              mtimeMs: name === 'a.hb' ? hbAt : NOW - 1000,
            }))
          : [],
    } as never
  })
  const stats: string[] = []
  const stat = statOf(files, (name) => (name === 'a.hb' ? hbAt : NOW - 1000))
  on('fs.stat', async (_$, e) => {
    stats.push(e.path)
    return stat(_$, e)
  })
  on('fs.read', async (_$, e) => {
    const name = e.path.slice(DIR.length + 1)
    return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
  })
  const status: (string | undefined)[] = []
  on('ui.status', async (_$, e) => {
    status.push((e as { text?: string }).text)
    return { value: undefined }
  })
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.toast', 'ui.log', 'ui.blit'] as const) on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(7000)
  const before = stats.length
  await clock.advance(4000)
  expect(stats.length).toBe(before)
  hbAt = clock.now()
  files['live-a'] = ''
  await clock.advance(1000)
  expect(stats.length).toBeGreaterThan(before)
})

test('opening a detail view wakes an idle pane at once', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  const files: Record<string, string> = {
    ...FILES,
    'a.done': '0',
    'a.events': `${FILES['a.events']}${JSON.stringify({ e: 'result', ok: true, t: NOW - 10_000 })}\n`,
  }
  on(
    'fs.list',
    async (_$, e) =>
      ({
        value:
          e.path === DIR
            ? Object.entries(files).map(([name, text]) => ({ name, kind: 'file', size: text.length, mtimeMs: NOW - 1000 }))
            : [],
      }) as never,
  )
  on('fs.stat', statOf(files))
  const reads: string[] = []
  on('fs.read', async (_$, e) => {
    if (e.path.includes('/frames/')) return { value: { base64: 'UE5H' } }
    const name = e.path.slice(DIR.length + 1)
    reads.push(name)
    return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
  })
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.status', 'ui.toast', 'ui.log', 'ui.blit'] as const)
    on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(7000)
  const ui = await $.ui.mount({
    plugin: 'cw-crew',
    surface: 'terminal',
    component: 'Pane',
    requestId: 'cw-crew',
    props: { title: 'Crew', isFocused: false, bodyColumns: 60, placement: 'dock' } as never,
  })
  await ui.drawn()
  await ui.press({ key: 'open-a' })
  await clock.advance(500)
  expect(reads).toContain('a.jsonl')
})

test('after the first poll only live/ is listed, and a new worker shows up through its marker', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  const files: Record<string, string> = { ...FILES }
  let live: string[] = []
  const listed: string[] = []
  on('fs.list', async (_$, e) => {
    listed.push(e.path)
    const all = e.path === `${DIR}/live` ? live.map((name) => [name, '']) : Object.entries(files)
    return { value: all.map(([name, text]) => ({ name, kind: 'file', size: text!.length, mtimeMs: NOW - 1000 })) } as never
  })
  on('fs.stat', statOf(files))
  on('fs.read', async (_$, e) => {
    const name = e.path.slice(DIR.length + 1)
    return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
  })
  const status: (string | undefined)[] = []
  on('ui.status', async (_$, e) => {
    status.push((e as { text?: string }).text)
    return { value: undefined }
  })
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.toast', 'ui.log', 'ui.blit'] as const) on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(500)
  expect(status.at(-1)).toMatch(/1 working/)
  files['b.meta'] = meta('beta')
  files['b.events'] = '{"e":"init","sid":"sid-b","t":1791799980000}\n'
  live = ['b']
  await clock.advance(500)
  expect(status.at(-1)).toMatch(/2 working/)
  expect(listed[0]).toBe(DIR)
  expect(listed.slice(1).every((p) => p === `${DIR}/live`)).toBe(true)
})

test('detail view: shows what it cuts, the Bash note, and jumps to the next asking worker', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  const long = 'x'.repeat(450)
  const text = (t: string) => JSON.stringify({ type: 'assistant', message: { content: [{ type: 'text', text: t }] } })
  const files: Record<string, string> = {
    'a.meta': meta('alpha'),
    'a.events':
      '{"e":"init","sid":"sid-a","t":1791799971000}\n' +
      Array.from({ length: 12 }, (_, i) =>
        JSON.stringify({ e: 'tool', tool: 'Bash', arg: `cmd${i}`, note: `why${i}`, t: 1791799972000 + i }),
      ).join('\n') +
      '\n',
    'a.jsonl': [long, 'n2', 'n3', 'n4', 'n5', 'n6'].map(text).join('\n') + '\n',
    'b.meta': meta('beta'),
    'b.events': '{"e":"init","sid":"sid-b","t":1791799971000}\n{"e":"result","ok":true,"t":1791799990000}\n',
    'b.done': '0',
    'b.ask': 'which?',
  }
  on(
    'fs.list',
    async () =>
      ({ value: Object.entries(files).map(([name, t]) => ({ name, kind: 'file', size: t.length, mtimeMs: NOW - 1000 })) }) as never,
  )
  on('fs.stat', statOf(files))
  on('fs.read', async (_$, e) => {
    if (e.path.includes('/frames/')) return { value: { base64: 'UE5H' } }
    const name = e.path.slice(DIR.length + 1)
    return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
  })
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.status', 'ui.toast', 'ui.log', 'ui.blit'] as const)
    on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(500)
  const ui = await $.ui.mount({
    plugin: 'cw-crew',
    surface: 'terminal',
    component: 'Pane',
    requestId: 'cw-crew',
    props: { title: 'Crew', isFocused: false, bodyColumns: 60, placement: 'dock' } as never,
  })
  await ui.drawn()
  await ui.press({ key: 'open-a' })
  await clock.advance(500)
  expect(await ui.find({ type: 'Text', text: /… \+2 earlier/ })).toBeDefined()
  await ui.press({ key: 'tab-steps' })
  expect(await ui.find({ type: 'Text', text: /… \+2 earlier/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /why11/ })).toBeDefined()
  expect(await ui.find({ key: 'next-ask' })).toBeDefined()
  await ui.press({ key: 'next-ask' })
  await clock.advance(500)
  expect(await ui.find({ key: 'dismiss' })).toBeDefined()
  expect(await ui.find({ key: 'answer' })).toBeDefined()
  expect(await ui.find({ key: 'stop' })).toBeUndefined()
})

for (const sid of ['a', 'b']) {
  test(`lead ${sid} auto-opens once, only on its own launch in the shared log`, async ($, on) => {
    const clock = mock.clock(on, { now: NOW })
    mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
    const files: Record<string, string> = {}
    on(
      'fs.list',
      async (_$, e) =>
        ({
          value: Object.entries(files).map(([name, text]) => ({
            name: e.path === DIR ? name : name.slice(0, -5),
            kind: 'file',
            size: text.length,
            mtimeMs: NOW,
          })),
        }) as never,
    )
    on('fs.stat', statOf(files))
    on('fs.read', async (_$, e) => {
      if (e.path.includes('/frames/')) return { value: { base64: 'UE5H' } }
      const name = e.path.slice(DIR.length + 1)
      return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
    })
    on('session.id', async () => ({ value: sid }))
    on('session.start', async (_$, e) => e as never)
    for (const ev of ['command.register', 'ui.log', 'ui.blit'] as const) on(ev, async () => ({ value: undefined }) as never)
    const notices: string[] = []
    for (const ev of ['ui.open', 'ui.status', 'ui.toast'] as const)
      on(ev, async () => {
        notices.push(ev)
        return { value: { isPlaced: true } } as never
      })
    await $.session.start({ cwd: '/same' } as never)
    await clock.advance(500)
    expect(notices).toEqual([])
    for (const id of ['a', 'b']) {
      files[`${id}.meta`] = JSON.stringify({ ...JSON.parse(meta(id)), session: id })
      await clock.advance(6000)
      expect(notices).toEqual(sid === 'b' && id === 'a' ? [] : ['ui.status', 'ui.open'])
    }
    const ui = await $.ui.mount({
      plugin: 'cw-crew',
      surface: 'desktop',
      component: 'Pane',
      requestId: 'cw-crew',
      props: { title: 'Crew', isFocused: false, bodyColumns: 60, placement: 'dock' } as never,
    })
    await ui.drawn()
    expect(await ui.find({ key: `open-${sid}` })).toBeDefined()
    expect(await ui.find({ key: sid === 'a' ? 'open-b' : 'open-a' })).toBeUndefined()
  })
}

test('only exact lead matches count, even with missing or stale lead files', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  const other = (name: string, session: string) => JSON.stringify({ ...JSON.parse(meta(name)), session })
  const files: Record<string, string> = {
    ...FILES,
    'a.hb': '',
    'b.meta': other('open', 'o1'),
    'b.hb': '',
    'lead-o1': '',
    'c.meta': other('mine-before', 'o2'),
    'c.hb': '',
    'lead-o2': '',
    'd.meta': other('no-marker', 'codex'),
    'd.hb': '',
    'e.meta': other('unknown', ''),
    'f.meta': other('child', 'sid-a'),
  }
  const mtime = (name: string) => (name === 'lead-o2' ? NOW - 120_000 : NOW - 1000)
  on(
    'fs.list',
    async (_$, e) =>
      ({
        value:
          e.path === DIR
            ? Object.entries(files).map(([name, text]) => ({ name, kind: 'file', size: text.length, mtimeMs: mtime(name) }))
            : [],
      }) as never,
  )
  on('fs.stat', statOf(files, mtime))
  on('fs.read', async (_$, e) => {
    const name = e.path.slice(DIR.length + 1)
    return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
  })
  const writes: string[] = []
  on('fs.write', async (_$, e) => {
    writes.push(e.path)
    return { value: undefined }
  })
  const status: (string | undefined)[] = []
  on('ui.status', async (_$, e) => {
    status.push((e as { text?: string }).text)
    return { value: undefined }
  })
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.toast', 'ui.log', 'ui.blit'] as const) on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(500)
  expect(status.at(-1)).toMatch(/1 working/)
  expect(writes).toEqual([])
})

test('session changes drop old workers, stay closed when empty and resume only the current lead', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  const other = (name: string, session: string) => JSON.stringify({ ...JSON.parse(meta(name)), session })
  const files: Record<string, string> = { ...FILES, 'a.hb': '', 'b.meta': other('gone', 'o1'), 'b.hb': '', 'lead-o1': '' }
  let leadAt = NOW - 1000
  const mtime = (name: string) =>
    name === 'lead-o1' ? leadAt : name.endsWith('.hb') || name.startsWith('lead-') ? clock.now() - 1000 : NOW - 1000
  on(
    'fs.list',
    async (_$, e) =>
      ({
        value:
          e.path === DIR
            ? Object.entries(files).map(([name, text]) => ({ name, kind: 'file', size: text.length, mtimeMs: mtime(name) }))
            : e.path === `${DIR}/live`
              ? ['a', 'b'].map((name) => ({ name, kind: 'file', size: 0, mtimeMs: NOW - 1000 }))
              : [],
      }) as never,
  )
  on('fs.stat', async (_$, e: { path: string }) => {
    const name = e.path.slice(e.path.lastIndexOf('/') + 1)
    return (
      name in files ? { value: { kind: 'file', size: files[name]!.length, mtimeMs: mtime(name), isLink: false } } : { deny: `no ${name}` }
    ) as never
  })
  on('fs.read', async (_$, e) => {
    const name = e.path.slice(DIR.length + 1)
    return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
  })
  on('fs.write', async (_$, e) => {
    files[e.path.slice(e.path.lastIndexOf('/') + 1)] = e.text
    return { value: undefined }
  })
  let sid = ''
  on('session.id', async () => ({ value: sid }))
  const status: (string | undefined)[] = []
  on('ui.status', async (_$, e) => {
    status.push((e as { text?: string }).text)
    return { value: undefined }
  })
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.toast', 'ui.log', 'ui.blit'] as const) on(ev, async () => ({ value: undefined }) as never)
  const opened: string[] = []
  const closed: string[] = []
  on('ui.open', async () => {
    opened.push(sid)
    return { value: { isPlaced: true } } as never
  })
  on('ui.close', async () => {
    closed.push(sid)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(500)
  expect(opened).toEqual([])
  sid = 's'
  await clock.advance(500)
  expect(status.at(-1)).toMatch(/1 working/)
  sid = 's2'
  await clock.advance(500)
  expect(status.at(-1)).toBe(undefined)
  expect(closed).toEqual(['s2'])
  leadAt = NOW - 120_000
  await clock.advance(10_500)
  expect(opened).toEqual(['s'])
  sid = 'o1'
  await clock.advance(500)
  expect(status.at(-1)).toMatch(/1 working/)
  sid = 's'
  await clock.advance(500)
  expect(opened).toEqual(['s', 'o1', 's'])
  expect(status.at(-1)).toMatch(/1 working/)
})

test('a worker that starts and finishes between polls still gets a card without a live marker', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  const files: Record<string, string> = { ...FILES }
  let dirMtime = NOW - 1000
  on(
    'fs.list',
    async (_$, e) =>
      ({
        value:
          e.path === DIR ? Object.entries(files).map(([name, text]) => ({ name, kind: 'file', size: text.length, mtimeMs: dirMtime })) : [],
      }) as never,
  )
  const stat = statOf(files)
  on('fs.stat', async ($, e) =>
    e.path === DIR ? ({ value: { kind: 'dir', size: 0, mtimeMs: dirMtime, isLink: false } } as never) : stat($, e),
  )
  on('fs.read', async (_$, e) => {
    if (e.path.includes('/frames/')) return { value: { base64: 'UE5H' } }
    const name = e.path.slice(DIR.length + 1)
    return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
  })
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.status', 'ui.toast', 'ui.log'] as const) on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  on('ui.blit', async () => ({ value: {} }))
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(500)
  files['b.meta'] = meta('beta')
  files['b.done'] = '0'
  files['b.events'] = JSON.stringify({ e: 'result', ok: true, t: NOW + 500 }) + '\n'
  dirMtime = NOW + 500
  await clock.advance(500)
  const ui = await $.ui.mount({
    plugin: 'cw-crew',
    surface: 'terminal',
    component: 'Pane',
    requestId: 'cw-crew',
    props: { title: 'Crew', isFocused: false, bodyColumns: 60, placement: 'dock' } as never,
  })
  await ui.drawn()
  expect(await ui.find({ key: 'open-b' })).toBeDefined()
})

test('a finished card shelves with the clock alone: the pane redraws shorter', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  const files: Record<string, string> = {
    ...FILES,
    'a.done': '0',
    'a.events': `${FILES['a.events']}${JSON.stringify({ e: 'result', ok: true, t: NOW - 1000 })}\n`,
  }
  on(
    'fs.list',
    async (_$, e) =>
      ({
        value:
          e.path === DIR
            ? Object.entries(files).map(([name, text]) => ({ name, kind: 'file', size: text.length, mtimeMs: NOW - 1000 }))
            : [],
      }) as never,
  )
  on('fs.stat', statOf(files))
  on('fs.read', async (_$, e) => {
    const name = e.path.slice(DIR.length + 1)
    return name in files ? ({ value: files[name] } as never) : { deny: `no ${name}` }
  })
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.status', 'ui.toast', 'ui.log', 'ui.blit'] as const)
    on(ev, async () => ({ value: undefined }) as never)
  on('ui.open', async () => ({ value: { isPlaced: true } }) as never)
  await $.session.start({ cwd: '/w' } as never)
  await clock.advance(500)
  const ui = await $.ui.mount({
    plugin: 'cw-crew',
    surface: 'terminal',
    component: 'Pane',
    requestId: 'cw-crew',
    props: { title: 'Crew', isFocused: false, bodyColumns: 60, placement: 'dock' } as never,
  })
  await ui.drawn()
  const rows = () => ui.find({ type: 'Raster' }).then((r) => Number(r?.props['rows']))
  const before = await rows()
  await clock.advance(130_000)
  await ui.drawn()
  expect(await rows()).toBeLessThan(before)
})

test('/cw-crew:priority and sandbox run cw config themselves, with no model turn', async ($, on) => {
  mock.clock(on, { now: NOW })
  mock.env(on, { CW_LOG_DIR: DIR, HOME: '/h' })
  on('fs.list', async () => ({ value: [] }) as never)
  on('session.id', async () => ({ value: 's' }))
  on('session.start', async (_$, e) => e as never)
  for (const ev of ['command.register', 'ui.status', 'ui.toast', 'ui.log', 'ui.blit'] as const)
    on(ev, async () => ({ value: undefined }) as never)
  const calls: { argv: readonly string[]; sid: string | undefined }[] = []
  const replies: { exitCode: number; stdout: string; stderr: string }[] = []
  on('process.run', async (_$, e) => {
    calls.push({ argv: e.argv, sid: e.init?.env?.['CLAUDE_CODE_SESSION_ID'] })
    const r = replies.shift() ?? { exitCode: 99, stdout: '', stderr: 'unexpected call' }
    return { value: { ...r, isStdoutTruncated: false, isStderrTruncated: false } }
  })
  await $.session.start({ cwd: '/w' } as never)
  calls.length = 0 // the start read `creatures` once

  replies.push(
    { exitCode: 0, stdout: 'cw config: priority = ["api", "codex", "claude"] in the user cw.json (/x)\n', stderr: '' },
    { exitCode: 0, stdout: 'cw config: priority is not set in the session cw.json (/x)\n', stderr: '' },
    { exitCode: 0, stdout: 'priority = api:codex:claude  [user]\n', stderr: '' },
  )
  const { text } = await $.command.run({ command: 'cw-crew:priority', args: ' api:codex:claude ' } as never)
  expect(calls.map((c) => c.argv.slice(2))).toEqual([
    ['config', 'set', '--user', 'priority', 'api:codex:claude'],
    ['config', 'unset', '--session', 'priority'],
    ['config', 'get', 'priority'],
  ])
  for (const c of calls) {
    expect(c.argv.slice(0, 2)).toEqual(['sh', CW])
    expect(c.sid).toBe('s')
  }
  expect(text).toBe('Worker order: api → codex → claude (your cw.json)')

  // A failed set shows cw's own error and reads nothing after it.
  calls.length = 0
  replies.push({ exitCode: 2, stdout: '', stderr: 'cw config: sandbox.netwrk is not a setting\n' })
  const failed = await $.command.run({ command: 'cw-crew:sandbox', args: 'netwrk true' } as never)
  expect(calls.map((c) => c.argv.slice(2))).toEqual([['config', 'set', '--session', 'sandbox.netwrk', 'true']])
  expect(calls[0]!.argv.slice(0, 2)).toEqual(['sh', CW])
  expect(calls[0]!.sid).toBe('s')
  expect(failed.text).toBe('cw config: sandbox.netwrk is not a setting')

  calls.length = 0
  replies.push(
    { exitCode: 0, stdout: 'cw config: sandbox.network = true in the session cw.json (/x)\n', stderr: '' },
    { exitCode: 0, stdout: 'sandbox = {"network":true}  [session+user]\n', stderr: '' },
  )
  const opened = await $.command.run({ command: 'cw-crew:sandbox', args: 'network true' } as never)
  expect(calls.map((c) => c.argv.slice(2))).toEqual([
    ['config', 'set', '--session', 'sandbox.network', 'true'],
    ['config', 'get', 'sandbox'],
  ])
  expect(opened.text).toBe('Sandbox: {"network":true} (this session)')

  calls.length = 0
  replies.push({ exitCode: 0, stdout: 'sandbox = {}  [default]\n', stderr: '' })
  const bare = await $.command.run({ command: 'cw-crew:sandbox', args: '' } as never)
  expect(calls.map((c) => c.argv.slice(2))).toEqual([['config', 'get', 'sandbox']])
  expect(bare.text).toBe('Sandbox: on, network off (default)')

  // /cw-crew:config passes its words through and keeps cw's own output.
  calls.length = 0
  replies.push({ exitCode: 0, stdout: 'mode = lean  [project]\n', stderr: '' })
  const raw = await $.command.run({ command: 'cw-crew:config', args: 'get mode' } as never)
  expect(calls.map((c) => c.argv.slice(2))).toEqual([['config', 'get', 'mode']])
  expect(raw.text).toBe('mode = lean  [project]')
  for (const c of calls) expect(c.argv.slice(0, 2)).toEqual(['sh', CW])
})
