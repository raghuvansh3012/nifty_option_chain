"""
Nifty Option Chain — Quant-Grade Pattern Analysis
===================================================
Citadel / Jane Street style systematic analysis of Nifty weekly option chain data.
Processes 5,070+ CSV files across 540+ expiry cycles (FY 2005-2027).

Modules:
  1. Theta Decay Analysis          5. Volatility Crush
  2. PCR Reversal Signals          6. Day-of-Week Effects
  3. Max Pain & Pin Risk           7. Monthly vs Weekly Comparison
  4. OI Build-up Patterns          8. Tail Risk Detection

Output: Interactive HTML Dashboard (reports/quant_analysis_report.html)

Usage:  python scripts/nifty_quant_analysis.py
"""

import os, sys, re, json, warnings, math, time
from datetime import datetime, timedelta
from collections import defaultdict

# Fix Windows console encoding
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

warnings.filterwarnings('ignore')

# Auto-install dependencies
for pkg in ['pandas', 'numpy', 'plotly']:
    try:
        __import__(pkg)
    except ImportError:
        print(f"Installing {pkg}...")
        os.system(f"{sys.executable} -m pip install {pkg}")

import pandas as pd
import numpy as np
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import plotly.io as pio

# ============================================================
# CONFIGURATION
# ============================================================
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_DIR = os.path.join(ROOT_DIR, "data")
REPORTS_DIR = os.path.join(ROOT_DIR, "reports")
OUTPUT_HTML = os.path.join(REPORTS_DIR, "quant_analysis_report.html")
CACHE_DAILY = os.path.join(BASE_DIR, "_cache_daily.parquet")
CACHE_EXPIRY = os.path.join(BASE_DIR, "_cache_expiry.parquet")

# Weekly expiry started Feb 11, 2019
WEEKLY_START = datetime(2019, 2, 11)

# Chart color palette
C = {
    'ce': '#f85149', 'pe': '#3fb950', 'spot': '#58a6ff',
    'vol': '#d2a8ff', 'oi': '#f0883e', 'gold': '#ffd700',
    'bg': '#0d1117', 'card': '#161b22', 'border': '#30363d',
    'text': '#c9d1d9', 'muted': '#8b949e', 'white': '#f0f6fc',
    'grad1': '#6366f1', 'grad2': '#8b5cf6',
}

# ============================================================
# UTILITY FUNCTIONS
# ============================================================

def parse_date_flex(s):
    """Parse dates from various NSE formats."""
    if pd.isna(s) or s == '':
        return None
    s = str(s).strip()
    for fmt in ('%d-%b-%Y', '%d-%B-%Y', '%Y-%m-%d', '%d-%m-%Y',
                '%d/%m/%Y', '%Y/%m/%d', '%d-%b-%y'):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    try:
        return pd.to_datetime(s).to_pydatetime()
    except Exception:
        return None


def estimate_spot(chain):
    """Estimate NIFTY spot from option chain using put-call parity."""
    ce = chain[chain['OPTION_TYP'] == 'CE']
    pe = chain[chain['OPTION_TYP'] == 'PE']
    if ce.empty or pe.empty:
        return None, None

    ce_prices = ce.set_index('STRIKE_PR')['CLOSE']
    pe_prices = pe.set_index('STRIKE_PR')['CLOSE']
    common = ce_prices.index.intersection(pe_prices.index)
    if len(common) == 0:
        return None, None

    # Filter to strikes with some volume/OI for reliability
    ce_v = ce.set_index('STRIKE_PR')['CONTRACTS']
    pe_v = pe.set_index('STRIKE_PR')['CONTRACTS']
    liquid = [s for s in common if ce_v.get(s, 0) + pe_v.get(s, 0) > 0]
    if len(liquid) < 2:
        liquid = list(common)

    diff = pd.Series({s: abs(ce_prices[s] - pe_prices[s]) for s in liquid})
    atm_strike = float(diff.idxmin())
    spot = atm_strike + float(ce_prices[atm_strike]) - float(pe_prices[atm_strike])
    return spot, atm_strike


def compute_max_pain(chain):
    """Calculate max pain strike from OI data."""
    ce = chain[chain['OPTION_TYP'] == 'CE'][['STRIKE_PR', 'OPEN_INT']].copy()
    pe = chain[chain['OPTION_TYP'] == 'PE'][['STRIKE_PR', 'OPEN_INT']].copy()
    if ce.empty or pe.empty:
        return None

    strikes = sorted(set(ce['STRIKE_PR'].tolist() + pe['STRIKE_PR'].tolist()))
    ce_oi = ce.set_index('STRIKE_PR')['OPEN_INT']
    pe_oi = pe.set_index('STRIKE_PR')['OPEN_INT']

    min_pain = float('inf')
    mp_strike = None

    for settlement in strikes:
        pain = 0
        for s in ce_oi.index:
            intrinsic = max(0, settlement - s)
            pain += intrinsic * ce_oi[s]
        for s in pe_oi.index:
            intrinsic = max(0, s - settlement)
            pain += intrinsic * pe_oi[s]
        if pain < min_pain:
            min_pain = pain
            mp_strike = settlement

    return mp_strike


def compute_max_pain_fast(chain):
    """Vectorized max pain calculation — much faster."""
    ce = chain[chain['OPTION_TYP'] == 'CE'][['STRIKE_PR', 'OPEN_INT']].copy()
    pe = chain[chain['OPTION_TYP'] == 'PE'][['STRIKE_PR', 'OPEN_INT']].copy()
    if ce.empty or pe.empty:
        return None

    all_strikes = sorted(set(ce['STRIKE_PR'].tolist() + pe['STRIKE_PR'].tolist()))
    settlements = np.array(all_strikes)

    ce_strikes = ce['STRIKE_PR'].values
    ce_oi_vals = ce['OPEN_INT'].values
    pe_strikes = pe['STRIKE_PR'].values
    pe_oi_vals = pe['OPEN_INT'].values

    total_pain = np.zeros(len(settlements))
    for i, P in enumerate(settlements):
        ce_intrinsic = np.maximum(0, P - ce_strikes)
        pe_intrinsic = np.maximum(0, pe_strikes - P)
        total_pain[i] = np.dot(ce_intrinsic, ce_oi_vals) + np.dot(pe_intrinsic, pe_oi_vals)

    return float(settlements[np.argmin(total_pain)])


# ============================================================
# PART 1: DATA LOADING & PREPROCESSING
# ============================================================

