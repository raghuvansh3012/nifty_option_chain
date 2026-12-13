# BANKNIFTY Option Chain — Dataset Documentation

## Folder Layout

```text
banknifty_option_chain/
├── README.md
├── readme/
│   └── README.md
├── summary.csv
├── FY_2019-20/
│   └── YYYY-MM-DD_Expiry_NNNN/
│       └── YYYY-MM-DD_banknifty_options.csv
├── ...
└── FY_2026-27/
```

## CSV Schema

Each `YYYY-MM-DD_banknifty_options.csv` contains normalized NSE F&O Bhavcopy columns for `BANKNIFTY` options (`OPTIDX` / `IDO`):

| Column | Description |
|---|---|
| `SYMBOL` | `BANKNIFTY` |
| `EXPIRY_DT` | Option contract expiry date (`DD-MMM-YYYY` legacy or `YYYY-MM-DD` UDiFF) |
| `STRIKE_PR` | Strike price |
| `OPTION_TYP` | `CE` (Call) or `PE` (Put) |
| `OPEN`, `HIGH`, `LOW`, `CLOSE` | Daily OHLC option prices |
| `SETTLE_PR` | Exchange settlement price |
| `CONTRACTS` | Total contracts traded |
| `VAL_INLAKH` | Turnover value (INR Lakhs in legacy format / UDiFF `TTLTRFVAL`) |
| `OPEN_INT` | Open interest |
| `CHG_IN_OI` | Change in open interest |
| `TIMESTAMP` | Trading date |

## Expiry Grouping Rules

1. Every trading day's rows are inspected for all `EXPIRY_DT >= trade_date`.
2. The minimum active expiry date defines the cycle folder (`YYYY-MM-DD_Expiry_NNNN`) inside its corresponding Financial Year (`FY_YYYY-YY`, April–March).
3. Holiday-shifted expiries and exchange-wide expiry day transitions (Thursday -> Wednesday -> monthly-only -> Tuesday) are preserved accurately without hardcoded weekday assumptions.
