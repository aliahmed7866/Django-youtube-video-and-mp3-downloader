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
  if (!transfer.pending.length && transfer.reader) {
    const result = await timeout(transfer.reader.read(), transfer.controller);
    if (result.done) transfer.reader = null;
    else transfer.pending = result.value;
  }
  const chunk = transfer.pending.subarray(0, 128 * 1024);
  transfer.pending = transfer.pending.subarray(chunk.length);
  let binary = '';
  for (let start = 0; start < chunk.length; start += 8192) {
    binary += String.fromCharCode(...chunk.subarray(start, start + 8192));
  }
  return {data: btoa(binary), done: !transfer.reader && !transfer.pending.length};
})().then(done).catch(error => done({error: error.name === 'AbortError' || error.message === 'timeout'
  ? 'request timed out' : 'The browser could not read this media response (network, CORS or player session).'}));