def process_all_data():
    """Process all expiry cycles across all FY directories.
    Returns (daily_df, expiry_df) DataFrames."""

    fy_dirs = sorted([d for d in os.listdir(BASE_DIR) if d.startswith('FY_')
                      and os.path.isdir(os.path.join(BASE_DIR, d))])

    daily_records = []
    expiry_records = []
    total_processed = 0

    for fy in fy_dirs:
        fy_path = os.path.join(BASE_DIR, fy)
        expiry_folders = sorted([d for d in os.listdir(fy_path)
                                 if os.path.isdir(os.path.join(fy_path, d))
                                 and re.match(r'\d{4}-\d{2}-\d{2}_Expiry_', d)])

        for ef in expiry_folders:
            ef_path = os.path.join(fy_path, ef)
            # Extract expiry date from folder name
            m = re.match(r'(\d{4}-\d{2}-\d{2})_', ef)
            if not m:
                continue
            expiry_date = datetime.strptime(m.group(1), '%Y-%m-%d')

            csv_files = sorted([f for f in os.listdir(ef_path) if f.endswith('.csv')])
            if not csv_files:
                continue

            cycle_daily = []  # daily records for this cycle
            prev_spot = None

            for csv_file in csv_files:
                csv_path = os.path.join(ef_path, csv_file)
                # Extract trading date from filename
                dm = re.match(r'(\d{4}-\d{2}-\d{2})_', csv_file)
                if not dm:
                    continue
                trading_date = datetime.strptime(dm.group(1), '%Y-%m-%d')

                try:
                    df = pd.read_csv(csv_path, low_memory=False)
                except Exception:
                    continue

                df.columns = [c.strip().upper() for c in df.columns]
                if 'EXPIRY_DT' not in df.columns or 'OPTION_TYP' not in df.columns:
                    continue

                # Parse expiry dates in the CSV
                df['_EXPIRY_PARSED'] = df['EXPIRY_DT'].apply(parse_date_flex)
                # Filter for THIS expiry cycle's date
                chain = df[df['_EXPIRY_PARSED'] == expiry_date].copy()

                if chain.empty or len(chain) < 4:
                    continue

                # Ensure numeric columns
                for col in ['STRIKE_PR', 'OPEN', 'HIGH', 'LOW', 'CLOSE',
                            'SETTLE_PR', 'CONTRACTS', 'OPEN_INT', 'CHG_IN_OI']:
                    if col in chain.columns:
                        chain[col] = pd.to_numeric(chain[col], errors='coerce').fillna(0)

                # --- Compute daily metrics ---
                spot, atm_strike = estimate_spot(chain)
                if spot is None or spot <= 0 or np.isnan(spot):
                    continue

                ce_chain = chain[chain['OPTION_TYP'] == 'CE']
                pe_chain = chain[chain['OPTION_TYP'] == 'PE']

                total_ce_oi = float(ce_chain['OPEN_INT'].sum())
                total_pe_oi = float(pe_chain['OPEN_INT'].sum())
                total_ce_vol = float(ce_chain['CONTRACTS'].sum())
                total_pe_vol = float(pe_chain['CONTRACTS'].sum())

                pcr_oi = total_pe_oi / total_ce_oi if total_ce_oi > 0 else np.nan
                pcr_vol = total_pe_vol / total_ce_vol if total_ce_vol > 0 else np.nan

                # ATM straddle price
                atm_ce_row = ce_chain.iloc[(ce_chain['STRIKE_PR'] - atm_strike).abs().argsort()[:1]]
                atm_pe_row = pe_chain.iloc[(pe_chain['STRIKE_PR'] - atm_strike).abs().argsort()[:1]]
                atm_ce_close = float(atm_ce_row['CLOSE'].values[0]) if not atm_ce_row.empty else 0
                atm_pe_close = float(atm_pe_row['CLOSE'].values[0]) if not atm_pe_row.empty else 0
                atm_straddle = atm_ce_close + atm_pe_close

                # Max pain
                max_pain = compute_max_pain_fast(chain)

                # Max OI strikes (S/R levels)
                max_ce_oi_strike = float(ce_chain.loc[ce_chain['OPEN_INT'].idxmax(), 'STRIKE_PR']) if not ce_chain.empty else np.nan
                max_pe_oi_strike = float(pe_chain.loc[pe_chain['OPEN_INT'].idxmax(), 'STRIKE_PR']) if not pe_chain.empty else np.nan

                # Days to expiry
                cal_dte = (expiry_date - trading_date).days

                spot_chg_pct = ((spot - prev_spot) / prev_spot * 100) if prev_spot and prev_spot > 0 else 0.0
                prev_spot = spot

                rec = {
                    'date': trading_date, 'expiry_date': expiry_date,
                    'fy': fy, 'cal_dte': cal_dte,
                    'spot': round(spot, 2), 'atm_strike': atm_strike,
                    'atm_ce_close': atm_ce_close, 'atm_pe_close': atm_pe_close,
                    'atm_straddle': round(atm_straddle, 2),
                    'pcr_oi': round(pcr_oi, 4) if not np.isnan(pcr_oi) else np.nan,
                    'pcr_vol': round(pcr_vol, 4) if not np.isnan(pcr_vol) else np.nan,
                    'total_ce_oi': total_ce_oi, 'total_pe_oi': total_pe_oi,
                    'total_ce_vol': total_ce_vol, 'total_pe_vol': total_pe_vol,
                    'max_pain': max_pain,
                    'max_ce_oi_strike': max_ce_oi_strike,
                    'max_pe_oi_strike': max_pe_oi_strike,
                    'total_contracts': total_ce_vol + total_pe_vol,
                    'total_oi': total_ce_oi + total_pe_oi,
                    'day_of_week': trading_date.weekday(),
                    'dow_name': trading_date.strftime('%A'),
                    'is_expiry_day': (trading_date.date() == expiry_date.date()),
                    'spot_change_pct': round(spot_chg_pct, 4),
                    'month': trading_date.month,
                    'year': trading_date.year,
                }
                daily_records.append(rec)
                cycle_daily.append(rec)

            total_processed += len(csv_files)
            if total_processed % 200 == 0:
                print(f"  Processed {total_processed} CSVs... ({fy}/{ef})")

            # --- Build expiry-level summary ---
            if len(cycle_daily) < 2:
                continue

            first_day = cycle_daily[0]
            last_day = cycle_daily[-1]
            expiry_day = [d for d in cycle_daily if d['is_expiry_day']]
            exp_rec = expiry_day[0] if expiry_day else last_day

            # Is this a monthly expiry? (last expiry in calendar month)
            is_monthly = False  # Will be set later in bulk

            straddle_entry = first_day['atm_straddle']
            straddle_exit = exp_rec['atm_straddle']
            crush_pct = ((straddle_entry - straddle_exit) / straddle_entry * 100
                         if straddle_entry > 0 else np.nan)

            week_return = ((exp_rec['spot'] - first_day['spot']) / first_day['spot'] * 100
                           if first_day['spot'] > 0 else 0)

            # Real short straddle P/L:
            # Sell ATM straddle at entry → at expiry, intrinsic = |spot - atm_strike|
            # P/L (points) = premium_collected - intrinsic_at_expiry
            entry_strike = first_day['atm_strike']
            expiry_spot_val = exp_rec['spot']
            intrinsic_at_expiry = abs(expiry_spot_val - entry_strike) if entry_strike else 0
            straddle_pnl_pts = straddle_entry - intrinsic_at_expiry
            straddle_pnl_pct = (straddle_pnl_pts / first_day['spot'] * 100
                                if first_day['spot'] > 0 else np.nan)

            mp_dev = (abs(exp_rec['spot'] - exp_rec['max_pain']) / exp_rec['spot'] * 100
                      if exp_rec['max_pain'] and exp_rec['spot'] > 0 else np.nan)

            # OI-based S/R check
            # Support = max PE OI strike on first day, Resistance = max CE OI strike on first day
            support = first_day['max_pe_oi_strike']
            resistance = first_day['max_ce_oi_strike']
            spots_in_cycle = [d['spot'] for d in cycle_daily if d['spot'] > 0]
            support_held = all(s >= support for s in spots_in_cycle) if support and not np.isnan(support) else None
            resist_held = all(s <= resistance for s in spots_in_cycle) if resistance and not np.isnan(resistance) else None

            max_daily_move = max(abs(d['spot_change_pct']) for d in cycle_daily)
            is_tail = max_daily_move > 2.0 or abs(week_return) > 3.0

            expiry_records.append({
                'expiry_date': expiry_date,
                'fy': fy,
                'num_trading_days': len(cycle_daily),
                'week_start_spot': first_day['spot'],
                'expiry_spot': exp_rec['spot'],
                'week_return_pct': round(week_return, 4),
                'straddle_entry': round(straddle_entry, 2),
                'straddle_exit': round(straddle_exit, 2),
                'straddle_crush_pct': round(crush_pct, 2) if not np.isnan(crush_pct) else np.nan,
                'straddle_pnl_pts': round(straddle_pnl_pts, 2),
                'straddle_pnl_pct': round(straddle_pnl_pct, 4) if straddle_pnl_pct and not np.isnan(straddle_pnl_pct) else np.nan,
                'entry_strike': entry_strike,
                'expiry_max_pain': exp_rec['max_pain'],
                'max_pain_dev_pct': round(mp_dev, 4) if not np.isnan(mp_dev) else np.nan,
                'pcr_oi_start': first_day['pcr_oi'],
                'pcr_oi_expiry': exp_rec['pcr_oi'],
                'support': support, 'resistance': resistance,
                'support_held': support_held, 'resistance_held': resist_held,
                'max_daily_move_pct': round(max_daily_move, 4),
                'is_tail_event': is_tail,
                'month': expiry_date.month, 'year': expiry_date.year,
                'dow_expiry': expiry_date.strftime('%A'),
                'is_monthly': is_monthly,
            })

    print(f"\nTotal: {total_processed} CSVs processed → {len(daily_records)} daily records, {len(expiry_records)} expiry cycles")

    daily_df = pd.DataFrame(daily_records)
    expiry_df = pd.DataFrame(expiry_records)

    if daily_df.empty:
        print("ERROR: No data loaded!")
        sys.exit(1)

    # Mark monthly expiries: last expiry in each calendar month
    expiry_df['_ym'] = expiry_df['expiry_date'].apply(lambda d: (d.year, d.month))
    monthly_mask = expiry_df.groupby('_ym')['expiry_date'].transform('max') == expiry_df['expiry_date']
    expiry_df['is_monthly'] = monthly_mask
    expiry_df.drop(columns='_ym', inplace=True)

    # Compute trading DTE (sequential index within each expiry cycle, 0 = first day)
    daily_df = daily_df.sort_values(['expiry_date', 'date']).reset_index(drop=True)
    daily_df['trading_dte'] = daily_df.groupby('expiry_date').cumcount()
    max_idx = daily_df.groupby('expiry_date')['trading_dte'].transform('max')
    daily_df['days_before_expiry'] = max_idx - daily_df['trading_dte']

    # Save cache
    try:
        daily_df.to_parquet(CACHE_DAILY, index=False)
        expiry_df.to_parquet(CACHE_EXPIRY, index=False)
        print("Cached processed data for future runs.")
    except Exception:
        pass

    return daily_df, expiry_df


