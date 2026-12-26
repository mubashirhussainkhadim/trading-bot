import os
import pandas as pd
from datetime import datetime
from pathlib import Path
from trading_bot.config import settings

class ReportGenerator:
    """
    Generates professional trading performance reports from the bot's database.
    """
    def __init__(self, db):
        self.db = db
        self.reports_dir = settings.BASE_DIR / 'reports'
        os.makedirs(self.reports_dir, exist_ok=True)

    def generate_session_report(self) -> str:
        """
        Gathers trade history and generates an HTML performance report.
        Returns the path to the generated file.
        """
        trades = self.db.get_recent_trades(limit=1000)
        if not trades:
            return ""

        df = pd.DataFrame(trades)
        if 'pnl' in df.columns:
            df['pnl'] = pd.to_numeric(df['pnl'], errors='coerce').fillna(0.0)
        else:
            df['pnl'] = 0.0

        closed_trades = df[df['outcome'].isin(['WIN', 'LOSS'])].copy()
        
        if closed_trades.empty:
            return ""

        # Performance Metrics
        total_trades = len(closed_trades)
        wins = len(closed_trades[closed_trades['outcome'] == 'WIN'])
        losses = total_trades - wins
        win_rate = (wins / total_trades) * 100
        
        total_pnl = closed_trades['pnl'].sum()
        avg_trade = closed_trades['pnl'].mean()
        
        gross_profit = closed_trades[closed_trades['pnl'] > 0]['pnl'].sum()
        gross_loss = abs(closed_trades[closed_trades['pnl'] < 0]['pnl'].sum())
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else float('inf')

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_path = self.reports_dir / f"trading_report_{timestamp}.html"

        html_template = f"""
        <html>
        <head>
            <style>
                body {{ font-family: 'Inter', sans-serif; background-color: #0f172a; color: #f8fafc; padding: 40px; }}
                .container {{ max-width: 900px; margin: auto; background: #1e293b; padding: 30px; border-radius: 12px; box-shadow: 0 4px 20px rgba(0,0,0,0.3); }}
                h1 {{ color: #38bdf8; border-bottom: 2px solid #334155; padding-bottom: 10px; }}
                .stats-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px; margin-top: 20px; }}
                .stat-card {{ background: #334155; padding: 20px; border-radius: 8px; text-align: center; }}
                .stat-value {{ font-size: 24px; font-weight: bold; color: #10b981; }}
                .stat-label {{ font-size: 14px; color: #94a3b8; margin-top: 5px; }}
                table {{ width: 100%; border-collapse: collapse; margin-top: 30px; }}
                th, td {{ padding: 12px; text-align: left; border-bottom: 1px solid #334155; }}
                th {{ background-color: #334155; color: #38bdf8; }}
                .win {{ color: #10b981; }}
                .loss {{ color: #ef4444; }}
            </style>
        </head>
        <body>
            <div class="container">
                <h1>💹 Mubashir AI Trading Bot — Performance Report</h1>
                <p>Generated on: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}</p>
                
                <div class="stats-grid">
                    <div class="stat-card">
                        <div class="stat-value">{total_trades}</div>
                        <div class="stat-label">Total Trades</div>
                    </div>
                    <div class="stat-card">
                        <div class="stat-value" style="color: {'#10b981' if total_pnl > 0 else '#ef4444'}">${total_pnl:.2f}</div>
                        <div class="stat-label">Net Profit</div>
                    </div>
                    <div class="stat-card">
                        <div class="stat-value">{win_rate:.1f}%</div>
                        <div class="stat-label">Win Rate</div>
                    </div>
                </div>

                <h2>Strategy Breakdown</h2>
                <table>
                    <thead>
                        <tr>
                            <th>Strategy</th>
                            <th>Trades</th>
                            <th>Win Rate</th>
                            <th>PnL ($)</th>
                        </tr>
                    </thead>
                    <tbody>
                        {" ".join([
                            f"<tr><td>{strat}</td><td>{len(closed_trades[closed_trades['strategy'] == strat])}</td>"
                            f"<td>{(len(closed_trades[(closed_trades['strategy'] == strat) & (closed_trades['outcome'] == 'WIN')]) / len(closed_trades[closed_trades['strategy'] == strat]) * 100) if not closed_trades[closed_trades['strategy'] == strat].empty else 0:.1f}%</td>"
                            f"<td class='{'win' if closed_trades[closed_trades['strategy'] == strat]['pnl'].sum() > 0 else 'loss'}'>{closed_trades[closed_trades['strategy'] == strat]['pnl'].sum():.2f}</td></tr>"
                            for strat in closed_trades['strategy'].unique()
                        ])}
                    </tbody>
                </table>

                <h2>Recent Trades</h2>
                <table>
                    <thead>
                        <tr>
                            <th>Symbol</th>
                            <th>Side</th>
                            <th>Strategy</th>
                            <th>Outcome</th>
                            <th>PnL ($)</th>
                        </tr>
                    </thead>
                    <tbody>
                        {" ".join([f"<tr><td>{t['symbol']}</td><td>{t['side']}</td><td>{t['strategy']}</td><td class='{str(t['outcome']).lower()}'>{t['outcome']}</td><td class='{str(t['outcome']).lower()}'>{float(t.get('pnl') or 0):.2f}</td></tr>" for t in trades[:50]])}
                    </tbody>
                </table>
            </div>
        </body>
        </html>
        """
        
        with open(report_path, 'w') as f:
            f.write(html_template)
            
        return str(report_path)
