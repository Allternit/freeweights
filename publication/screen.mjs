// Read one untrusted pin from stdin. Only metadata and the pinned card are requested.
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { classify, cardProblem } from './index.mjs';

const pin = JSON.parse(readFileSync(0, 'utf8'));
if (!/^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}\/[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}$/.test(pin.id)
    || pin.id.includes('..') || !/^[0-9a-f]{40}$/.test(pin.sha)) throw new Error('Invalid pin');
async function read(path, max) {
  const r = await fetch('https://huggingface.co/' + path, {redirect:'error', signal:AbortSignal.timeout(15000)});
  if (!r.ok) throw new Error('Upstream unavailable');
  const chunks = [];
  let length = 0;
  for await (const chunk of r.body) {
    length += chunk.length;
    if (length > max) throw new Error('Response too large');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}
const raw = JSON.parse((await read('api/models/' + pin.id + '?blobs=true', 8*1024*1024)).toString());
const result = classify(raw, pin, Date.now());
let problem = typeof result === 'string' ? result : null;
if (!problem && createHash('sha256').update(result.hashes.join(',')).digest('hex') !== pin.fingerprint) problem = 'changed weights';
if (!problem && (result.id !== pin.id || result.task !== pin.task || result.license !== pin.license ||
    !(raw.downloads >= 1000 || raw.likes >= 200))) problem = 'changed metadata';
if (!problem) problem = cardProblem(await read(pin.id + '/raw/' + pin.sha + '/README.md', 131072));
console.log(JSON.stringify(problem));