def load_data():
    """Load data from cache if available, otherwise reprocess."""
    if os.path.exists(CACHE_DAILY) and os.path.exists(CACHE_EXPIRY):
        cache_time = os.path.getmtime(CACHE_DAILY)
        # Check if cache is less than 1 day old
        if (time.time() - cache_time) < 86400:
            print("Loading from cache...")
            daily_df = pd.read_parquet(CACHE_DAILY)
            expiry_df = pd.read_parquet(CACHE_EXPIRY)
            print(f"Loaded {len(daily_df)} daily records, {len(expiry_df)} expiry cycles from cache.")
            return daily_df, expiry_df
    print("Processing all CSV data (this may take several minutes)...")
    return process_all_data()


# ============================================================
# PART 2: ANALYSIS MODULES
# ============================================================

def module_theta_decay(daily_df, expiry_df):
    """Module 1: Theta Decay Analysis — premium erosion patterns before expiry."""
    print("\n📉 Module 1: Theta Decay Analysis...")
    results = {}

    # Filter weekly expiries only (post-2019)
    weekly = daily_df[daily_df['expiry_date'] >= WEEKLY_START].copy()
    if weekly.empty:
        return results

    # Normalize straddle price relative to cycle start
    def norm_straddle(grp):
        entry = grp.iloc[0]['atm_straddle']
        if entry > 0:
            grp = grp.copy()
            grp['straddle_pct'] = grp['atm_straddle'] / entry * 100
        else:
            grp = grp.copy()
            grp['straddle_pct'] = np.nan
        return grp

    weekly = weekly.groupby('expiry_date', group_keys=False).apply(norm_straddle)

    # Average decay by days_before_expiry
    decay = weekly.groupby('days_before_expiry').agg(
        avg_straddle_pct=('straddle_pct', 'mean'),
        median_straddle_pct=('straddle_pct', 'median'),
        count=('straddle_pct', 'count'),
        std_straddle_pct=('straddle_pct', 'std'),
    ).reset_index()
    decay = decay[decay['count'] >= 20].sort_values('days_before_expiry', ascending=False)

    results['decay_curve'] = decay

    # Monthly theta pattern — avg crush by calendar month
    we = expiry_df[(expiry_df['expiry_date'] >= WEEKLY_START) & expiry_df['straddle_crush_pct'].notna()].copy()
    month_crush = we.groupby('month').agg(
        avg_crush=('straddle_crush_pct', 'mean'),
        median_crush=('straddle_crush_pct', 'median'),
        count=('straddle_crush_pct', 'count'),
    ).reset_index()
    results['monthly_crush'] = month_crush

    # Key stats
    results['avg_total_crush'] = float(we['straddle_crush_pct'].mean()) if not we.empty else 0
    results['median_total_crush'] = float(we['straddle_crush_pct'].median()) if not we.empty else 0

    # Day-wise theta: how much premium decays each day
    if not decay.empty and len(decay) > 1:
        decay_sorted = decay.sort_values('days_before_expiry', ascending=False)
        daily_theta = []
        pcts = decay_sorted['avg_straddle_pct'].values
        dbe = decay_sorted['days_before_expiry'].values
        for i in range(1, len(pcts)):
            daily_theta.append({
                'from_day': int(dbe[i-1]),
                'to_day': int(dbe[i]),
                'decay_pct': round(pcts[i-1] - pcts[i], 2)
            })
        results['daily_theta'] = pd.DataFrame(daily_theta)

    return results


def module_pcr(daily_df, expiry_df):
    """Module 2: Put-Call Ratio Reversal Signals."""
    print("\n📊 Module 2: PCR Analysis...")
    results = {}

    df = daily_df[daily_df['pcr_oi'].notna() & (daily_df['pcr_oi'] > 0) & (daily_df['pcr_oi'] < 10)].copy()
    df = df.sort_values('date').reset_index(drop=True)

    if df.empty or len(df) < 50:
        return results

    # Next-day return
    df['next_day_return'] = df['spot_change_pct'].shift(-1)

    results['pcr_stats'] = {
        'mean': float(df['pcr_oi'].mean()),
        'median': float(df['pcr_oi'].median()),
        'std': float(df['pcr_oi'].std()),
        'p25': float(df['pcr_oi'].quantile(0.25)),
        'p75': float(df['pcr_oi'].quantile(0.75)),
    }

    # PCR regime analysis
    thresholds = [
        ('Extreme Bearish (PCR < 0.7)', df['pcr_oi'] < 0.7),
        ('Bearish (0.7-0.9)', (df['pcr_oi'] >= 0.7) & (df['pcr_oi'] < 0.9)),
        ('Neutral (0.9-1.2)', (df['pcr_oi'] >= 0.9) & (df['pcr_oi'] < 1.2)),
        ('Bullish (1.2-1.5)', (df['pcr_oi'] >= 1.2) & (df['pcr_oi'] < 1.5)),
        ('Extreme Bullish (PCR > 1.5)', df['pcr_oi'] >= 1.5),
    ]
    regime_results = []
    for name, mask in thresholds:
        subset = df[mask]
        if len(subset) > 5:
            avg_ret = float(subset['next_day_return'].mean())
            pos_pct = float((subset['next_day_return'] > 0).mean() * 100)
            regime_results.append({
                'regime': name, 'count': len(subset),
                'avg_next_return': round(avg_ret, 4),
                'bullish_pct': round(pos_pct, 1),
            })
    results['regimes'] = pd.DataFrame(regime_results)

    # PCR time series for plotting
    results['pcr_series'] = df[['date', 'pcr_oi', 'spot', 'next_day_return']].copy()

    return results


def module_max_pain(daily_df, expiry_df):
    """Module 3: Max Pain & Pin Risk Analysis."""
    print("\n🎯 Module 3: Max Pain Analysis...")
    results = {}

    we = expiry_df[expiry_df['max_pain_dev_pct'].notna()].copy()
    if we.empty:
        return results

    results['overall_stats'] = {
        'mean_dev': float(we['max_pain_dev_pct'].mean()),
        'median_dev': float(we['max_pain_dev_pct'].median()),
        'within_05pct': float((we['max_pain_dev_pct'] <= 0.5).mean() * 100),
        'within_1pct': float((we['max_pain_dev_pct'] <= 1.0).mean() * 100),
        'within_2pct': float((we['max_pain_dev_pct'] <= 2.0).mean() * 100),
    }

    # Monthly breakdown
    monthly_mp = we.groupby('month').agg(
        mean_dev=('max_pain_dev_pct', 'mean'),
        within_1pct=('max_pain_dev_pct', lambda x: (x <= 1.0).mean() * 100),
        count=('max_pain_dev_pct', 'count'),
    ).reset_index()
    results['monthly'] = monthly_mp

    # Deviation distribution
    results['deviations'] = we[['expiry_date', 'max_pain_dev_pct', 'expiry_spot',
                                 'expiry_max_pain', 'week_return_pct']].copy()

    # Weekly vs monthly max pain accuracy
    weekly_mp = we[we['expiry_date'] >= WEEKLY_START]
    monthly_mp_only = we[we['is_monthly'] == True]
    results['weekly_accuracy'] = float((weekly_mp['max_pain_dev_pct'] <= 1.0).mean() * 100) if len(weekly_mp) > 0 else 0
    results['monthly_accuracy'] = float((monthly_mp_only['max_pain_dev_pct'] <= 1.0).mean() * 100) if len(monthly_mp_only) > 0 else 0

    return results


def module_oi_analysis(daily_df, expiry_df):
    """Module 4: OI Build-up & Unwinding — Support/Resistance patterns."""
    print("\n🏗️ Module 4: OI Analysis...")
    results = {}

    we = expiry_df.copy()
    valid = we[we['support_held'].notna() & we['resistance_held'].notna()]

    if valid.empty:
        return results

    results['support_accuracy'] = float(valid['support_held'].mean() * 100)
    results['resistance_accuracy'] = float(valid['resistance_held'].mean() * 100)
    results['both_held'] = float(((valid['support_held']) & (valid['resistance_held'])).mean() * 100)
    results['total_checked'] = len(valid)

    # OI concentration by days before expiry
    weekly = daily_df[daily_df['expiry_date'] >= WEEKLY_START].copy()
    oi_by_dte = weekly.groupby('days_before_expiry').agg(
        avg_total_oi=('total_oi', 'mean'),
        avg_ce_oi=('total_ce_oi', 'mean'),
        avg_pe_oi=('total_pe_oi', 'mean'),
        avg_pcr=('pcr_oi', 'mean'),
    ).reset_index()
    oi_by_dte = oi_by_dte[oi_by_dte['days_before_expiry'] <= 10].sort_values('days_before_expiry', ascending=False)
    results['oi_by_dte'] = oi_by_dte

    # Yearly accuracy
    valid['_year'] = valid['expiry_date'].apply(lambda d: d.year)
    yearly = valid.groupby('_year').agg(
        support_acc=('support_held', lambda x: x.mean() * 100),
        resist_acc=('resistance_held', lambda x: x.mean() * 100),
        count=('support_held', 'count'),
    ).reset_index()
    results['yearly_accuracy'] = yearly

    return results


