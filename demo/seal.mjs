// The log's chain, as treasuryforge/audit.py writes it: each seal is the HMAC-SHA256 of the previous seal plus the line.

const encoder = new TextEncoder();
// Public on purpose, so your browser can check the chain. In the real system the strategy never sees the key.
const key = crypto.subtle.importKey('raw', encoder.encode('wax-demo'), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);

const float = (x) => (Number.isInteger(x) ? x.toFixed(1) : String(x));       // the way Python writes a float

/** The exact text that gets sealed: json.dumps with sorted keys and no spaces. */
const line = ({ ts, price, side, amount, reason }) =>
  `{"allowed":${reason === 'ALLOW'},"intent":{"base_amount":${float(amount)},"side":"${side}","symbol":"TOKEN"},`
  + `"price":${float(price)},"reason":${JSON.stringify(reason)},"ts":${ts}}`;

/** One seal per line of the log. */
export async function sealAll(log) {
  const seals = [];
  for (const record of log) {
    const mac = await crypto.subtle.sign('HMAC', await key, encoder.encode((seals.at(-1) ?? '0'.repeat(64)) + line(record)));
    seals.push(Array.from(new Uint8Array(mac), (byte) => byte.toString(16).padStart(2, '0')).join(''));
  }
  return seals;
}

/** The first line that no longer matches its seal, or -1 if they all do. */
export async function firstBroken(log, seals) {
  return (await sealAll(log)).findIndex((seal, i) => seal !== seals[i]);
}
