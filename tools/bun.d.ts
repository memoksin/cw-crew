// Minimal globals for tools/dump.ts: no @types/bun or @types/node in the dev deps.
declare const Bun: { write(path: string, data: string): Promise<number> }
declare const process: { argv: string[] }