def module_vol_crush(daily_df, expiry_df):
    """Module 5: Volatility Crush — realistic short straddle P/L."""
    print("\n💥 Module 5: Volatility Crush...")
    results = {}

    we = expiry_df[expiry_df['straddle_pnl_pct'].notna() &
                    (expiry_df['expiry_date'] >= WEEKLY_START)].copy()
    if we.empty:
        return results

    # Use real P/L (premium - intrinsic) for strategy analysis
    win_mask = we['straddle_pnl_pct'] > 0
    results['stats'] = {
        'mean_crush': float(we['straddle_crush_pct'].mean()),
        'median_crush': float(we['straddle_crush_pct'].median()),
        'std_crush': float(we['straddle_crush_pct'].std()),
        'positive_pct': float(win_mask.mean() * 100),  # real win rate
        'above50_pct': float((we['straddle_crush_pct'] > 50).mean() * 100),
        'mean_pnl_pct': float(we['straddle_pnl_pct'].mean()),
        'median_pnl_pct': float(we['straddle_pnl_pct'].median()),
        'max_loss_pct': float(we['straddle_pnl_pct'].min()),
        'max_gain_pct': float(we['straddle_pnl_pct'].max()),
    }

    # Equity curve using real P/L
    sorted_we = we.sort_values('expiry_date')
    cum_pnl = sorted_we['straddle_pnl_pct'].cumsum()
    results['equity_curve'] = pd.DataFrame({
        'expiry_date': sorted_we['expiry_date'].values,
        'cum_pnl': cum_pnl.values,
    })

    # Monthly seasonality (use real P/L)
    month_crush = we.groupby('month').agg(
        mean=('straddle_pnl_pct', 'mean'),
        median=('straddle_pnl_pct', 'median'),
        win_rate=('straddle_pnl_pct', lambda x: (x > 0).mean() * 100),
    ).reset_index()
    results['monthly'] = month_crush

    # Sharpe ratio (annualized, weekly frequency) on real P/L
    returns = sorted_we['straddle_pnl_pct'] / 100
    sharpe = (returns.mean() / returns.std()) * np.sqrt(52) if returns.std() > 0 else 0
    results['sharpe'] = round(float(sharpe), 2)

    # P/L time series
    results['crush_series'] = we[['expiry_date', 'straddle_pnl_pct', 'straddle_crush_pct',
                                   'straddle_entry', 'straddle_exit', 'straddle_pnl_pts']].sort_values('expiry_date')

    # P/L distribution histogram data
    results['pnl_distribution'] = we['straddle_pnl_pct'].values

    return results


def module_day_of_week(daily_df, expiry_df):
    """Module 6: Day-of-Week Effects."""
    print("\n📅 Module 6: Day-of-Week Analysis...")
    results = {}

    df = daily_df[daily_df['expiry_date'] >= WEEKLY_START].copy()
    if df.empty:
        return results

    dow_stats = df.groupby('dow_name').agg(
        avg_return=('spot_change_pct', 'mean'),
        median_return=('spot_change_pct', 'median'),
        std_return=('spot_change_pct', 'std'),
        positive_pct=('spot_change_pct', lambda x: (x > 0).mean() * 100),
        avg_volume=('total_contracts', 'mean'),
        avg_oi=('total_oi', 'mean'),
        count=('spot_change_pct', 'count'),
    ).reset_index()

    # Sort by day of week
    day_order = {'Monday': 0, 'Tuesday': 1, 'Wednesday': 2, 'Thursday': 3, 'Friday': 4}
    dow_stats['_sort'] = dow_stats['dow_name'].map(day_order)
    dow_stats = dow_stats.sort_values('_sort').drop(columns='_sort')
    results['dow_stats'] = dow_stats

    # Expiry day specific stats
    expiry_days = df[df['is_expiry_day']].copy()
    if not expiry_days.empty:
        results['expiry_day_stats'] = {
            'avg_return': float(expiry_days['spot_change_pct'].mean()),
            'std_return': float(expiry_days['spot_change_pct'].std()),
            'positive_pct': float((expiry_days['spot_change_pct'] > 0).mean() * 100),
            'avg_volume': float(expiry_days['total_contracts'].mean()),
        }

    # Pre-expiry day (day before expiry)
    pre_expiry = df[df['days_before_expiry'] == 1]
    if not pre_expiry.empty:
        results['pre_expiry_stats'] = {
            'avg_return': float(pre_expiry['spot_change_pct'].mean()),
            'std_return': float(pre_expiry['spot_change_pct'].std()),
            'positive_pct': float((pre_expiry['spot_change_pct'] > 0).mean() * 100),
        }

    return results


def module_monthly_vs_weekly(daily_df, expiry_df):
    """Module 7: Monthly vs Weekly Expiry Comparison."""
    print("\n🔄 Module 7: Monthly vs Weekly Comparison...")
    results = {}

    we = expiry_df[expiry_df['expiry_date'] >= WEEKLY_START].copy()
    if we.empty:
        return results

    monthly = we[we['is_monthly'] == True]
    weekly = we[we['is_monthly'] == False]

    def summary(subset, label):
        if subset.empty:
            return {}
        return {
            'label': label,
            'count': len(subset),
            'avg_crush': float(subset['straddle_crush_pct'].mean()) if 'straddle_crush_pct' in subset and subset['straddle_crush_pct'].notna().any() else 0,
            'avg_mp_dev': float(subset['max_pain_dev_pct'].mean()) if subset['max_pain_dev_pct'].notna().any() else 0,
            'avg_week_return': float(subset['week_return_pct'].mean()),
            'avg_max_move': float(subset['max_daily_move_pct'].mean()),
            'tail_pct': float(subset['is_tail_event'].mean() * 100),
        }

    results['monthly'] = summary(monthly, 'Monthly Expiry')
    results['weekly'] = summary(weekly, 'Weekly Expiry (Non-Monthly)')

    # Comparative table
    results['comparison'] = pd.DataFrame([results['monthly'], results['weekly']])

    return results


def module_tail_risk(daily_df, expiry_df):
    """Module 8: Tail Risk & Black Swan Detection."""
    print("\n🦢 Module 8: Tail Risk Analysis...")
    results = {}

    df = daily_df.copy()
    we = expiry_df.copy()

    # Daily tail events (|return| > 2%)
    tail_days = df[df['spot_change_pct'].abs() > 2.0].copy()
    results['tail_day_count'] = len(tail_days)
    results['total_days'] = len(df)
    results['tail_day_pct'] = round(len(tail_days) / len(df) * 100, 2) if len(df) > 0 else 0

    # Extreme events (|return| > 3%)
    extreme = df[df['spot_change_pct'].abs() > 3.0]
    results['extreme_count'] = len(extreme)

    # Tail events by day of week
    if not tail_days.empty:
        tail_dow = tail_days.groupby('dow_name').size().reset_index(name='count')
        day_order = {'Monday': 0, 'Tuesday': 1, 'Wednesday': 2, 'Thursday': 3, 'Friday': 4}
        tail_dow['_sort'] = tail_dow['dow_name'].map(day_order)
        tail_dow = tail_dow.sort_values('_sort').drop(columns='_sort')
        results['tail_by_dow'] = tail_dow

    # Tail events by month
    if not tail_days.empty:
        tail_month = tail_days.groupby('month').size().reset_index(name='count')
        results['tail_by_month'] = tail_month

    # Weekly tail events
    tail_weeks = we[we['is_tail_event'] == True]
    results['tail_week_count'] = len(tail_weeks)
    results['tail_week_pct'] = round(len(tail_weeks) / len(we) * 100, 2) if len(we) > 0 else 0

    # Top 20 worst days
    worst = df.nsmallest(20, 'spot_change_pct')[['date', 'spot_change_pct', 'spot', 'dow_name']].copy()
    results['worst_days'] = worst

    # Top 20 best days
    best = df.nlargest(20, 'spot_change_pct')[['date', 'spot_change_pct', 'spot', 'dow_name']].copy()
    results['best_days'] = best

    # Short straddle risk: what % of weeks would have blown up (crush < -20%)
    risky = we[we['straddle_crush_pct'].notna() & (we['straddle_crush_pct'] < -20)]
    results['straddle_blowup_pct'] = round(len(risky) / len(we) * 100, 2) if len(we) > 0 else 0

    # Distribution of daily returns
    results['return_distribution'] = {
        'mean': float(df['spot_change_pct'].mean()),
        'std': float(df['spot_change_pct'].std()),
        'skew': float(df['spot_change_pct'].skew()),
        'kurtosis': float(df['spot_change_pct'].kurtosis()),
        'min': float(df['spot_change_pct'].min()),
        'max': float(df['spot_change_pct'].max()),
    }

    # Timeline of tail events for plotting
    if not tail_days.empty:
        results['tail_timeline'] = tail_days[['date', 'spot_change_pct', 'spot', 'dow_name']].sort_values('date')

    return results


# ============================================================
# PART 3: HTML DASHBOARD GENERATION
# ============================================================

