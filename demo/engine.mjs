// The engine, ported from treasuryforge/{agent,policy,executor,wallet,runner}.py so the page can run it without a server.
// Only the rules that can fire in this market are here: breaker, order cap, rate limit and solvency.
// tests/demo/test_demo.py plays random histories in both languages and demands the same decisions, balances and seals.

const round6 = (x) => Number(x.toFixed(6));

/** The strategy: buys well below its moving average, sells well above it. It forgets its prices on every restart. */
class Agent {
  #prices = [];

  constructor({ window, threshold, trade_base }) {
    Object.assign(this, { window, threshold, amount: trade_base });
  }

  decide(price, wallet) {
    this.#prices = [...this.#prices, price].slice(-this.window);
    if (this.#prices.length < this.window) return null;
    const average = this.#prices.reduce((sum, p) => sum + p, 0) / this.window;
    if (price <= average * (1 - this.threshold)) return { side: 'BUY', amount: this.amount };
    if (price >= average * (1 + this.threshold) && wallet.tokens > 0) {
      return { side: 'SELL', amount: Math.min(this.amount, wallet.tokens) };
    }
    return null;
  }
}

/** The rules between what the strategy proposes and the money. `tripped` is the brake. */
class Policy {
  startingEquity = null;
  tripped = false;
  recent = [];

  constructor(config) {
    this.config = config;
  }

  get floor() {
    return this.startingEquity * (1 - this.config.max_drawdown_pct);
  }

  /** The verdict, word for word what the Python engine writes in its log. */
  evaluate({ side, amount }, ts, price, wallet) {
    const { max_notional_per_tx: cap, max_tx_per_window: trades, window_steps: steps, fee_rate: fee } = this.config;
    const equity = wallet.equity(price);
    this.startingEquity ??= equity;
    if (this.tripped || equity < this.floor) {
      this.tripped = true;
      return `DENY:circuit_breaker equity=${equity.toFixed(2)} < floor=${this.floor.toFixed(2)}`;
    }
    const notional = amount * price;
    if (notional > cap) return `DENY:notional ${notional.toFixed(2)} > cap ${cap.toFixed(2)}`;
    this.recent = this.recent.filter((t) => t > ts - steps);
    if (this.recent.length >= trades) return `DENY:rate_limit ${trades}/${steps} steps`;
    const cost = notional * (1 + fee);
    if (side === 'BUY' && cost > wallet.cash + 1e-9) {
      return `DENY:insufficient_quote need=${cost.toFixed(2)} have=${wallet.cash.toFixed(2)}`;
    }
    return 'ALLOW';
  }

  snapshot() {
    return { startingEquity: this.startingEquity, tripped: this.tripped, recent: [...this.recent] };
  }
}

/** The money. It lives in the exchange, so no restart touches it. */
class Wallet {
  tokens = 0;

  constructor(cash) {
    this.cash = cash;
  }

  equity(price) {
    return this.cash + this.tokens * price;
  }

  /** Fills at a slightly worse price, plus the fee. Returns false, and moves nothing, if the cash is not enough. */
  fill({ side, amount }, price, { slippage_bps: bps, fee_rate: rate }) {
    const buys = side === 'BUY';
    const slip = bps / 10000;
    const paid = price * (buys ? 1 + slip : 1 - slip);
    const fee = round6(amount * paid * rate);
    const gross = amount * round6(paid);
    const cash = this.cash + (buys ? -(gross + fee) : gross - fee);
    if (cash < -1e-9) return false;
    this.cash = Math.max(cash, 0);
    this.tokens = Math.max(this.tokens + (buys ? amount : -amount), 0);
    return true;
  }
}

/** One process running the loop. `disk` is what survives it: the forgetful copy has none. */
export class Copy {
  log = [];
  pending = null;

  constructor(market, remembers) {
    Object.assign(this, { market, remembers, disk: null, wallet: new Wallet(market.cash) });
    this.start();
  }

  start() {
    this.agent = new Agent(this.market.agent);
    this.policy = new Policy(this.market.policy);
    Object.assign(this.policy, structuredClone(this.disk));
    this.pending = null;           // an order that was approved but not sent dies with the process
  }

  /** An order approved on one price fills at the next one: nobody trades on a price that is still forming. */
  step(ts) {
    const price = this.market.prices[ts];
    if (this.pending && this.wallet.fill(this.pending, price, { ...this.market.execution, ...this.market.policy })) {
      this.policy.recent.push(ts);
    }
    this.pending = null;
    const order = this.agent.decide(price, this.wallet);
    if (order) {
      const reason = this.policy.evaluate(order, ts, price, this.wallet);
      this.log.push({ ts, price, ...order, reason });
      if (reason === 'ALLOW') this.pending = order;
    }
    if (this.remembers) this.disk = this.policy.snapshot();
  }
}

/** Both copies on the same market, restarted at the same time. The page moves it one price at a time. */
export class Race {
  ts = -1;
  restarts = [];

  constructor(market) {
    this.market = market;
    this.forgetful = new Copy(market, false);
    this.wax = new Copy(market, true);
  }

  get over() {
    return this.ts >= this.market.prices.length - 1;
  }

  step() {
    this.ts += 1;
    this.forgetful.step(this.ts);
    this.wax.step(this.ts);
  }

  restart() {
    this.restarts.push(this.ts);
    this.forgetful.start();
    this.wax.start();
  }

  /** The same history again: `restarts` holds the last price seen before each restart. */
  static replay(market, restarts, until) {
    const race = new Race(market);
    while (race.ts < until) {
      race.step();
      if (restarts.includes(race.ts)) race.restart();
    }
    return race;
  }
}
