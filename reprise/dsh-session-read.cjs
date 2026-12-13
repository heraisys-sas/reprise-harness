// Lecteur en lecture seule d'un journal de session DSH v4 (#335 lot 2).
// Usage : node dsh-session-read.cjs [--header] <fichier .jsonl|.jsonl.zstd>
// --header : décode la seule première trame et imprime la première ligne (en-tête).
// Sinon : imprime le JSONL décompressé. Trames zstd indépendantes ajoutées bout à bout
// (même boucle que harness-events.cjs) ; plafonds 32 Mio compressé, 64 Mio décompressé.
const fs = require('node:fs');
const zlib = require('node:zlib');
const args = process.argv.slice(2);
const headerOnly = args[0] === '--header';
const file = headerOnly ? args[1] : args[0];
const LIMIT = 64 * 1024 * 1024;
if (!file) throw Error('Missing file');
if (fs.statSync(file).size > 32 * 1024 * 1024) { process.stderr.write('session_too_large'); process.exit(3); }
const raw = fs.readFileSync(file);
let bytes = raw;
if (file.endsWith('.zstd') || file.endsWith('.zst')) {
  if (typeof zlib.zstdDecompressSync !== 'function') { process.stderr.write('zstd_unavailable'); process.exit(4); }
  let offset = 0, size = 0;
  const parts = [];
  while (offset < raw.length) {
    if (size >= LIMIT) { process.stderr.write('session_too_large'); process.exit(3); }
    const decoded = zlib.zstdDecompressSync(raw.subarray(offset), {maxOutputLength: LIMIT - size, info: true});
    const consumed = decoded.engine.bytesWritten;
    if (!Number.isSafeInteger(consumed) || consumed <= 0 || consumed > raw.length - offset)
      throw Error('Invalid compressed frame');
    if (decoded.buffer.length === 0) throw Error('Incomplete compressed frame');
    parts.push(decoded.buffer);
    size += decoded.buffer.length;
    offset += consumed;
    if (headerOnly && decoded.buffer.includes(10)) break;
  }
  bytes = Buffer.concat(parts, size);
}
if (bytes.length > LIMIT) { process.stderr.write('session_too_large'); process.exit(3); }
if (headerOnly) {
  const end = bytes.indexOf(10);
  process.stdout.write(bytes.subarray(0, end < 0 ? bytes.length : end));
} else {
  process.stdout.write(bytes);
}