def make_chart_layout(title, xaxis_title='', yaxis_title='', height=420):
    """Standard dark-theme layout for all charts."""
    return dict(
        title=dict(text=title, font=dict(size=16, color=C['white']), x=0.02),
        paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
        font=dict(family='Segoe UI, system-ui, -apple-system, sans-serif', color=C['text'], size=12),
        xaxis=dict(title=xaxis_title, gridcolor='rgba(48,54,61,0.3)',
                   zerolinecolor='rgba(48,54,61,0.5)', tickfont=dict(size=11)),
        yaxis=dict(title=yaxis_title, gridcolor='rgba(48,54,61,0.3)',
                   zerolinecolor='rgba(48,54,61,0.5)', tickfont=dict(size=11)),
        margin=dict(l=60, r=30, t=60, b=60), height=height,
        legend=dict(font=dict(size=11), bgcolor='rgba(0,0,0,0)'),
        hovermode='x unified',
    )


def fig_to_div(fig):
    """Convert plotly figure to HTML div string."""
    return pio.to_html(fig, full_html=False, include_plotlyjs=False, config={'displayModeBar': False})


def generate_dashboard(daily_df, expiry_df, results):
    """Generate the full interactive HTML dashboard."""
    print("\n🎨 Generating HTML Dashboard...")

    charts_html = []

    # ── Module 1: Theta Decay ──
    r1 = results.get('theta', {})
    if 'decay_curve' in r1:
        dc = r1['decay_curve'].sort_values('days_before_expiry', ascending=False)
        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=dc['days_before_expiry'], y=dc['avg_straddle_pct'],
            mode='lines+markers', name='Average',
            line=dict(color=C['spot'], width=3), marker=dict(size=8),
            fill='tozeroy', fillcolor='rgba(88,166,255,0.08)',
        ))
        fig.add_trace(go.Scatter(
            x=dc['days_before_expiry'], y=dc['median_straddle_pct'],
            mode='lines+markers', name='Median',
            line=dict(color=C['gold'], width=2, dash='dash'), marker=dict(size=6),
        ))
        fig.update_layout(**make_chart_layout(
            'ATM Straddle Premium Decay Curve (% of Entry Price)',
            'Days Before Expiry', 'Premium Remaining (%)'))
        fig.update_xaxes(autorange='reversed')
        charts_html.append(('theta', 'Theta Decay — Premium Erosion Before Expiry', fig_to_div(fig)))

    if 'monthly_crush' in r1:
        mc = r1['monthly_crush']
        months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
        fig = go.Figure()
        fig.add_trace(go.Bar(
            x=[months[int(m)-1] for m in mc['month']],
            y=mc['avg_crush'], name='Average Crush %',
            marker=dict(color=[C['pe'] if v > 70 else C['spot'] if v > 50 else C['oi'] for v in mc['avg_crush']]),
        ))
        fig.update_layout(**make_chart_layout(
            'Monthly Straddle Crush % — Seasonal Theta Pattern',
            'Month', 'Avg Crush (%)'))
        charts_html.append(('theta', '', fig_to_div(fig)))

    # ── Module 2: PCR ──
    r2 = results.get('pcr', {})
    if 'regimes' in r2 and not r2['regimes'].empty:
        rg = r2['regimes']
        colors = [C['ce'], C['oi'], C['muted'], C['spot'], C['pe']]
        fig = make_subplots(rows=1, cols=2, subplot_titles=(
            'Avg Next-Day Return by PCR Regime', 'Bullish % by PCR Regime'))
        fig.add_trace(go.Bar(
            x=rg['regime'], y=rg['avg_next_return'], name='Avg Return',
            marker=dict(color=colors[:len(rg)]),
            text=[f"{v:.3f}%" for v in rg['avg_next_return']], textposition='outside',
        ), row=1, col=1)
        fig.add_trace(go.Bar(
            x=rg['regime'], y=rg['bullish_pct'], name='Bullish %',
            marker=dict(color=colors[:len(rg)]),
            text=[f"{v:.1f}%" for v in rg['bullish_pct']], textposition='outside',
        ), row=1, col=2)
        fig.update_layout(**make_chart_layout('PCR Regime → Next-Day Return Prediction', height=450))
        fig.update_xaxes(tickangle=30, tickfont=dict(size=9))
        charts_html.append(('pcr', 'PCR Reversal Signals — Sentiment Extremes', fig_to_div(fig)))

    if 'pcr_series' in r2:
        ps = r2['pcr_series'].tail(500)  # Last 500 data points
        fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.6, 0.4],
                            vertical_spacing=0.05)
        fig.add_trace(go.Scatter(x=ps['date'], y=ps['spot'], mode='lines',
                                  name='NIFTY Spot', line=dict(color=C['spot'], width=1.5)), row=1, col=1)
        fig.add_trace(go.Scatter(x=ps['date'], y=ps['pcr_oi'], mode='lines',
                                  name='PCR (OI)', line=dict(color=C['vol'], width=1.5)), row=2, col=1)
        fig.add_hline(y=1.5, line_dash='dash', line_color=C['pe'], row=2, col=1, annotation_text='Bullish Signal')
        fig.add_hline(y=0.7, line_dash='dash', line_color=C['ce'], row=2, col=1, annotation_text='Bearish Signal')
        fig.update_layout(**make_chart_layout('NIFTY Spot vs PCR (OI) — Recent History', height=500))
        charts_html.append(('pcr', '', fig_to_div(fig)))

    # ── Module 3: Max Pain ──
    r3 = results.get('max_pain', {})
    if 'deviations' in r3:
        devs = r3['deviations']
        fig = go.Figure()
        fig.add_trace(go.Histogram(
            x=devs['max_pain_dev_pct'], nbinsx=50, name='Deviation %',
            marker=dict(color=C['grad1'], line=dict(color=C['grad2'], width=0.5)),
        ))
        stats = r3.get('overall_stats', {})
        annotations = []
        if stats:
            annotations.append(dict(
                x=0.98, y=0.95, xref='paper', yref='paper', showarrow=False,
                text=f"Within 0.5%: {stats.get('within_05pct',0):.1f}%<br>"
                     f"Within 1.0%: {stats.get('within_1pct',0):.1f}%<br>"
                     f"Within 2.0%: {stats.get('within_2pct',0):.1f}%",
                font=dict(size=12, color=C['gold']),
                bgcolor='rgba(22,27,34,0.8)', bordercolor=C['border'],
                align='right',
            ))
        fig.update_layout(**make_chart_layout(
            'Max Pain Deviation — How Close Does NIFTY Pin?',
            'Deviation from Max Pain (%)', 'Frequency'),
            annotations=annotations)
        charts_html.append(('max_pain', 'Max Pain & Pin Risk — Expiry Day Behavior', fig_to_div(fig)))

    if 'monthly' in r3:
        mm = r3['monthly']
        months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
        fig = go.Figure()
        fig.add_trace(go.Bar(
            x=[months[int(m)-1] for m in mm['month']],
            y=mm['within_1pct'], name='Within 1% of Max Pain',
            marker=dict(color=C['pe']),
            text=[f"{v:.0f}%" for v in mm['within_1pct']], textposition='outside',
        ))
        fig.update_layout(**make_chart_layout(
            'Max Pain Accuracy by Month (% Expiries Within 1%)',
            'Month', 'Accuracy (%)'))
        charts_html.append(('max_pain', '', fig_to_div(fig)))

    # ── Module 4: OI Analysis ──
    r4 = results.get('oi', {})
    if 'oi_by_dte' in r4:
        oi = r4['oi_by_dte'].sort_values('days_before_expiry', ascending=False)
        fig = go.Figure()
        fig.add_trace(go.Bar(x=oi['days_before_expiry'], y=oi['avg_ce_oi'], name='CE OI',
                              marker=dict(color=C['ce']), opacity=0.8))
        fig.add_trace(go.Bar(x=oi['days_before_expiry'], y=oi['avg_pe_oi'], name='PE OI',
                              marker=dict(color=C['pe']), opacity=0.8))
        fig.update_layout(**make_chart_layout(
            'Average OI Build-up by Days Before Expiry',
            'Days Before Expiry', 'Average OI'), barmode='group')
        fig.update_xaxes(autorange='reversed')
        charts_html.append(('oi', 'OI Build-up & Unwinding — Smart Money Tracking', fig_to_div(fig)))

    if 'yearly_accuracy' in r4:
        ya = r4['yearly_accuracy']
        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=ya['_year'], y=ya['support_acc'], mode='lines+markers',
            name='Support Held', line=dict(color=C['pe'], width=2), marker=dict(size=8)))
        fig.add_trace(go.Scatter(
            x=ya['_year'], y=ya['resist_acc'], mode='lines+markers',
            name='Resistance Held', line=dict(color=C['ce'], width=2), marker=dict(size=8)))
        fig.update_layout(**make_chart_layout(
            'OI-Based Support/Resistance Accuracy by Year',
            'Year', 'Accuracy (%)'))
        charts_html.append(('oi', '', fig_to_div(fig)))

    # ── Module 5: Volatility Crush ──
    r5 = results.get('vol_crush', {})
    if 'crush_series' in r5:
        cs = r5['crush_series']
        fig = go.Figure()
        colors = [C['pe'] if v > 0 else C['ce'] for v in cs['straddle_pnl_pct']]
        fig.add_trace(go.Bar(
            x=cs['expiry_date'], y=cs['straddle_pnl_pct'], name='Straddle P/L %',
            marker=dict(color=colors),
        ))
        fig.add_hline(y=0, line_dash='solid', line_color=C['muted'])
        fig.update_layout(**make_chart_layout(
            'Short Straddle Real P/L (%) — Every Expiry Since 2019',
            'Expiry Date', 'P/L (% of Spot)'))
        charts_html.append(('vol_crush', 'Volatility Crush — Short Straddle Edge', fig_to_div(fig)))

    if 'equity_curve' in r5:
        ec = r5['equity_curve']
        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=ec['expiry_date'], y=ec['cum_pnl'], mode='lines',
            name='Cumulative P/L',
            line=dict(color=C['gold'], width=2.5),
            fill='tozeroy', fillcolor='rgba(255,215,0,0.06)',
        ))
        s5_stats = r5.get('stats', {})
        fig.update_layout(**make_chart_layout(
            f"Short Straddle Equity Curve (Sharpe: {r5.get('sharpe', 'N/A')} | Win Rate: {s5_stats.get('positive_pct', 0):.0f}%)",
            'Expiry Date', 'Cumulative P/L (%)'))
        charts_html.append(('vol_crush', '', fig_to_div(fig)))

    if 'pnl_distribution' in r5:
        fig = go.Figure()
        fig.add_trace(go.Histogram(
            x=r5['pnl_distribution'], nbinsx=60, name='P/L Distribution',
            marker=dict(color=C['vol'], line=dict(color=C['grad2'], width=0.5)),
        ))
        fig.add_vline(x=0, line_dash='solid', line_color=C['ce'], line_width=2)
        fig.update_layout(**make_chart_layout(
            'Short Straddle P/L Distribution (% of Spot per Week)',
            'P/L (%)', 'Frequency'))
        charts_html.append(('vol_crush', '', fig_to_div(fig)))

    # ── Module 6: Day of Week ──
    r6 = results.get('dow', {})
    if 'dow_stats' in r6:
        ds = r6['dow_stats']
        fig = make_subplots(rows=1, cols=2, subplot_titles=(
            'Avg Daily Return by Day', 'Bullish % by Day'))
        colors_dow = [C['spot'], C['pe'], C['vol'], C['oi'], C['ce']]
        fig.add_trace(go.Bar(
            x=ds['dow_name'], y=ds['avg_return'], name='Avg Return %',
            marker=dict(color=colors_dow[:len(ds)]),
            text=[f"{v:.3f}%" for v in ds['avg_return']], textposition='outside',
        ), row=1, col=1)
        fig.add_trace(go.Bar(
            x=ds['dow_name'], y=ds['positive_pct'], name='Bullish %',
            marker=dict(color=colors_dow[:len(ds)]),
            text=[f"{v:.1f}%" for v in ds['positive_pct']], textposition='outside',
        ), row=1, col=2)
        fig.update_layout(**make_chart_layout('Day-of-Week Effects on NIFTY Returns', height=430))
        charts_html.append(('dow', 'Day-of-Week Effects — Calendar Edge', fig_to_div(fig)))

    # ── Module 7: Monthly vs Weekly ──
    r7 = results.get('monthly_weekly', {})
    if 'comparison' in r7 and not r7['comparison'].empty:
        comp = r7['comparison']
        metrics = ['avg_crush', 'avg_mp_dev', 'avg_max_move', 'tail_pct']
        labels = ['Avg Crush %', 'Avg Max Pain Dev %', 'Avg Max Daily Move %', 'Tail Event %']
        fig = make_subplots(rows=1, cols=len(metrics),
                            subplot_titles=labels)
        for i, (m, l) in enumerate(zip(metrics, labels)):
            vals = comp[m].tolist() if m in comp.columns else [0, 0]
            fig.add_trace(go.Bar(
                x=comp['label'], y=vals, name=l,
                marker=dict(color=[C['oi'], C['spot']]),
                text=[f"{v:.1f}" for v in vals], textposition='outside',
                showlegend=False,
            ), row=1, col=i+1)
        fig.update_layout(**make_chart_layout('Monthly vs Weekly Expiry — Head to Head', height=420))
        fig.update_xaxes(tickangle=20, tickfont=dict(size=9))
        charts_html.append(('monthly_weekly', 'Monthly vs Weekly Expiry Comparison', fig_to_div(fig)))

    # ── Module 8: Tail Risk ──
    r8 = results.get('tail', {})
    if 'tail_timeline' in r8:
        tt = r8['tail_timeline']
        fig = go.Figure()
        pos = tt[tt['spot_change_pct'] > 0]
        neg = tt[tt['spot_change_pct'] < 0]
        fig.add_trace(go.Scatter(
            x=pos['date'], y=pos['spot_change_pct'],
            mode='markers', name='Positive Tail',
            marker=dict(color=C['pe'], size=8, symbol='triangle-up'),
        ))
        fig.add_trace(go.Scatter(
            x=neg['date'], y=neg['spot_change_pct'],
            mode='markers', name='Negative Tail',
            marker=dict(color=C['ce'], size=8, symbol='triangle-down'),
        ))
        fig.add_hline(y=3, line_dash='dash', line_color=C['pe'], opacity=0.5)
        fig.add_hline(y=-3, line_dash='dash', line_color=C['ce'], opacity=0.5)
        fig.update_layout(**make_chart_layout(
            'Tail Events Timeline (|Daily Move| > 2%)',
            'Date', 'Daily Return (%)'))
        charts_html.append(('tail', 'Tail Risk & Black Swan Detection', fig_to_div(fig)))

    if 'tail_by_month' in r8:
        tbm = r8['tail_by_month']
        months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
        fig = go.Figure()
        fig.add_trace(go.Bar(
            x=[months[int(m)-1] for m in tbm['month']],
            y=tbm['count'], name='Tail Events',
            marker=dict(color=C['ce'], line=dict(color=C['oi'], width=1)),
        ))
        fig.update_layout(**make_chart_layout(
            'Tail Events by Month — When to Be Careful',
            'Month', 'Number of Tail Events'))
        charts_html.append(('tail', '', fig_to_div(fig)))

    # ── Assemble full HTML ──
    _build_html(charts_html, results, daily_df, expiry_df)


