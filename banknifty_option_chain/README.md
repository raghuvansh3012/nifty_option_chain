# BANKNIFTY Historical Option Chain Dataset (FY 2019-20 to FY 2026-27)

Daily NSE `BANKNIFTY` index option chain dataset (`2019-04-01` through `2026-12-11`), organized by Indian Financial Year and dynamic expiry cycle (`YYYY-MM-DD_Expiry_NNNN`).

## Dataset Summary

- **Coverage:** `2019-04-01` to `2026-12-11` (`1,898` trading days, `0` missing gaps > 5 calendar days)
- **Total Size:** `237.25 MB`
- **Metadata:** [summary.csv](summary.csv) and [readme/README.md](readme/README.md)

| Financial Year | Expiry Cycles | Trading Days (CSVs) | Size |
|---|---:|---:|---:|
| `FY_2019-20` | 52 | 242 | 26.74 MB |
| `FY_2020-21` | 52 | 248 | 42.21 MB |
| `FY_2021-22` | 53 | 250 | 45.14 MB |
| `FY_2022-23` | 52 | 248 | 31.20 MB |
| `FY_2023-24` | 54 | 243 | 28.06 MB |
| `FY_2024-25` | 39 | 247 | 27.38 MB |
| `FY_2025-26` | 12 | 247 | 20.33 MB |
| `FY_2026-27` | 9 | 173 | 16.17 MB |

## Dynamic Expiry Organization

Each daily CSV (`YYYY-MM-DD_banknifty_options.csv`) is placed inside the expiry folder matching the nearest active `EXPIRY_DT >= trade_date` from the NSE Bhavcopy, automatically capturing:
- Thursday weekly expiries (Apr 2019 – Sep 2023)
- Wednesday weekly & Thursday monthly transition (Sep 2023 – Nov 2024)
- Discontinuation of weekly expiries in Nov 2024 and monthly expiry day shifts (Wednesday / Thursday / Tuesday + market-holiday preponements)

See [readme/README.md](readme/README.md) for schema details and file naming conventions.
