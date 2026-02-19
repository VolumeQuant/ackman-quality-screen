# Ackman Quality Screen

Bill Ackman의 8대 투자 원칙(8 Commandments)을 정량화한 **S&P 500 품질 스크리너**.

매주 월요일 자동 실행 → 품질 Top 20 → 포트폴리오 8종목 → 텔레그램 발송

## Ackman's 8 Commandments

| # | Principle | How We Measure |
|---|-----------|----------------|
| 1 | Simple & Predictable | AI qualitative analysis (Gemini) |
| 2 | FCF Generative | FCF Yield, FCF Margin |
| 3 | Dominant Market Position | S&P 500 membership, Market Cap > $5B |
| 4 | High Barriers to Entry | Operating Margin > 5%, Gross Margin |
| 5 | High Return on Capital | ROE > 0% |
| 6 | Limited Extrinsic Risk | Beta, Energy/Utilities excluded |
| 7 | Strong Balance Sheet | D/E < 3.0, Current Ratio |
| 8 | Excellent Management | AI qualitative analysis (Gemini) |

## Quality Score

6-factor z-score weighted composite:

| Factor | Weight | Higher is Better? |
|--------|--------|-------------------|
| FCF Yield | 25% | Yes |
| ROE | 20% | Yes |
| Balance Sheet | 20% | Lower D/E = Better |
| Operating Margin | 15% | Yes |
| Revenue Growth | 10% | Yes |
| EV/EBITDA | 10% | Lower = Cheaper |

## Hard Filters

- FCF > 0
- ROE > 0
- Debt/Equity < 3.0x
- Market Cap > $5B
- Operating Margin > 5%

## Tech Stack

- Python 3.11 + pandas + yfinance
- SQLite for data persistence
- Gemini 2.5 Flash for AI analysis
- Telegram Bot for delivery
- GitHub Actions for weekly automation

## Setup

1. Clone this repo
2. `pip install -r requirements.txt`
3. Create `config.json` with your Telegram bot token
4. `python quality_screener.py`

## License

MIT