def _build_html(charts_html, results, daily_df, expiry_df):
    """Build the final HTML file."""

    # Key metrics for hero cards
    r1 = results.get('theta', {})
    r3 = results.get('max_pain', {})
    r4 = results.get('oi', {})
    r5 = results.get('vol_crush', {})
    r8 = results.get('tail', {})

    weekly_expiries = len(expiry_df[expiry_df['expiry_date'] >= WEEKLY_START])
    total_days = len(daily_df)
    date_range_start = daily_df['date'].min().strftime('%b %Y') if not daily_df.empty else 'N/A'
    date_range_end = daily_df['date'].max().strftime('%b %Y') if not daily_df.empty else 'N/A'

    metrics = [
        ('Weekly Expiries', f"{weekly_expiries}", 'Analyzed since Feb 2019', C['spot']),
        ('Trading Days', f"{total_days:,}", f"{date_range_start} → {date_range_end}", C['vol']),
        ('Avg Straddle Crush', f"{r1.get('avg_total_crush', 0):.1f}%",
         f"Median: {r1.get('median_total_crush', 0):.1f}%", C['pe']),
        ('Max Pain Within 1%', f"{r3.get('overall_stats', {}).get('within_1pct', 0):.1f}%",
         f"Median Dev: {r3.get('overall_stats', {}).get('median_dev', 0):.2f}%", C['gold']),
        ('OI S/R Accuracy', f"{r4.get('both_held', 0):.1f}%",
         f"Support: {r4.get('support_accuracy', 0):.0f}% | Resist: {r4.get('resistance_accuracy', 0):.0f}%", C['oi']),
        ('Straddle Sharpe', f"{r5.get('sharpe', 0)}", 
         f"Win Rate: {r5.get('stats', {}).get('positive_pct', 0):.0f}%", C['grad1']),
        ('Tail Days', f"{r8.get('tail_day_pct', 0):.1f}%",
         f"{r8.get('tail_day_count', 0)} events / {r8.get('total_days', 0)} days", C['ce']),
        ('Return Kurtosis', f"{r8.get('return_distribution', {}).get('kurtosis', 0):.1f}",
         f"Skew: {r8.get('return_distribution', {}).get('skew', 0):.2f} (fat tails)", C['muted']),
    ]

    # Section organization
    sections = {
        'theta': {'icon': '📉', 'title': 'Module 1 — Theta Decay Analysis', 'color': C['spot']},
        'pcr': {'icon': '📊', 'title': 'Module 2 — PCR Reversal Signals', 'color': C['vol']},
        'max_pain': {'icon': '🎯', 'title': 'Module 3 — Max Pain & Pin Risk', 'color': C['grad1']},
        'oi': {'icon': '🏗️', 'title': 'Module 4 — OI Build-up & Unwinding', 'color': C['oi']},
        'vol_crush': {'icon': '💥', 'title': 'Module 5 — Volatility Crush', 'color': C['pe']},
        'dow': {'icon': '📅', 'title': 'Module 6 — Day-of-Week Effects', 'color': C['gold']},
        'monthly_weekly': {'icon': '🔄', 'title': 'Module 7 — Monthly vs Weekly', 'color': C['spot']},
        'tail': {'icon': '🦢', 'title': 'Module 8 — Tail Risk Detection', 'color': C['ce']},
    }

    # Build findings for each module
    findings = {}

    # Module 1 findings
    f1 = []
    if 'daily_theta' in r1 and not r1['daily_theta'].empty:
        dt = r1['daily_theta']
        max_decay_row = dt.loc[dt['decay_pct'].idxmax()]
        f1.append(f"⚡ Fastest theta decay: Day {int(max_decay_row['from_day'])} → Day {int(max_decay_row['to_day'])} before expiry ({max_decay_row['decay_pct']:.1f}% of premium)")
    f1.append(f"📊 Average total straddle crush: {r1.get('avg_total_crush', 0):.1f}% (Median: {r1.get('median_total_crush', 0):.1f}%)")
    if 'monthly_crush' in r1:
        best_month_idx = r1['monthly_crush']['avg_crush'].idxmax()
        best_month = r1['monthly_crush'].iloc[best_month_idx]
        months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
        f1.append(f"🏆 Best month for selling: {months[int(best_month['month'])-1]} (avg crush {best_month['avg_crush']:.1f}%)")
    findings['theta'] = f1

    # Module 2 findings
    r2 = results.get('pcr', {})
    f2 = []
    if 'regimes' in r2 and not r2['regimes'].empty:
        rg = r2['regimes']
        for _, row in rg.iterrows():
            if 'Extreme' in row['regime']:
                f2.append(f"🔔 {row['regime']}: Next-day avg return = {row['avg_next_return']:.3f}%, Bullish {row['bullish_pct']:.0f}% (n={row['count']})")
    if 'pcr_stats' in r2:
        ps = r2['pcr_stats']
        f2.append(f"📈 PCR (OI) Distribution: Mean={ps['mean']:.2f}, Median={ps['median']:.2f}, Std={ps['std']:.2f}")
    findings['pcr'] = f2

    # Module 3 findings
    f3 = []
    s3 = r3.get('overall_stats', {})
    f3.append(f"🎯 NIFTY closes within 0.5% of Max Pain: {s3.get('within_05pct', 0):.1f}% of expiries")
    f3.append(f"🎯 Within 1.0%: {s3.get('within_1pct', 0):.1f}% | Within 2.0%: {s3.get('within_2pct', 0):.1f}%")
    f3.append(f"📊 Median deviation from Max Pain: {s3.get('median_dev', 0):.2f}%")
    findings['max_pain'] = f3

    # Module 4 findings
    f4 = []
    f4.append(f"🏗️ OI-based Support held: {r4.get('support_accuracy', 0):.1f}% of the time")
    f4.append(f"🏗️ OI-based Resistance held: {r4.get('resistance_accuracy', 0):.1f}% of the time")
    f4.append(f"📊 Both S/R held (range-bound): {r4.get('both_held', 0):.1f}% of expiry cycles")
    findings['oi'] = f4

    # Module 5 findings
    s5 = r5.get('stats', {})
    f5 = []
    f5.append(f"💰 Avg weekly short straddle P/L: {s5.get('mean_pnl_pct', 0):.3f}% of spot (Median: {s5.get('median_pnl_pct', 0):.3f}%)")
    f5.append(f"✅ Win rate (P/L > 0): {s5.get('positive_pct', 0):.0f}% | Premium crush > 50%: {s5.get('above50_pct', 0):.0f}%")
    f5.append(f"📈 Strategy Sharpe Ratio: {r5.get('sharpe', 0)} | Max weekly loss: {s5.get('max_loss_pct', 0):.2f}%")
    f5.append(f"📊 Avg premium crush: {s5.get('mean_crush', 0):.1f}% (time value decay)")
    findings['vol_crush'] = f5

    # Module 6 findings
    r6 = results.get('dow', {})
    f6 = []
    if 'dow_stats' in r6:
        ds = r6['dow_stats']
        best_day = ds.loc[ds['avg_return'].idxmax()]
        worst_day = ds.loc[ds['avg_return'].idxmin()]
        f6.append(f"🟢 Best day: {best_day['dow_name']} (avg return {best_day['avg_return']:.3f}%, bullish {best_day['positive_pct']:.0f}%)")
        f6.append(f"🔴 Worst day: {worst_day['dow_name']} (avg return {worst_day['avg_return']:.3f}%, bullish {worst_day['positive_pct']:.0f}%)")
    if 'expiry_day_stats' in r6:
        es = r6['expiry_day_stats']
        f6.append(f"📅 Expiry day: avg return {es['avg_return']:.3f}%, volatility (std) {es['std_return']:.3f}%")
    findings['dow'] = f6

    # Module 7 findings
    r7 = results.get('monthly_weekly', {})
    f7 = []
    if 'monthly' in r7 and 'weekly' in r7:
        m = r7['monthly']
        w = r7['weekly']
        if m and w:
            f7.append(f"📊 Monthly expiry crush: {m.get('avg_crush', 0):.1f}% vs Weekly: {w.get('avg_crush', 0):.1f}%")
            f7.append(f"🎯 Monthly Max Pain dev: {m.get('avg_mp_dev', 0):.2f}% vs Weekly: {w.get('avg_mp_dev', 0):.2f}%")
            f7.append(f"⚡ Monthly tail events: {m.get('tail_pct', 0):.1f}% vs Weekly: {w.get('tail_pct', 0):.1f}%")
    findings['monthly_weekly'] = f7

    # Module 8 findings
    f8 = []
    rd = r8.get('return_distribution', {})
    f8.append(f"🦢 Tail days (|move| > 2%): {r8.get('tail_day_count', 0)} ({r8.get('tail_day_pct', 0):.1f}% of all trading days)")
    f8.append(f"💀 Extreme days (|move| > 3%): {r8.get('extreme_count', 0)}")
    f8.append(f"📊 Return distribution: Kurtosis={rd.get('kurtosis', 0):.1f} (normal=3), Skew={rd.get('skew', 0):.2f}")
    f8.append(f"⚠️ Straddle blowup weeks (crush < -20%): {r8.get('straddle_blowup_pct', 0):.1f}%")
    if 'worst_days' in r8:
        wd = r8['worst_days']
        if not wd.empty:
            worst = wd.iloc[0]
            f8.append(f"📉 Worst single day: {worst['date'].strftime('%d-%b-%Y')} ({worst['spot_change_pct']:.2f}%)")
    findings['tail'] = f8

    # Build HTML
    metrics_html = ""
    for title, value, subtitle, color in metrics:
        metrics_html += f'''
        <div class="metric-card">
            <div class="metric-value" style="color:{color}">{value}</div>
            <div class="metric-title">{title}</div>
            <div class="metric-subtitle">{subtitle}</div>
        </div>'''

    sections_html = ""
    current_section = None
    for sec_key, sec_title, chart_div in charts_html:
        sec_info = sections.get(sec_key, {})
        if sec_key != current_section:
            if current_section is not None:
                sections_html += "</div></section>"
            current_section = sec_key

            # Add findings
            findings_html = ""
            for f in findings.get(sec_key, []):
                findings_html += f'<div class="finding">{f}</div>'

            sections_html += f'''
            <section class="module-section" id="{sec_key}">
                <div class="section-header">
                    <span class="section-icon">{sec_info.get("icon", "📊")}</span>
                    <h2 style="border-left: 3px solid {sec_info.get('color', C['spot'])}; padding-left: 12px;">
                        {sec_info.get("title", sec_title)}</h2>
                </div>
                <div class="findings-box">{findings_html}</div>
                <div class="charts-container">
            '''
        sections_html += f'<div class="chart-wrapper">{chart_div}</div>'

    if current_section is not None:
        sections_html += "</div></section>"

    # Final actionable summary
    action_items = []
    if findings.get('theta'):
        action_items.extend(findings['theta'][:2])
    if findings.get('pcr'):
        action_items.extend(findings['pcr'][:1])
    if findings.get('max_pain'):
        action_items.extend(findings['max_pain'][:1])
    if findings.get('vol_crush'):
        action_items.extend(findings['vol_crush'][:2])
    if findings.get('dow'):
        action_items.extend(findings['dow'][:2])
    if findings.get('tail'):
        action_items.extend(findings['tail'][:2])

    action_html = ''.join(f'<div class="action-item">{a}</div>' for a in action_items)

    html = f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>NIFTY Quant Analysis Dashboard</title>
