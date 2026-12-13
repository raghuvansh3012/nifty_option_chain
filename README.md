# NIFTY 50 Historical Option Chain & Quant Analysis

Historical NSE NIFTY 50 option chain dataset (FY 2005-06 through FY 2026-27) along with data collection, organization, and systematic quantitative analysis scripts.

## Repository Structure

```text
nifty_option_chain/
├── scripts/
│   ├── download_nifty_options.py   # NSE F&O bhavcopy downloader & expiry organizer
│   ├── nifty_quant_analysis.py     # 8-module quantitative analysis & HTML report generator
│   └── reorganize.py               # Reorganizes existing CSVs into expiry-cycle folders
├── data/
│   ├── FY_2005-06/ ... FY_2026-27/ # Daily option chain CSVs grouped by FY and expiry cycle
│   ├── progress.json               # Download progress state (downloaded, failed, holidays)
│   └── summary.csv                 # Expiry cycle summary metadata
├── reports/
│   └── quant_analysis_report.html  # Interactive Plotly quantitative analysis dashboard
├── banknifty_option_chain/         # BANKNIFTY option chain dataset (FY 2019-20 to FY 2026-27)
│   ├── README.md
│   ├── readme/README.md
│   ├── summary.csv
│   └── FY_2019-20/ ... FY_2026-27/
├── requirements.txt
└── .gitignore
```

## Setup

```bash
pip install -r requirements.txt
```

## Usage

1. **Download / update NIFTY option chain data:**
   ```bash
   python scripts/download_nifty_options.py
   ```

2. **Reorganize existing `FY_*` CSV files (if needed):**
   ```bash
   python scripts/reorganize.py
   ```

3. **Run quantitative analysis and generate the interactive HTML dashboard:**
   ```bash
   python scripts/nifty_quant_analysis.py
   ```
   The generated dashboard is saved to `reports/quant_analysis_report.html`.

## Analysis Modules (`scripts/nifty_quant_analysis.py`)

1. **Theta Decay Analysis** — Premium erosion patterns before expiry
2. **PCR Reversal Signals** — Put-Call Ratio extremes and reversal behavior
3. **Max Pain & Pin Risk** — Spot settlement relative to max pain strikes
4. **OI Build-up Patterns** — Open Interest shifts across strikes and cycles
5. **Volatility Crush** — Implied/realized premium behavior around expiry
6. **Day-of-Week Effects** — Intraday/daily patterns across the trading week
7. **Monthly vs Weekly Comparison** — Regime comparison (weekly expiries started Feb 11, 2019)
8. **Tail Risk Detection** — Extreme moves and tail behavior
