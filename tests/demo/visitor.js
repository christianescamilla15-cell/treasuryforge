// Runs inside the page (tests/demo/test_demo.py): clicks, types and returns what is on screen.
const one = (selector, within = document) => within.querySelector(selector);
const read = (selector, within) => one(selector, within).textContent;

async function until(ready) {
  for (let i = 0; i < 500 && !ready(); i += 1) await new Promise((go) => setTimeout(go, 20));
}

function onScreen() {
  const copies = ['forgetful', 'wax'].map((id) => {
    const card = document.getElementById(id);
    return [...['cash', 'tokens', 'floor'].map((n) => read(`[data-n="${n}"]`, card)), one('.seal', card).getAttribute('aria-label')];
  });
  return { copies, status: read('#status'), history: JSON.parse(sessionStorage.getItem('wax')) };
}

/** What the page looks like after opening it, and after each of `clicks` restarts. */
async function visitDemo(clicks) {
  await until(() => !one('#play').hidden || !one('#failed').hidden);
  const page = {
    language: document.documentElement.lang,
    texts: (await import('/texts.mjs')).TEXTS,
    translated: [...document.querySelectorAll('[data-t]')].map((n) => [n.dataset.t, n.textContent]),
    sections: [...document.querySelectorAll('main section, main > p')].filter((n) => n.checkVisibility()).map((n) => n.id || n.className),
  };
  if (one('#play').hidden) return page;
  page.stops = [onScreen()];
  for (let i = 0; i < clicks; i += 1) {
    one('#restart').click();
    page.stops.push(onScreen());
  }
  const { restarts } = page.stops.at(-1).history;
  await until(() => /\d/.test(read('#verdict')) && (restarts.length === 0 || Number(read('#lines li:last-child .step').match(/\d+/)[0]) > restarts.at(-1)));
  page.log = [...one('#lines').children].map((row) => [read('.step', row), one('input', row).value, read('.ruling', row), read('code', row)]);
  page.verdicts = [read('#verdict')];
  const price = one('#lines li:nth-child(3) input');
  const original = price.value;
  for (const typed of ['1234.5', original]) {
    const before = read('#verdict');
    price.value = typed;
    price.dispatchEvent(new Event('input'));
    await until(() => read('#verdict') !== before);
    page.verdicts.push(read('#verdict'), [...one('#lines').children].map((row) => row.className));
  }
  return page;
}

/** The same histories the Python engine plays, on the page's own engine. */
async function playInThePage(histories) {
  const [{ Race }, { sealAll }, market] = await Promise.all([
    import('/engine.mjs'), import('/seal.mjs'), fetch('/market.json').then((answer) => answer.json()),
  ]);
  return Promise.all(histories.map(({ restarts, until: last, prices }) => {
    const race = Race.replay({ ...market, prices }, restarts, last);
    return Promise.all([race.forgetful, race.wax].map(async ({ log, wallet, policy }) => ({
      decisions: log.length, seal: (await sealAll(log)).at(-1) ?? null, cash: wallet.cash, tokens: wallet.tokens,
      floor: policy.startingEquity && policy.floor, tripped: policy.tripped,
    })));
  }));
}