<script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800&display=swap');

* {{ margin: 0; padding: 0; box-sizing: border-box; }}
body {{
    font-family: 'Inter', 'Segoe UI', system-ui, sans-serif;
    background: {C['bg']};
    color: {C['text']};
    line-height: 1.6;
    min-height: 100vh;
}}

/* ── Header ── */
.dashboard-header {{
    background: linear-gradient(135deg, #0d1117 0%, #161b22 50%, #1a1f2e 100%);
    border-bottom: 1px solid {C['border']};
    padding: 40px 40px 30px;
    position: relative;
    overflow: hidden;
}}
.dashboard-header::before {{
    content: '';
    position: absolute;
    top: 0; left: 0; right: 0; bottom: 0;
    background: linear-gradient(135deg, rgba(99,102,241,0.05) 0%, rgba(139,92,246,0.05) 50%, rgba(88,166,255,0.03) 100%);
    pointer-events: none;
}}
.header-content {{ position: relative; z-index: 1; max-width: 1400px; margin: 0 auto; }}
.header-title {{
    font-size: 32px; font-weight: 800; letter-spacing: -0.5px;
    background: linear-gradient(135deg, {C['white']} 0%, {C['spot']} 100%);
    -webkit-background-clip: text; -webkit-text-fill-color: transparent;
    background-clip: text; margin-bottom: 6px;
}}
.header-subtitle {{ color: {C['muted']}; font-size: 14px; font-weight: 400; }}
.header-badge {{
    display: inline-block; background: rgba(88,166,255,0.1);
    border: 1px solid rgba(88,166,255,0.2); border-radius: 6px;
    padding: 4px 12px; font-size: 12px; color: {C['spot']};
    margin-top: 10px; font-weight: 500;
}}

/* ── Metrics Grid ── */
.metrics-grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 16px; max-width: 1400px; margin: -20px auto 30px;
    padding: 0 40px; position: relative; z-index: 2;
}}
.metric-card {{
    background: {C['card']}; border: 1px solid {C['border']};
    border-radius: 12px; padding: 20px; text-align: center;
    transition: transform 0.2s, border-color 0.2s;
    backdrop-filter: blur(10px);
}}
.metric-card:hover {{
    transform: translateY(-2px); border-color: rgba(88,166,255,0.3);
}}
.metric-value {{ font-size: 28px; font-weight: 700; margin-bottom: 4px; }}
.metric-title {{ font-size: 12px; font-weight: 600; color: {C['muted']}; text-transform: uppercase; letter-spacing: 0.5px; }}
.metric-subtitle {{ font-size: 11px; color: {C['muted']}; margin-top: 6px; opacity: 0.7; }}

