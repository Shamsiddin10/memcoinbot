"""
Backtesting moduli — bot strategiyasini simulyatsiya qilingan memecoin narxlari bilan sinash.

Ishga tushirish:
    python backtest.py --capital 40 --goal 2400 --days 7 --tokens 50

Bu modul haqiqiy API ga murojaat qilmaydi, o'rniga memecoinlarga xos
narx harakatlarini simulyatsiya qiladi (pump, dump, rug-pull, organik o'sish).
"""
import argparse
import json
import math
import os
import random
import sys
import time
from dataclasses import dataclass, field
from typing import Optional

# ---------- SOZLAMALAR (bot_fixed.py dan import) ----------
CASH_FRACTION = 0.50
MAX_POSITIONS = 2
STOP_LOSS = 0.18
TRAIL_STOP = 0.25
TAKE_PROFIT = 3.0
MIN_BUY_USD = 1.5
SLIPPAGE_BPS = 100
MAX_HOLD_SEC = 3600
LOOP_SEC = 10


# ---------- NARX SIMULYATSIYASI ----------
@dataclass
class SimToken:
    """Simulyatsiya qilingan memecoin."""
    symbol: str
    mint: str
    initial_price: float
    pattern: str  # "pump_dump", "slow_rug", "moon", "sideways", "organic_up", "organic_down"
    liquidity: float = 100_000
    dev_pct: float = 3.0
    created_at: float = 0.0
    prices: list = field(default_factory=list)

    def generate_prices(self, duration_sec: int, interval_sec: int = 10):
        """Narx tarixini generatsiya qilish."""
        steps = duration_sec // interval_sec
        p = self.initial_price
        self.prices = [p]

        if self.pattern == "pump_dump":
            # Tez ko'tariladi (2-5x), keyin tez tushadi
            peak_step = random.randint(steps // 10, steps // 4)
            peak_mult = random.uniform(2.0, 8.0)
            for i in range(1, steps):
                if i < peak_step:
                    # Pump faza
                    growth = (peak_mult - 1) / peak_step
                    p *= (1 + growth + random.gauss(0, 0.02))
                elif i < peak_step + steps // 8:
                    # Dump faza
                    p *= (1 - random.uniform(0.03, 0.08))
                else:
                    # Pastda yurish
                    p *= (1 + random.gauss(-0.001, 0.01))
                self.prices.append(max(p, self.initial_price * 0.01))

        elif self.pattern == "slow_rug":
            # Sekin ko'tariladi, keyin to'satdan 0 ga tushadi
            rug_step = random.randint(steps // 3, steps * 2 // 3)
            for i in range(1, steps):
                if i < rug_step:
                    p *= (1 + random.gauss(0.003, 0.015))
                else:
                    p *= 0.5 if i == rug_step else (1 + random.gauss(-0.01, 0.005))
                self.prices.append(max(p, self.initial_price * 0.001))

        elif self.pattern == "moon":
            # Doimiy ko'tarilish (noyob, lekin bo'ladi)
            for i in range(1, steps):
                p *= (1 + random.gauss(0.005, 0.02))
                self.prices.append(max(p, self.initial_price * 0.5))

        elif self.pattern == "sideways":
            # Deyarli o'zgarmaydi
            for i in range(1, steps):
                p *= (1 + random.gauss(0, 0.008))
                self.prices.append(max(p, self.initial_price * 0.3))

        elif self.pattern == "organic_up":
            # Sekin ko'tarilish, ba'zan tushish
            for i in range(1, steps):
                if random.random() < 0.1:  # 10% dump ehtimoli
                    p *= (1 - random.uniform(0.02, 0.06))
                else:
                    p *= (1 + random.gauss(0.002, 0.012))
                self.prices.append(max(p, self.initial_price * 0.3))

        elif self.pattern == "organic_down":
            # Sekin tushish
            for i in range(1, steps):
                p *= (1 + random.gauss(-0.002, 0.012))
                self.prices.append(max(p, self.initial_price * 0.01))

    def price_at(self, step: int) -> Optional[float]:
        if 0 <= step < len(self.prices):
            return self.prices[step]
        return None


def generate_market(num_tokens: int, duration_sec: int) -> list[SimToken]:
    """Simulyatsiya bozorini yaratish."""
    patterns = ["pump_dump", "slow_rug", "moon", "sideways", "organic_up", "organic_down"]
    # Haqiqiy bozorga yaqinroq taqsimot
    weights = [30, 15, 5, 25, 15, 10]  # pump_dump ko'p, moon kam

    tokens = []
    for i in range(num_tokens):
        pattern = random.choices(patterns, weights=weights, k=1)[0]
        tok = SimToken(
            symbol=f"MEME{i+1:03d}",
            mint=f"sim_mint_{i:04d}",
            initial_price=random.uniform(0.000001, 0.01),
            pattern=pattern,
            liquidity=random.uniform(50_000, 500_000),
            dev_pct=random.uniform(0.5, 8.0),
            created_at=random.uniform(0, duration_sec * 0.3),
        )
        tok.generate_prices(duration_sec)
        tokens.append(tok)
    return tokens


# ---------- BACKTEST ENGINE ----------
@dataclass
class BacktestPosition:
    mint: str
    symbol: str
    entry: float
    peak: float
    last: float
    cost: float
    units: float
    bought_at_step: int
    miss: int = 0


@dataclass
class TradeRecord:
    symbol: str
    side: str  # "buy" or "sell"
    price: float
    usd: float
    step: int
    reason: str = ""
    pnl: float = 0.0


class Backtester:
    def __init__(self, capital: float, goal: float, tokens: list[SimToken],
                 duration_sec: int, interval_sec: int = 10):
        self.initial_capital = capital
        self.cash = capital
        self.goal = goal
        self.tokens = tokens
        self.duration_sec = duration_sec
        self.interval_sec = interval_sec
        self.total_steps = duration_sec // interval_sec
        self.positions: dict[str, BacktestPosition] = {}
        self.trades: list[TradeRecord] = []
        self.equity_history: list[float] = []
        self.max_equity = capital
        self.min_equity = capital

        # Statistika
        self.wins = 0
        self.losses = 0
        self.total_pnl = 0.0

    def _available_tokens(self, step: int) -> list[SimToken]:
        """Hozirgi stepda mavjud tokenlar (trending simulyatsiyasi)."""
        available = []
        for tok in self.tokens:
            if tok.mint in self.positions:
                continue
            # Token yaratilganidan keyin 300s dan keyin ko'rinadi
            token_age = step * self.interval_sec - tok.created_at
            if token_age < 300:
                continue
            price = tok.price_at(step)
            if price and price > 0:
                available.append(tok)
        # Faqat eng yuqori momentum tokenlarni ko'rsatish (trending simulyatsiyasi)
        # Momentum = oxirgi 6 step dagi o'zgarish
        def momentum(tok):
            cur = tok.price_at(step)
            prev = tok.price_at(max(0, step - 6))
            if cur and prev and prev > 0:
                return cur / prev
            return 1.0
        available.sort(key=momentum, reverse=True)
        return available[:10]  # top 10

    def _slippage_buy(self, price: float) -> float:
        return price * (1 + SLIPPAGE_BPS / 20000)

    def _slippage_sell(self, price: float) -> float:
        return price * (1 - SLIPPAGE_BPS / 20000)

    def run(self) -> dict:
        """Backtestni ishga tushirish."""
        print(f"\n{'='*60}")
        print(f"📊 BACKTEST BOSHLANMOQDA")
        print(f"   Kapital: ${self.initial_capital:.2f}")
        print(f"   Maqsad: ${self.goal:.2f}")
        print(f"   Tokenlar: {len(self.tokens)}")
        print(f"   Davomiylik: {self.duration_sec / 3600:.1f} soat")
        print(f"   Interval: {self.interval_sec}s ({self.total_steps} qadam)")
        print(f"{'='*60}\n")

        goal_reached = False
        final_step = self.total_steps

        for step in range(self.total_steps):
            # 1) Pozitsiyalarni yangilash va chiqish qoidalari
            for mint in list(self.positions):
                pos = self.positions[mint]
                tok = next((t for t in self.tokens if t.mint == mint), None)
                if not tok:
                    continue

                cur = tok.price_at(step)
                reason = None

                if cur and cur > 0:
                    pos.miss = 0
                    pos.last = cur
                    pos.peak = max(pos.peak, cur)

                    if cur <= pos.entry * (1 - STOP_LOSS):
                        reason = "stop-loss"
                    elif cur <= pos.peak * (1 - TRAIL_STOP) and pos.peak > pos.entry:
                        reason = "trail-stop"
                    elif cur >= pos.entry * TAKE_PROFIT:
                        reason = "take-profit"
                else:
                    pos.miss += 1
                    if pos.miss >= 12:
                        reason = "no-price"
                        cur = pos.last

                # Vaqt chegarasi
                if not reason:
                    hold_time = (step - pos.bought_at_step) * self.interval_sec
                    if hold_time >= MAX_HOLD_SEC:
                        reason = "max-hold"
                        cur = cur or pos.last

                if reason and cur:
                    sell_price = self._slippage_sell(cur)
                    revenue = pos.units * sell_price
                    pnl = revenue - pos.cost
                    self.cash += revenue
                    self.total_pnl += pnl

                    if pnl >= 0:
                        self.wins += 1
                    else:
                        self.losses += 1

                    self.trades.append(TradeRecord(
                        symbol=pos.symbol, side="sell", price=cur,
                        usd=revenue, step=step, reason=reason, pnl=pnl
                    ))

                    pnl_pct = (revenue / pos.cost - 1) * 100 if pos.cost > 0 else 0
                    emoji = "🟢" if pnl >= 0 else "🔴"
                    if step % 100 == 0 or abs(pnl_pct) > 50:
                        print(f"  {emoji} SELL {pos.symbol} {reason}: ${revenue:.2f} "
                              f"(PnL: ${pnl:+.2f}, {pnl_pct:+.1f}%)")

                    del self.positions[mint]

            # 2) Equity hisoblash
            equity = self.cash + sum(
                pos.units * (next((t for t in self.tokens if t.mint == mint), None)
                             .price_at(step) or pos.last)
                for mint, pos in self.positions.items()
            )
            self.equity_history.append(equity)
            self.max_equity = max(self.max_equity, equity)
            self.min_equity = min(self.min_equity, equity)

            # 3) Maqsad tekshiruvi
            if equity >= self.goal:
                # Hamma pozitsiyalarni sotish
                for mint in list(self.positions):
                    pos = self.positions[mint]
                    tok = next((t for t in self.tokens if t.mint == mint), None)
                    cur = tok.price_at(step) if tok else pos.last
                    if cur:
                        revenue = pos.units * self._slippage_sell(cur)
                        pnl = revenue - pos.cost
                        self.cash += revenue
                        self.total_pnl += pnl
                        if pnl >= 0:
                            self.wins += 1
                        else:
                            self.losses += 1
                        self.trades.append(TradeRecord(
                            symbol=pos.symbol, side="sell", price=cur,
                            usd=revenue, step=step, reason="goal", pnl=pnl
                        ))
                    del self.positions[mint]

                goal_reached = True
                final_step = step
                print(f"\n  🎯 MAQSAD ${self.goal:.2f} ga yetildi! (step {step})")
                break

            # 4) Yangi xarid
            if len(self.positions) < MAX_POSITIONS:
                usd = self.cash * CASH_FRACTION
                if usd >= MIN_BUY_USD:
                    available = self._available_tokens(step)
                    for tok in available:
                        if len(self.positions) >= MAX_POSITIONS:
                            break
                        price = tok.price_at(step)
                        if not price or price <= 0:
                            continue

                        buy_price = self._slippage_buy(price)
                        actual_usd = min(usd, self.cash * CASH_FRACTION)
                        if actual_usd < MIN_BUY_USD:
                            break

                        units = actual_usd / buy_price
                        self.cash -= actual_usd

                        self.positions[tok.mint] = BacktestPosition(
                            mint=tok.mint,
                            symbol=tok.symbol,
                            entry=buy_price,
                            peak=buy_price,
                            last=buy_price,
                            cost=actual_usd,
                            units=units,
                            bought_at_step=step,
                        )

                        self.trades.append(TradeRecord(
                            symbol=tok.symbol, side="buy", price=price,
                            usd=actual_usd, step=step
                        ))

                        if step % 100 == 0:
                            print(f"  🔵 BUY {tok.symbol} ${actual_usd:.2f} @ {price:.8f}")
                        break  # bitta xarid per step

            # Progress
            if step % (self.total_steps // 10) == 0 and step > 0:
                pct = step / self.total_steps * 100
                print(f"  ... {pct:.0f}% | equity: ${equity:.2f} | "
                      f"trades: {len(self.trades)} | open: {len(self.positions)}")

        # Qolgan pozitsiyalarni yopish (oxirgi narxda)
        for mint in list(self.positions):
            pos = self.positions[mint]
            tok = next((t for t in self.tokens if t.mint == mint), None)
            last_step = min(final_step, self.total_steps - 1)
            cur = tok.price_at(last_step) if tok else pos.last
            if cur:
                revenue = pos.units * self._slippage_sell(cur)
                pnl = revenue - pos.cost
                self.cash += revenue
                self.total_pnl += pnl
                if pnl >= 0:
                    self.wins += 1
                else:
                    self.losses += 1
                self.trades.append(TradeRecord(
                    symbol=pos.symbol, side="sell", price=cur,
                    usd=revenue, step=final_step, reason="close", pnl=pnl
                ))
            del self.positions[mint]

        return self._results(goal_reached, final_step)

    def _results(self, goal_reached: bool, final_step: int) -> dict:
        """Natijalarni hisoblash."""
        final_equity = self.cash
        total_return = (final_equity / self.initial_capital - 1) * 100
        buy_trades = [t for t in self.trades if t.side == "buy"]
        sell_trades = [t for t in self.trades if t.side == "sell"]
        total_trades = len(sell_trades)
        win_rate = (self.wins / total_trades * 100) if total_trades else 0

        # Drawdown hisoblash
        max_dd = 0
        peak_eq = self.initial_capital
        for eq in self.equity_history:
            peak_eq = max(peak_eq, eq)
            dd = (peak_eq - eq) / peak_eq * 100 if peak_eq > 0 else 0
            max_dd = max(max_dd, dd)

        # Eng yaxshi va eng yomon savdolar
        pnls = [t.pnl for t in sell_trades]
        best_pnl = max(pnls) if pnls else 0
        worst_pnl = min(pnls) if pnls else 0
        avg_pnl = sum(pnls) / len(pnls) if pnls else 0

        # Pattern bo'yicha natijalar
        pattern_stats = {}
        for tok in self.tokens:
            sells = [t for t in sell_trades if t.symbol == tok.symbol]
            if sells:
                total = sum(t.pnl for t in sells)
                pattern_stats.setdefault(tok.pattern, {"count": 0, "pnl": 0})
                pattern_stats[tok.pattern]["count"] += len(sells)
                pattern_stats[tok.pattern]["pnl"] += total

        elapsed_hours = final_step * self.interval_sec / 3600

        results = {
            "goal_reached": goal_reached,
            "initial_capital": self.initial_capital,
            "final_equity": final_equity,
            "total_return_pct": total_return,
            "total_pnl": self.total_pnl,
            "total_trades": total_trades,
            "buys": len(buy_trades),
            "sells": len(sell_trades),
            "wins": self.wins,
            "losses": self.losses,
            "win_rate": win_rate,
            "best_trade": best_pnl,
            "worst_trade": worst_pnl,
            "avg_trade": avg_pnl,
            "max_drawdown_pct": max_dd,
            "max_equity": self.max_equity,
            "min_equity": self.min_equity,
            "elapsed_hours": elapsed_hours,
            "pattern_stats": pattern_stats,
            "equity_history_sampled": self.equity_history[::max(1, len(self.equity_history) // 100)],
        }
        return results


def print_results(r: dict):
    """Natijalarni chiroyli formatda chiqarish."""
    print(f"\n{'='*60}")
    print(f"📊 BACKTEST NATIJALARI")
    print(f"{'='*60}")

    emoji = "🎯" if r["goal_reached"] else "❌"
    print(f"\n  {emoji} Maqsad: {'YETILDI' if r['goal_reached'] else 'YETILMADI'}")
    print(f"  💰 Boshlang'ich: ${r['initial_capital']:.2f}")
    print(f"  💰 Yakuniy:      ${r['final_equity']:.2f}")
    print(f"  📈 Daromad:      {r['total_return_pct']:+.1f}% (${r['total_pnl']:+.2f})")
    print(f"  ⏱️  Vaqt:         {r['elapsed_hours']:.1f} soat")

    print(f"\n  📊 SAVDOLAR:")
    print(f"     Jami:         {r['total_trades']}")
    print(f"     Yutish:       {r['wins']} ({r['win_rate']:.0f}%)")
    print(f"     Yutqazish:    {r['losses']}")
    print(f"     Eng yaxshi:   ${r['best_trade']:+.2f}")
    print(f"     Eng yomon:    ${r['worst_trade']:+.2f}")
    print(f"     O'rtacha:     ${r['avg_trade']:+.2f}")

    print(f"\n  📉 XAVF:")
    print(f"     Max drawdown: {r['max_drawdown_pct']:.1f}%")
    print(f"     Max equity:   ${r['max_equity']:.2f}")
    print(f"     Min equity:   ${r['min_equity']:.2f}")

    if r.get("pattern_stats"):
        print(f"\n  🎯 PATTERN BO'YICHA:")
        for pattern, stats in sorted(r["pattern_stats"].items(), key=lambda x: x[1]["pnl"], reverse=True):
            emoji = "🟢" if stats["pnl"] >= 0 else "🔴"
            print(f"     {emoji} {pattern:15s}: {stats['count']:3d} savdo, PnL: ${stats['pnl']:+.2f}")

    # Equity grafigi (ASCII)
    eq = r.get("equity_history_sampled", [])
    if len(eq) > 10:
        print(f"\n  📈 EQUITY GRAFIGI:")
        max_eq = max(eq) if eq else 1
        min_eq = min(eq) if eq else 0
        rng = max_eq - min_eq if max_eq > min_eq else 1
        height = 12
        width = min(60, len(eq))
        # Resample
        step = max(1, len(eq) // width)
        sampled = eq[::step][:width]
        for row in range(height, -1, -1):
            threshold = min_eq + rng * row / height
            line = "     "
            if row == height:
                line += f"${max_eq:>8.1f} │"
            elif row == 0:
                line += f"${min_eq:>8.1f} │"
            else:
                line += f"          │"
            for val in sampled:
                if val >= threshold:
                    line += "█"
                else:
                    line += " "
            print(line)
        print(f"               └{'─' * len(sampled)}")
        print(f"                {'Boshi':^{len(sampled)//2}}{'Oxiri':^{len(sampled)//2}}")

    print(f"\n{'='*60}\n")


def run_multiple(n_runs: int, capital: float, goal: float,
                 num_tokens: int, days: float) -> list[dict]:
    """Bir nechta backtest o'tkazish (Monte Carlo)."""
    duration_sec = int(days * 86400)
    all_results = []

    print(f"\n🔄 {n_runs} ta backtest o'tkazilmoqda...\n")

    for i in range(n_runs):
        random.seed(i * 42 + 7)  # takrorlanadigan natijalar
        tokens = generate_market(num_tokens, duration_sec)
        bt = Backtester(capital, goal, tokens, duration_sec)
        r = bt.run()
        all_results.append(r)
        print(f"  Run {i+1}/{n_runs}: {'🎯' if r['goal_reached'] else '❌'} "
              f"${r['final_equity']:.2f} ({r['total_return_pct']:+.1f}%) "
              f"WR: {r['win_rate']:.0f}% DD: {r['max_drawdown_pct']:.1f}%")

    # Umumiy statistika
    print(f"\n{'='*60}")
    print(f"📊 {n_runs} TA BACKTEST UMUMIY NATIJALAR")
    print(f"{'='*60}")

    goals = sum(1 for r in all_results if r["goal_reached"])
    returns = [r["total_return_pct"] for r in all_results]
    equities = [r["final_equity"] for r in all_results]
    win_rates = [r["win_rate"] for r in all_results]
    drawdowns = [r["max_drawdown_pct"] for r in all_results]

    print(f"  Maqsadga yetish: {goals}/{n_runs} ({goals/n_runs*100:.0f}%)")
    print(f"  O'rtacha daromad: {sum(returns)/len(returns):+.1f}%")
    print(f"  Eng yaxshi: {max(returns):+.1f}% (${max(equities):.2f})")
    print(f"  Eng yomon: {min(returns):+.1f}% (${min(equities):.2f})")
    print(f"  O'rtacha WR: {sum(win_rates)/len(win_rates):.0f}%")
    print(f"  O'rtacha DD: {sum(drawdowns)/len(drawdowns):.1f}%")
    print(f"  Median equity: ${sorted(equities)[len(equities)//2]:.2f}")
    print(f"{'='*60}\n")

    return all_results


def main():
    ap = argparse.ArgumentParser(description="Jupiter memecoin bot — Backtesting")
    ap.add_argument("--capital", type=float, default=40, help="Boshlang'ich kapital USD")
    ap.add_argument("--goal", type=float, default=2400, help="Maqsad USD")
    ap.add_argument("--days", type=float, default=7, help="Simulyatsiya davomiyligi (kun)")
    ap.add_argument("--tokens", type=int, default=50, help="Simulyatsiya tokenlar soni")
    ap.add_argument("--runs", type=int, default=1, help="Nechta backtest o'tkazish (Monte Carlo)")
    ap.add_argument("--seed", type=int, default=42, help="Random seed (takrorlanadigan natijalar)")
    a = ap.parse_args()

    random.seed(a.seed)

    if a.runs > 1:
        results = run_multiple(a.runs, a.capital, a.goal, a.tokens, a.days)
    else:
        duration_sec = int(a.days * 86400)
        tokens = generate_market(a.tokens, duration_sec)
        bt = Backtester(a.capital, a.goal, tokens, duration_sec)
        r = bt.run()
        print_results(r)

        # Natijalarni JSON ga saqlash
        out_file = "backtest_results.json"
        with open(out_file, "w") as f:
            json.dump(r, f, indent=2, default=str)
        print(f"  Natijalar {out_file} ga saqlandi.\n")


if __name__ == "__main__":
    main()
