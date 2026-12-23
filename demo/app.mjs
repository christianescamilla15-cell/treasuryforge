import { Race } from './engine.mjs';
import { firstBroken, sealAll } from './seal.mjs';
import { TEXTS } from './texts.mjs';

const PACE = 80;            // ms between one price and the next
const AT_LEAST = 8;         // prices to see after a restart, even if the brake comes back sooner
const LINES = 8;            // how much of the log is on the page
const TOP = 10500;          // the chart's ceiling, in dollars
const NARROWEST = 60;       // prices across the chart before it starts to squeeze
const ROOM = 1.3;           // how much wider than the data the chart is: the seal goes there
const PATIENCE = 10_000;    // ms to wait for the market before saying it isn't coming

const asked = new URLSearchParams(location.search).get('lang');
const language = Object.hasOwn(TEXTS, asked) ? asked : navigator.language.startsWith('es') ? 'es' : 'en';
const T = TEXTS[language];
const $ = (selector, within = document) => within.querySelector(selector);
const say = (key, gaps = {}) => T[key].replace(/\{(\w+)\}/g, (_, gap) => gaps[gap]);
const money = (n, digits = 0) => `$${n.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
const instantly = matchMedia('(prefers-reduced-motion: reduce)');

function node(tag, text = '', className = '') {
  const n = document.createElement(tag);
  n.textContent = text;
  if (className) n.className = className;
  return n;
}

function translate() {
  document.documentElement.lang = language;
  document.title = `Wax · ${T.title}`;
  $('meta[name="description"]').content = T.description;
  for (const n of document.querySelectorAll('[data-t]')) n.textContent = T[n.dataset.t];
  const other = language === 'es' ? 'en' : 'es';
  Object.assign($('#language'), { textContent: T.other_language, href: `?lang=${other}`, hreflang: other, lang: other });
}

translate();
const market = await fetch('market.json', { signal: AbortSignal.timeout?.(PATIENCE) }).then((answer) => answer.json()).catch((error) => {
  $('#failed').hidden = false;
  throw error;
});

// --------------------------------------------------------------------------------------------------- the two copies

/** What each copy looked like after every price. */
let race;
let past;

function step() {
  race.step();
  remember();
}

function remember() {
  const price = market.prices[race.ts];
  for (const name of ['forgetful', 'wax']) {
    const { wallet, policy } = race[name];
    past[name].push({ cash: wallet.cash, total: wallet.equity(price), floor: policy.startingEquity && policy.floor });
  }
}

const y = (dollars) => (100 - (dollars / TOP) * 100).toFixed(2);

function draw(name) {
  const card = document.getElementById(name);
  const { wallet, policy } = race[name];
  const points = past[name];
  const x = (i) => ((i / Math.max(NARROWEST, points.length * ROOM)) * 100).toFixed(2);
  const along = (key) => points.map((p, i) => `${x(i)} ${y(p[key])}`).join('L');
  const area = (key) => `M0 100L${along(key)}L${x(points.length - 1)} 100Z`;
  const floors = points.map(({ floor }, i) => {          // one stroke for as long as it doesn't move
    if (floor === null) return '';
    return `${floor === points[i - 1]?.floor ? '' : `M${x(i)} ${y(floor)}`}H${x(i + 1)}`;
  }).join('');
  const paths = {
    grid: `M0 ${y(5000)}H100M0 ${y(10000)}H100`, tokens: area('total'), cash: area('cash'), top: `M${along('total')}`,
    cuts: race.restarts.map((ts) => `M${x(ts + 0.5)} 0V100`).join(''), floor: floors,
  };
  for (const [part, d] of Object.entries(paths)) $(`.${part}`, $('svg', card)).setAttribute('d', d);

  const numbers = { cash: wallet.cash, tokens: points.at(-1).total - wallet.cash, floor: points.at(-1).floor };
  for (const [key, n] of Object.entries(numbers)) $(`[data-n="${key}"]`, card).textContent = n === null ? '—' : money(n);
  $('[data-n="floor"]', card).classList.toggle('moved', numbers.floor !== points.find((p) => p.floor !== null)?.floor);
  const seal = $('.seal', card);
  seal.classList.toggle('off', !policy.tripped);
  seal.setAttribute('aria-label', T[policy.tripped ? 'brake_on' : 'brake_off']);
}

function report(running) {
  const n = race.restarts.length;
  const cash = { forgetful: money(race.forgetful.wallet.cash), wax: money(race.wax.wallet.cash) };
  const key = race.over ? 'status_end' : running ? 'status_running' : n === 0 ? 'status_start' : 'status_spent';
  const text = say(key, {
    n, ...cash, cash: cash.wax, price: money(market.prices[race.ts], 2),
    spent: money(race.wax.wallet.cash - race.forgetful.wallet.cash),
  });
  if ($('#status').textContent !== text) $('#status').textContent = text;       // a screen reader hears it once
  $('#again').hidden = n === 0;
  if (race.over && document.activeElement === $('#restart')) $('#again').focus({ preventScroll: true });
  $('#restart').hidden = $('#reload').hidden = race.over;
}

// -------------------------------------------------------------------------------------------------------- the clock

let clock;
let seen = 0;               // prices since the last restart

const settled = () => race.over || (race.forgetful.policy.tripped && seen >= AT_LEAST);

function run() {
  clearTimeout(clock);
  do {
    step();
    seen += 1;
  } while (instantly.matches && !settled());
  go();
}

/** Shows where things stand and, if the forgetful one hasn't braked again, keeps the market moving. */
function go() {
  show();
  if (!settled()) clock = setTimeout(run, PACE);
}

function show() {
  save();
  draw('forgetful');
  draw('wax');
  report(!settled());
  if (settled()) showLog();
}

function restart() {
  if (seen === 0) return;   // nothing has happened since the last one
  race.restart();
  seen = 0;
  run();
}

/** From the start up to the first brake, at once: that part is not the visitor's doing. */
function begin(restarts = [], until = 0) {
  race = new Race(market);
  past = { forgetful: [], wax: [] };
  do {
    step();
    if (restarts.includes(race.ts)) race.restart();
  } while (!race.over && (race.ts < until || (restarts.length === 0 && !race.wax.policy.tripped)));
  seen = race.ts - (restarts.at(-1) ?? 0);
}

// ------------------------------------------------------------- reloading the page is a restart; changing language isn't

const wasReloaded = performance.getEntriesByType('navigation')[0]?.type === 'reload';

function save() {
  try {
    sessionStorage.setItem('wax', JSON.stringify({ restarts: race.restarts, until: race.ts }));
  } catch { /* with storage blocked, the page simply starts over */ }
}

function saved() {
  try {
    return JSON.parse(sessionStorage.getItem('wax'));
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------------------------------------------------- the log

let shown;                  // the log on the page, with its seals
let checks = 0;

async function showLog() {
  const { log: live } = race.wax;
  const log = [...live];
  const seals = await sealAll(log);
  if (live !== race.wax.log || log.length !== live.length) return;     // the market moved on; its next stop shows the new log
  shown = { log, seals };
  const from = Math.max(0, log.length - LINES);
  $('#lines').replaceChildren(...log.slice(from).map((record, i) => {
    const row = node('li');
    const price = Object.assign(node('input'), { type: 'text', inputMode: 'decimal', value: record.price, size: 7 });
    price.setAttribute('aria-label', say('price_at', { n: record.ts }));
    price.addEventListener('input', check);
    row.dataset.line = from + i;
    const ruling = T[record.reason.replace('DENY:', '').split(' ')[0]];
    const cell = node('span', '$', 'price');
    cell.append(price);
    row.append(node('i'), node('span', say('step', { n: record.ts }), 'step'), cell,
      node('span', `${say(record.side, { n: record.amount })}, ${ruling}`, 'ruling'), node('code', seals[from + i].slice(0, 8)));
    return row;
  }));
  await check();
}

async function check() {
  checks += 1;
  const mine = checks;
  const { log, seals } = shown;
  const typed = log.map((record) => ({ ...record }));
  for (const row of $('#lines').children) typed[row.dataset.line].price = Number($('input', row).value);
  const broken = await firstBroken(typed, seals);
  if (mine !== checks) return;                          // the visitor typed again: that one answers
  for (const row of $('#lines').children) {
    row.className = broken === -1 || row.dataset.line < broken ? '' : Number(row.dataset.line) === broken ? 'broken' : 'doubted';
  }
  $('#verdict').textContent = broken === -1 ? say('seals_ok', { n: seals.length }) : say('seals_broken', { n: typed[broken].ts });
}

// -------------------------------------------------------------------------------------------------------------------

$('#restart').addEventListener('click', restart);
$('#again').addEventListener('click', () => {
  clearTimeout(clock);
  begin();
  show();
  $('#restart').focus({ preventScroll: true });
});

for (const section of document.querySelectorAll('.play, .log')) section.hidden = false;
const before = saved();
begin(before?.restarts, before?.until);
if (before && wasReloaded && !race.over) restart();
else go();