/* ── Sections ── */
.main-content {{ max-width: 1400px; margin: 0 auto; padding: 0 40px 60px; }}
.module-section {{
    margin-bottom: 48px; background: {C['card']};
    border: 1px solid {C['border']}; border-radius: 16px;
    padding: 32px; overflow: hidden;
}}
.section-header {{
    display: flex; align-items: center; gap: 12px; margin-bottom: 20px;
}}
.section-icon {{ font-size: 28px; }}
.section-header h2 {{
    font-size: 20px; font-weight: 700; color: {C['white']};
}}
.findings-box {{
    background: rgba(13,17,23,0.5); border: 1px solid rgba(48,54,61,0.4);
    border-radius: 10px; padding: 16px 20px; margin-bottom: 24px;
}}
.finding {{
    font-size: 13px; color: {C['text']}; padding: 5px 0;
    border-bottom: 1px solid rgba(48,54,61,0.2);
}}
.finding:last-child {{ border-bottom: none; }}

.charts-container {{ display: grid; gap: 20px; }}
.chart-wrapper {{
    background: rgba(13,17,23,0.3); border: 1px solid rgba(48,54,61,0.3);
    border-radius: 10px; padding: 16px; overflow: hidden;
}}

/* ── Summary ── */
.summary-section {{
    background: linear-gradient(135deg, rgba(99,102,241,0.05) 0%, rgba(139,92,246,0.08) 100%);
    border: 1px solid rgba(99,102,241,0.2); border-radius: 16px;
    padding: 32px; margin-top: 20px;
}}
.summary-section h2 {{
    font-size: 22px; font-weight: 700; color: {C['gold']};
    margin-bottom: 20px; text-align: center;
}}
.action-item {{
    font-size: 13px; padding: 8px 0;
    border-bottom: 1px solid rgba(48,54,61,0.3);
}}
.action-item:last-child {{ border-bottom: none; }}

/* ── Nav ── */
.nav-bar {{
    position: sticky; top: 0; z-index: 100;
    background: rgba(13,17,23,0.95); backdrop-filter: blur(12px);
    border-bottom: 1px solid {C['border']};
    padding: 10px 40px; display: flex; gap: 8px;
    overflow-x: auto; white-space: nowrap;
}}
.nav-link {{
    color: {C['muted']}; text-decoration: none; font-size: 12px;
    font-weight: 500; padding: 6px 14px; border-radius: 6px;
    border: 1px solid transparent; transition: all 0.2s;
}}
.nav-link:hover {{
    color: {C['spot']}; border-color: rgba(88,166,255,0.3);
    background: rgba(88,166,255,0.05);
}}

/* ── Footer ── */
.footer {{
    text-align: center; padding: 30px; color: {C['muted']};
    font-size: 12px; border-top: 1px solid {C['border']};
}}

/* ── Scrollbar ── */
::-webkit-scrollbar {{ width: 8px; height: 8px; }}
::-webkit-scrollbar-track {{ background: {C['bg']}; }}
::-webkit-scrollbar-thumb {{ background: {C['border']}; border-radius: 4px; }}
::-webkit-scrollbar-thumb:hover {{ background: {C['muted']}; }}
</style>
</head>
<body>

<div class="dashboard-header">
    <div class="header-content">
        <div class="header-title">NIFTY Quant Analysis Dashboard</div>
        <div class="header-subtitle">Citadel / Jane Street Style Systematic Pattern Analysis</div>
        <span class="header-badge">📊 {len(daily_df):,} Trading Days &nbsp;|&nbsp; 📅 {weekly_expiries} Weekly Expiries &nbsp;|&nbsp; 📈 {date_range_start} → {date_range_end}</span>
    </div>
</div>

<nav class="nav-bar">
    <a class="nav-link" href="#theta">📉 Theta</a>
    <a class="nav-link" href="#pcr">📊 PCR</a>
    <a class="nav-link" href="#max_pain">🎯 Max Pain</a>
    <a class="nav-link" href="#oi">🏗️ OI</a>
    <a class="nav-link" href="#vol_crush">💥 Vol Crush</a>
    <a class="nav-link" href="#dow">📅 Day of Week</a>
    <a class="nav-link" href="#monthly_weekly">🔄 Monthly vs Weekly</a>
    <a class="nav-link" href="#tail">🦢 Tail Risk</a>
    <a class="nav-link" href="#summary">🎯 Summary</a>
</nav>

<div class="metrics-grid">{metrics_html}</div>

<div class="main-content">
    {sections_html}

    <section class="summary-section" id="summary">
        <h2>🎯 Actionable Trading Signals — Key Takeaways</h2>
        {action_html}
    </section>
</div>

<div class="footer">
    Generated on {datetime.now().strftime('%d %b %Y, %H:%M:%S')} &nbsp;|&nbsp;
    NIFTY Option Chain Quant Analysis &nbsp;|&nbsp;
    Data: {date_range_start} → {date_range_end}
</div>

</body>
</html>'''

    os.makedirs(REPORTS_DIR, exist_ok=True)
    with open(OUTPUT_HTML, 'w', encoding='utf-8') as f:
        f.write(html)
    print(f"\n✅ Dashboard saved: {OUTPUT_HTML}")
    print(f"   Open in browser to view interactive charts.")


# ============================================================
# MAIN
# ============================================================

def main():
    print("=" * 60)
    print("  NIFTY Option Chain — Quant-Grade Pattern Analysis")
    print("  Citadel / Jane Street Style Systematic Analysis")
    print("=" * 60)

    t0 = time.time()

    # Load/process data
    daily_df, expiry_df = load_data()

    # Run all analysis modules
    results = {}
    results['theta'] = module_theta_decay(daily_df, expiry_df)
    results['pcr'] = module_pcr(daily_df, expiry_df)
    results['max_pain'] = module_max_pain(daily_df, expiry_df)
    results['oi'] = module_oi_analysis(daily_df, expiry_df)
    results['vol_crush'] = module_vol_crush(daily_df, expiry_df)
    results['dow'] = module_day_of_week(daily_df, expiry_df)
    results['monthly_weekly'] = module_monthly_vs_weekly(daily_df, expiry_df)
    results['tail'] = module_tail_risk(daily_df, expiry_df)

    # Generate dashboard
    generate_dashboard(daily_df, expiry_df, results)

    elapsed = time.time() - t0
    print(f"\n⏱️ Total time: {elapsed:.1f}s")
    print("🚀 Analysis complete!")


if __name__ == '__main__':
    main()
