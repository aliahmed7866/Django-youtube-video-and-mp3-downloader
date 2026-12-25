// Runs inside the selected anonymous player frame. Normal Fetch/CORS rules apply.
const [operation, id, options, done] = arguments;
const transfers = window.__mediaHubTransfers ||= new Map();
const timeout = async (promise, controller) => {
  let timer;
  try {
    return await Promise.race([promise, new Promise((_, reject) => {
      timer = setTimeout(() => { controller.abort(); reject(new Error('timeout')); }, 18000);
    })]);
  } finally { clearTimeout(timer); }
};
(async () => {
  if (operation === 'close_all') {
    for (const transfer of transfers.values()) transfer.controller.abort();
    transfers.clear(); return {};
  }
  if (operation === 'open') {
    const controller = new AbortController();
    try {
      const response = await timeout(fetch(options.url, {
        method: options.method, headers: options.headers, credentials: 'same-origin',
        mode: 'cors', signal: controller.signal
      }), controller);
      if (response.type === 'opaque' || response.type === 'opaqueredirect') throw new Error('unreadable response');
      transfers.set(id, {controller, reader: response.body?.getReader(), pending: new Uint8Array(0)});
      return {status: response.status, url: response.url, headers: Object.fromEntries(response.headers)};
    } catch (error) { controller.abort(); throw error; }
  }
  const transfer = transfers.get(id);
  if (!transfer) throw new Error('player session changed');
  if (operation === 'close') {
    transfer.controller.abort(); transfers.delete(id); return {};
  }
  if (operation !== 'read') throw new Error('unknown operation');
  // Batch small network packets into one bounded WebDriver response. Keep a
  // single timeout for the entire read, including slow or stalled streams.
  const buffer = new Uint8Array(options.maxBytes);
  const collect = async () => {
    let length = 0;
    const start = performance.now();
    while (length < buffer.length && (transfer.pending.length || transfer.reader)) {
      if (!transfer.pending.length) {
        const result = await transfer.reader.read();
        if (result.done) { transfer.reader = null; break; }
        transfer.pending = result.value;
      }
      const piece = transfer.pending.subarray(0, buffer.length - length);
      buffer.set(piece, length);
      length += piece.length;
      transfer.pending = transfer.pending.subarray(piece.length);
      if (length && performance.now() - start >= 50) break;
    }
    return buffer.subarray(0, length);
  };
  const chunk = await timeout(collect(), transfer.controller);
  const finished = !transfer.reader && !transfer.pending.length;
  if (typeof chunk.toBase64 === 'function') return {data: chunk.toBase64(), done: finished};
  let binary = '';
  for (let start = 0; start < chunk.length; start += 8192) {
    binary += String.fromCharCode(...chunk.subarray(start, start + 8192));
  }
  return {data: btoa(binary), done: finished};
})().then(done).catch(error => done({error: error.name === 'AbortError' || error.message === 'timeout'
  ? 'request timed out' : 'The browser could not read this media response (network, CORS or player session).'}));
