// bun tools/dump.ts out.json: every reachable image frame (variant x state x frame x blink) at BIG_S hi-res pixels per pixel.
import { ALL_POSES, BIG_H, BIG_S, BIG_W, BLINKS, INTRO, LOOP, bigSprite, frameCount, frameFile, type Look } from '../hooks/creatures'

const out: Record<string, number[]> = { __size: [BIG_W * BIG_S, BIG_H * BIG_S] }
// Sheet order for the Codex board: poses in ALL_POSES order, a blinkable frame followed by its blink twin.
const poses: Record<string, { intro: number; loop: number; blink: boolean; start: number }> = {}
let start = 0
for (const state of ALL_POSES) {
  const blink = BLINKS.includes(state)
  poses[state] = { intro: INTRO[state] ?? 0, loop: LOOP[state], blink, start }
  start += frameCount(state) * (blink ? 2 : 1)
}
await Bun.write(process.argv[3] ?? 'layout.json', JSON.stringify({ w: BIG_W * BIG_S, h: BIG_H * BIG_S, count: start, poses }))
for (const [role, opus] of [
  ['scout', false],
  ['reviewer', false],
  ['coder', false],
  ['coder', true],
] as const) {
  for (const state of ALL_POSES) {
    for (let frame = 0; frame < frameCount(state); frame++) {
      for (const blink of BLINKS.includes(state) ? [false, true] : [false]) {
        const l: Look = { role, opus, state, frame, blink }
        out[frameFile(l)] = [...bigSprite(l).px]
      }
    }
  }
}
await Bun.write(process.argv[2] ?? 'dump.json', JSON.stringify(out))
