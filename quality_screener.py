"""
Ackman Quality Screen v1.0
Bill Ackman의 8대 투자 원칙 기반 S&P 500 품질 스크리너

매주 월요일 실행 → 품질 Top 20 → 포트폴리오 8종목 → 텔레그램 발송
"""
import sys
import io
import os
import json
import sqlite3
import time
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

# Windows 한글 출력
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')

import pandas as pd
import numpy as np

try:
    import pytz
    HAS_PYTZ = True
except ImportError:
    HAS_PYTZ = False

# ============================================================
# 상수 & 설정
# ============================================================

PROJECT_ROOT = Path(__file__).parent
DB_PATH = PROJECT_ROOT / 'ackman_quality.db'
CONFIG_PATH = PROJECT_ROOT / 'config.json'

# 제외 섹터 (Ackman Principle #6: 외부 리스크 제한)
EXCLUDED_SECTORS = {'Energy', 'Utilities'}

# 하드 필터 기준
HARD_FILTER = {
    'fcf_min': 0,             # FCF > 0
    'roe_min': 0,             # ROE > 0
    'de_max': 3.0,            # D/E < 3.0 (ratio, not percentage)
    'market_cap_min': 5e9,    # $5B+
    'op_margin_min': 0.05,    # 5%+
}

# 품질 스코어 가중치
QUALITY_WEIGHTS = {
    'fcf_yield': 0.25,
    'roe': 0.20,
    'balance': 0.20,
    'margin': 0.15,
    'rev_growth': 0.10,
    'valuation': 0.10,
}

DEFAULT_CONFIG = {
    "git_enabled": True,
    "git_remote": "origin",
    "git_branch": "main",
    "telegram_enabled": False,
    "telegram_bot_token": "",
    "telegram_private_id": "",
    "gemini_api_key": "",
}


def log(msg, level="INFO"):
    """로그 출력"""
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"[{ts}] [{level}] {msg}")


# ============================================================
# 설정 로드
# ============================================================

def load_config():
    """설정 로드: config.json → 환경변수 오버라이드"""
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            config = json.load(f)
    else:
        config = DEFAULT_CONFIG.copy()

    # 환경변수 오버라이드 (GitHub Actions)
    if os.environ.get('TELEGRAM_BOT_TOKEN_AQ'):
        config['telegram_bot_token'] = os.environ['TELEGRAM_BOT_TOKEN_AQ']
        config['telegram_enabled'] = True
    if os.environ.get('TELEGRAM_PRIVATE_ID_AQ'):
        config['telegram_private_id'] = os.environ['TELEGRAM_PRIVATE_ID_AQ']
    if os.environ.get('GEMINI_API_KEY'):
        config['gemini_api_key'] = os.environ['GEMINI_API_KEY']

    config['is_github_actions'] = bool(os.environ.get('GITHUB_ACTIONS'))
    config['db_path'] = str(DB_PATH)
    return config


# ============================================================
# 데이터베이스
# ============================================================

def init_database():
    """SQLite DB 초기화"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS quality_screening (
            date TEXT NOT NULL,
            ticker TEXT NOT NULL,
            short_name TEXT,
            sector TEXT,
            industry TEXT,
            market_cap REAL,
            price REAL,
            free_cashflow REAL,
            fcf_yield REAL,
            fcf_margin REAL,
            roe REAL,
            roa REAL,
            operating_margin REAL,
            gross_margin REAL,
            debt_to_equity REAL,
            net_debt_ebitda REAL,
            current_ratio REAL,
            total_debt REAL,
            total_cash REAL,
            revenue_growth REAL,
            earnings_growth REAL,
            ev_ebitda REAL,
            beta REAL,
            quality_score REAL,
            quality_rank INTEGER,
            PRIMARY KEY (date, ticker)
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS portfolio_log (
            date TEXT NOT NULL,
            ticker TEXT NOT NULL,
            action TEXT,
            weight REAL,
            quality_score REAL,
            quality_rank INTEGER,
            entry_date TEXT,
            price REAL,
            PRIMARY KEY (date, ticker)
        )
    ''')
    conn.commit()
    conn.close()
    log("DB 초기화 완료")


def save_to_db(df, today_str):
    """품질 스크리닝 결과 DB 저장"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    saved = 0
    for _, row in df.iterrows():
        cursor.execute('''
            INSERT INTO quality_screening
            (date, ticker, short_name, sector, industry, market_cap, price,
             free_cashflow, fcf_yield, fcf_margin, roe, roa,
             operating_margin, gross_margin, debt_to_equity,
             net_debt_ebitda, current_ratio, total_debt, total_cash,
             revenue_growth, earnings_growth, ev_ebitda, beta,
             quality_score, quality_rank)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(date, ticker) DO UPDATE SET
                quality_score=excluded.quality_score,
                quality_rank=excluded.quality_rank,
                price=excluded.price,
                market_cap=excluded.market_cap,
                free_cashflow=excluded.free_cashflow,
                fcf_yield=excluded.fcf_yield,
                roe=excluded.roe,
                operating_margin=excluded.operating_margin,
                debt_to_equity=excluded.debt_to_equity,
                ev_ebitda=excluded.ev_ebitda,
                beta=excluded.beta,
                revenue_growth=excluded.revenue_growth
        ''', (
            today_str, row['ticker'], row.get('short_name', ''),
            row.get('sector', ''), row.get('industry', ''),
            row.get('market_cap'), row.get('price'),
            row.get('free_cashflow'), row.get('fcf_yield'), row.get('fcf_margin'),
            row.get('roe'), row.get('roa'),
            row.get('operating_margin'), row.get('gross_margin'),
            row.get('debt_to_equity'), row.get('net_debt_ebitda'),
            row.get('current_ratio'), row.get('total_debt'), row.get('total_cash'),
            row.get('revenue_growth'), row.get('earnings_growth'),
            row.get('ev_ebitda'), row.get('beta'),
            row.get('quality_score'), row.get('quality_rank'),
        ))
        saved += 1

    conn.commit()
    conn.close()
    log(f"DB 저장 완료: {saved}개 종목")


# ============================================================
# S&P 500 유니버스
# ============================================================

def fetch_sp500_universe():
    """S&P 500 종목 목록 (Energy/Utilities 제외)"""
    log("S&P 500 유니버스 수집 중...")
    import urllib.request
    url = 'https://en.wikipedia.org/wiki/List_of_S%26P_500_companies'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        html_content = resp.read().decode('utf-8')
    tables = pd.read_html(io.StringIO(html_content))
    table = tables[0]

    tickers = []
    excluded = 0
    for _, row in table.iterrows():
        ticker = str(row['Symbol']).replace('.', '-')  # BRK.B → BRK-B
        sector = row.get('GICS Sector', '')
        if sector in EXCLUDED_SECTORS:
            excluded += 1
            continue
        tickers.append({
            'ticker': ticker,
            'company': row.get('Security', ticker),
            'sector': sector,
            'sub_industry': row.get('GICS Sub-Industry', ''),
        })

    log(f"유니버스: {len(tickers)}개 (제외: {excluded}개 — Energy/Utilities)")
    return tickers


# ============================================================
# yfinance 데이터 수집
# ============================================================

def collect_quality_data(universe):
    """yfinance .info에서 품질 지표 수집"""
    import yfinance as yf

    log(f"품질 데이터 수집 시작: {len(universe)}개 종목")
    results = []
    errors = []

    for i, t_info in enumerate(universe):
        ticker = t_info['ticker']
        if (i + 1) % 50 == 0:
            log(f"  수집 진행: {i+1}/{len(universe)}")

        try:
            info = yf.Ticker(ticker).info
            if not info or not info.get('marketCap'):
                errors.append((ticker, 'no data'))
                continue

            results.append({
                'ticker': ticker,
                'short_name': info.get('shortName', ticker),
                'sector': t_info['sector'],
                'industry': t_info['sub_industry'],
                'market_cap': info.get('marketCap'),
                'price': info.get('currentPrice') or info.get('regularMarketPrice'),
                # FCF
                'free_cashflow': info.get('freeCashflow'),
                'operating_cashflow': info.get('operatingCashflow'),
                # Profitability
                'roe': info.get('returnOnEquity'),
                'roa': info.get('returnOnAssets'),
                'operating_margin': info.get('operatingMargins'),
                'gross_margin': info.get('grossMargins'),
                'profit_margin': info.get('profitMargins'),
                # Balance Sheet
                'debt_to_equity': info.get('debtToEquity'),  # yfinance: percentage (150 = 1.5x)
                'total_debt': info.get('totalDebt'),
                'total_cash': info.get('totalCash'),
                'current_ratio': info.get('currentRatio'),
                # Growth
                'revenue_growth': info.get('revenueGrowth'),
                'earnings_growth': info.get('earningsGrowth'),
                # Valuation
                'enterprise_value': info.get('enterpriseValue'),
                'ebitda': info.get('ebitda'),
                'total_revenue': info.get('totalRevenue'),
                # Risk
                'beta': info.get('beta'),
            })

        except Exception as e:
            errors.append((ticker, str(e)[:50]))
            continue

    log(f"수집 완료: {len(results)}/{len(universe)} (실패 {len(errors)})")
    if errors and len(errors) <= 10:
        log(f"  실패: {', '.join(t for t, _ in errors)}")
    return pd.DataFrame(results), errors


# ============================================================
# 지표 계산
# ============================================================

def calculate_derived_metrics(df):
    """파생 지표 계산"""
    # D/E ratio: yfinance는 percentage로 반환 (150 = 1.5x)
    df['debt_to_equity_ratio'] = df['debt_to_equity'].apply(
        lambda x: x / 100.0 if pd.notna(x) else None
    )

    # FCF Yield = freeCashflow / marketCap
    df['fcf_yield'] = df.apply(
        lambda r: r['free_cashflow'] / r['market_cap']
        if pd.notna(r.get('free_cashflow')) and r.get('market_cap', 0) > 0
        else None, axis=1
    )

    # FCF Margin = freeCashflow / totalRevenue
    df['fcf_margin'] = df.apply(
        lambda r: r['free_cashflow'] / r['total_revenue']
        if pd.notna(r.get('free_cashflow')) and r.get('total_revenue', 0) > 0
        else None, axis=1
    )

    # Net Debt/EBITDA
    df['net_debt_ebitda'] = df.apply(
        lambda r: ((r.get('total_debt') or 0) - (r.get('total_cash') or 0)) / r['ebitda']
        if pd.notna(r.get('ebitda')) and r.get('ebitda', 0) > 0
        else None, axis=1
    )

    # EV/EBITDA
    df['ev_ebitda'] = df.apply(
        lambda r: r['enterprise_value'] / r['ebitda']
        if pd.notna(r.get('enterprise_value')) and pd.notna(r.get('ebitda')) and r.get('ebitda', 0) > 0
        else None, axis=1
    )

    return df


# ============================================================
# 하드 필터
# ============================================================

def apply_hard_filters(df):
    """5개 하드 필터 — 모두 통과해야 스코어링 대상"""
    before = len(df)

    # 1. FCF > 0
    f1 = df['free_cashflow'].notna() & (df['free_cashflow'] > HARD_FILTER['fcf_min'])
    # 2. ROE > 0
    f2 = df['roe'].notna() & (df['roe'] > HARD_FILTER['roe_min'])
    # 3. D/E < 3.0
    f3 = df['debt_to_equity_ratio'].notna() & (df['debt_to_equity_ratio'] < HARD_FILTER['de_max'])
    # 4. Market Cap > $5B
    f4 = df['market_cap'].notna() & (df['market_cap'] > HARD_FILTER['market_cap_min'])
    # 5. Operating Margin > 5%
    f5 = df['operating_margin'].notna() & (df['operating_margin'] > HARD_FILTER['op_margin_min'])

    filtered = df[f1 & f2 & f3 & f4 & f5].copy()

    excluded = before - len(filtered)
    log(f"하드 필터: {before} → {len(filtered)} ({excluded}개 제외)")
    log(f"  FCF>0: {f1.sum()}, ROE>0: {f2.sum()}, D/E<3: {f3.sum()}, "
        f"Cap>$5B: {f4.sum()}, Margin>5%: {f5.sum()}")
    return filtered


# ============================================================
# 품질 스코어링
# ============================================================

def z_score_clip(series, clip_val=3.0):
    """Z-score 정규화 + 클리핑 (±3σ)"""
    clean = series.dropna()
    if len(clean) < 2:
        return pd.Series(0, index=series.index)
    mean = clean.mean()
    std = clean.std()
    if std == 0 or np.isnan(std):
        return pd.Series(0, index=series.index)
    z = (series.fillna(mean) - mean) / std
    return z.clip(-clip_val, clip_val)


def calculate_quality_scores(df):
    """6-factor z-score composite 품질 점수"""
    scored = df.copy()

    # Factor 1: FCF Yield (25%) — Higher = Better
    scored['z_fcf_yield'] = z_score_clip(scored['fcf_yield'])

    # Factor 2: ROE (20%) — Higher = Better
    scored['z_roe'] = z_score_clip(scored['roe'])

    # Factor 3: Balance Sheet (20%) — Composite
    scored['z_de_inv'] = -z_score_clip(scored['debt_to_equity_ratio'])  # Lower D/E = Better
    cr_median = scored['current_ratio'].median()
    scored['z_current'] = z_score_clip(scored['current_ratio'].fillna(cr_median))
    scored['z_balance'] = scored['z_de_inv'] * 0.6 + scored['z_current'] * 0.4

    # Factor 4: Operating Margin (15%) — Higher = Better
    scored['z_margin'] = z_score_clip(scored['operating_margin'])

    # Factor 5: Revenue Growth (10%) — Higher = Better
    scored['z_rev_growth'] = z_score_clip(scored['revenue_growth'].fillna(0))

    # Factor 6: Valuation EV/EBITDA (10%) — Lower = Cheaper (invert)
    ev_median = scored['ev_ebitda'].median()
    scored['z_valuation'] = -z_score_clip(scored['ev_ebitda'].fillna(ev_median))

    # Composite Quality Score
    scored['quality_score'] = (
        scored['z_fcf_yield']   * QUALITY_WEIGHTS['fcf_yield'] +
        scored['z_roe']         * QUALITY_WEIGHTS['roe'] +
        scored['z_balance']     * QUALITY_WEIGHTS['balance'] +
        scored['z_margin']      * QUALITY_WEIGHTS['margin'] +
        scored['z_rev_growth']  * QUALITY_WEIGHTS['rev_growth'] +
        scored['z_valuation']   * QUALITY_WEIGHTS['valuation']
    )

    # 순위
    scored = scored.sort_values('quality_score', ascending=False).reset_index(drop=True)
    scored['quality_rank'] = scored.index + 1

    log(f"품질 스코어링 완료: {len(scored)}개 종목")
    top5 = scored.head(5)
    for _, r in top5.iterrows():
        log(f"  {r['quality_rank']}. {r['ticker']}: score={r['quality_score']:.2f} "
            f"FCF={r.get('fcf_yield', 0) or 0:.1%} ROE={r.get('roe', 0) or 0:.0%} "
            f"D/E={r.get('debt_to_equity_ratio', 0) or 0:.1f}x")

    return scored


# ============================================================
# 주간 비교
# ============================================================

def get_weekly_changes(today_tickers, top_n=20):
    """이번 주 Top N vs 지난 주 Top N 비교"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute('''
        SELECT DISTINCT date FROM quality_screening
        WHERE quality_rank IS NOT NULL
        ORDER BY date DESC LIMIT 2
    ''')
    dates = [r[0] for r in cursor.fetchall()]

    if len(dates) < 2:
        conn.close()
        return [], {}  # cold start

    prev_date = dates[1]
    cursor.execute('''
        SELECT ticker, quality_rank FROM quality_screening
        WHERE date=? AND quality_rank <= ?
    ''', (prev_date, top_n))
    prev_top = {r[0]: r[1] for r in cursor.fetchall()}
    conn.close()

    today_set = set(today_tickers[:top_n])
    prev_set = set(prev_top.keys())

    new_entries = sorted(today_set - prev_set)
    exited = {t: prev_top[t] for t in (prev_set - today_set)}

    return new_entries, exited


def get_portfolio_with_continuity(scored_df, today_str, top_n=8):
    """4주 최소 보유 규칙 적용 포트폴리오"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    # 현재 보유 중인 종목 (4주 미만)
    four_weeks_ago = (datetime.strptime(today_str, '%Y-%m-%d') - timedelta(days=28)).strftime('%Y-%m-%d')
    cursor.execute('''
        SELECT DISTINCT ticker, MIN(entry_date) as first_entry
        FROM portfolio_log
        WHERE action IN ('enter', 'hold') AND entry_date > ?
        GROUP BY ticker
    ''', (four_weeks_ago,))
    hold_tickers = {r[0] for r in cursor.fetchall()}
    conn.close()

    top20 = scored_df.head(20)
    top20_tickers = set(top20['ticker'].values)

    # Step 1: 기존 보유 중 Top 20에 아직 있는 종목 유지
    portfolio = [t for t in hold_tickers if t in top20_tickers]

    # Step 2: 나머지 슬롯을 Top 20 순서대로 채우기
    for _, row in top20.iterrows():
        if len(portfolio) >= top_n:
            break
        if row['ticker'] not in portfolio:
            portfolio.append(row['ticker'])

    return portfolio[:top_n]


def log_portfolio_trades(selected, today_str, scored_df):
    """포트폴리오 이력 기록"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    # 직전 포트폴리오
    cursor.execute('''
        SELECT DISTINCT date FROM portfolio_log ORDER BY date DESC LIMIT 1
    ''')
    prev = cursor.fetchone()
    prev_tickers = set()
    if prev:
        cursor.execute('''
            SELECT ticker FROM portfolio_log WHERE date=? AND action IN ('enter', 'hold')
        ''', (prev[0],))
        prev_tickers = {r[0] for r in cursor.fetchall()}

    weight = round(100.0 / len(selected), 1) if selected else 0

    for ticker in selected:
        row = scored_df[scored_df['ticker'] == ticker]
        price = row['price'].values[0] if len(row) > 0 else None
        q_score = row['quality_score'].values[0] if len(row) > 0 else None
        q_rank = int(row['quality_rank'].values[0]) if len(row) > 0 else None

        if ticker in prev_tickers:
            action = 'hold'
            # 기존 entry_date 유지
            cursor.execute('''
                SELECT entry_date FROM portfolio_log
                WHERE ticker=? AND action IN ('enter', 'hold')
                ORDER BY date DESC LIMIT 1
            ''', (ticker,))
            ed = cursor.fetchone()
            entry_date = ed[0] if ed else today_str
        else:
            action = 'enter'
            entry_date = today_str

        cursor.execute('''
            INSERT INTO portfolio_log (date, ticker, action, weight, quality_score, quality_rank, entry_date, price)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, ticker) DO UPDATE SET
                action=excluded.action, weight=excluded.weight,
                quality_score=excluded.quality_score, quality_rank=excluded.quality_rank
        ''', (today_str, ticker, action, weight, q_score, q_rank, entry_date, price))

    conn.commit()
    conn.close()


# ============================================================
# 텔레그램 메시지 생성
# ============================================================

def create_scorecard_message(scored_df, new_entries, exited, top_n=20):
    """[1/3] 품질 스코어카드 — Top 20"""
    from collections import Counter

    today = datetime.now()
    if HAS_PYTZ:
        kst = pytz.timezone('Asia/Seoul')
        today = datetime.now(kst)
    date_str = today.strftime('%Y년 %m월 %d일 (%a)')

    top = scored_df.head(top_n)
    total_filtered = len(scored_df)

    lines = [
        '━━━━━━━━━━━━━━━━━━━',
        ' [1/3] 📊 품질 스코어카드',
        '━━━━━━━━━━━━━━━━━━━',
        f'📅 {date_str}',
        f'S&P 500 → 하드 필터 {total_filtered}개 → 품질 순위',
    ]

    # 업종 분포
    sector_counts = Counter(r.get('sector', '기타') for _, r in top.iterrows())
    sector_parts = [f'{name} {cnt}' for name, cnt in sector_counts.most_common() if cnt >= 2]
    if sector_parts:
        lines.append(f'📊 주도 업종: {" · ".join(sector_parts)}')

    lines.append('─────────────────')

    for _, row in top.iterrows():
        rank = int(row['quality_rank'])
        ticker = row['ticker']
        name = row.get('short_name', ticker)
        industry = row.get('industry', '')
        q_score = row.get('quality_score', 0)
        fcf_y = (row.get('fcf_yield') or 0) * 100
        roe_pct = (row.get('roe') or 0) * 100
        de = row.get('debt_to_equity_ratio') or 0
        rev_g = (row.get('revenue_growth') or 0) * 100
        ev_eb = row.get('ev_ebitda') or 0
        op_margin = (row.get('operating_margin') or 0) * 100

        lines.append(f'<b>{rank}.</b> {name}({ticker})')
        lines.append(f'   {industry} · 품질 {q_score:.2f}')
        lines.append(f'   FCF {fcf_y:.1f}% · ROE {roe_pct:.0f}% · D/E {de:.1f}x')
        lines.append(f'   마진 {op_margin:.0f}% · 매출 {rev_g:+.0f}% · EV/EBITDA {ev_eb:.1f}x')
        lines.append('──────────────────')

    # 신규 진입 / 이탈
    if new_entries:
        lines.append(f'🆕 신규 진입: {", ".join(new_entries)}')
    if exited:
        exit_parts = [f'{t}({r}위)' for t, r in sorted(exited.items(), key=lambda x: x[1])]
        lines.append(f'📉 이탈: {", ".join(exit_parts)}')

    lines.extend([
        '─────────────────',
        '👉 다음: AI 품질 분석 [2/3]',
    ])

    return '\n'.join(lines)


def create_portfolio_message(config, scored_df, portfolio_tickers, today_str):
    """[3/3] 포트폴리오 추천 — 8종목 균등비중"""
    today = datetime.now()
    if HAS_PYTZ:
        kst = pytz.timezone('Asia/Seoul')
        today = datetime.now(kst)
    date_str = today.strftime('%Y년 %m월 %d일')

    n = len(portfolio_tickers)
    weight = round(100.0 / n, 1) if n > 0 else 0

    selected = []
    for t in portfolio_tickers:
        row = scored_df[scored_df['ticker'] == t]
        if len(row) > 0:
            r = row.iloc[0]
            selected.append({
                'ticker': t,
                'name': r.get('short_name', t),
                'industry': r.get('industry', ''),
                'quality_score': r.get('quality_score', 0),
                'quality_rank': int(r.get('quality_rank', 0)),
                'fcf_yield': r.get('fcf_yield', 0) or 0,
                'roe': r.get('roe', 0) or 0,
                'de_ratio': r.get('debt_to_equity_ratio', 0) or 0,
                'operating_margin': r.get('operating_margin', 0) or 0,
                'rev_growth': r.get('revenue_growth', 0) or 0,
                'weight': weight,
            })

    if not selected:
        return None

    # 비중 한눈에 보기
    summary = ' · '.join(f'{s["name"]}({s["ticker"]}) {weight}%' for s in selected)

    # Gemini로 선정 이유 생성
    ai_text = _generate_portfolio_ai(config, selected, today_str)

    lines = [
        '━━━━━━━━━━━━━━━━━━━',
        '  [3/3] 🎯 포트폴리오 추천',
        '━━━━━━━━━━━━━━━━━━━',
        f'📅 {date_str}',
        '',
        f'S&P 500 → 하드 필터 → 품질 Top 20 → <b>최종 {n}종목</b>',
        '',
        '📊 <b>비중 한눈에 보기</b>',
        summary,
    ]

    if ai_text:
        lines.extend(['', '─────────────────', ai_text])

    lines.extend([
        '',
        '💡 <b>활용법</b>',
        f'· {n}종목 균등 비중 (각 {weight}%)',
        '· 품질 Top 20에서 탈락하면 교체 검토',
        '· 최소 4주 보유 권장',
        '⚠️ 참고용이며, 투자 판단은 본인 책임이에요.',
    ])

    return '\n'.join(lines)


def _generate_portfolio_ai(config, selected, today_str):
    """Gemini로 포트폴리오 선정 이유 생성"""
    api_key = config.get('gemini_api_key', '')
    if not api_key:
        return None

    try:
        from google import genai
        from google.genai import types
    except ImportError:
        return None

    stock_lines = []
    for i, s in enumerate(selected):
        stock_lines.append(
            f"{i+1}. {s['name']}({s['ticker']}) · {s['industry']}\n"
            f"   품질점수 {s['quality_score']:.2f} · FCF Yield {s['fcf_yield']*100:.1f}% · "
            f"ROE {s['roe']*100:.0f}% · D/E {s['de_ratio']:.1f}x · "
            f"마진 {s['operating_margin']*100:.0f}% · 매출 {s['rev_growth']*100:+.0f}%"
        )

    prompt = f"""분석 기준일: {today_str}

아래는 Ackman 품질 스크리너가 선정한 포트폴리오 {len(selected)}종목이야.
빌 애크먼의 투자 철학(FCF 중시, 강한 해자, 건전한 재무, 단순한 비즈니스)에 기반해 설명해줘.

[포트폴리오]
{chr(10).join(stock_lines)}

[출력 규칙]
- 한국어, 친절한 말투 (~예요/~해요 체)
- 인사말/서두/맺음말 금지
- 각 종목을 아래 형식으로:
  **N. 종목명(티커) · 비중 {selected[0]['weight']:.0f}%**
  1~2줄 선정 이유 (FCF, 해자, 경쟁우위 중심)
- 종목 사이 [SEP]
- 800자 이내"""

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=prompt,
            config=types.GenerateContentConfig(temperature=0.2),
        )

        text = response.text if response.text else None
        if not text:
            try:
                parts = response.candidates[0].content.parts
                texts = [p.text for p in parts if hasattr(p, 'text') and p.text]
                text = '\n'.join(texts) if texts else None
            except Exception:
                pass

        if text:
            import re
            html = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            html = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', html)
            html = re.sub(r'\n*\[SEP\]\n*', '\n──────────────────\n', html)
            return html
    except Exception as e:
        log(f"포트폴리오 AI 생성 실패: {e}", "WARN")

    return None


# ============================================================
# AI 품질 분석
# ============================================================

def run_ai_quality_analysis(config, scored_df, today_str):
    """[2/3] AI 품질 분석 — Gemini + Google Search"""
    api_key = config.get('gemini_api_key', '')
    if not api_key:
        log("GEMINI_API_KEY 미설정 — AI 분석 스킵", "WARN")
        return None

    try:
        from google import genai
        from google.genai import types
    except ImportError:
        log("google-genai 미설치 — AI 분석 스킵", "WARN")
        return None

    top5 = scored_df.head(5)
    stock_info = []
    for _, row in top5.iterrows():
        stock_info.append(
            f"{row['short_name']}({row['ticker']}) · {row.get('industry', '')}\n"
            f"  품질 {row['quality_score']:.2f} · FCF Yield {(row.get('fcf_yield', 0) or 0)*100:.1f}% · "
            f"ROE {(row.get('roe', 0) or 0)*100:.0f}% · D/E {(row.get('debt_to_equity_ratio', 0) or 0):.1f}x\n"
            f"  마진 {(row.get('operating_margin', 0) or 0)*100:.0f}% · "
            f"매출 {(row.get('revenue_growth', 0) or 0)*100:+.0f}% · EV/EBITDA {(row.get('ev_ebitda', 0) or 0):.1f}x"
        )

    prompt = f"""분석 기준일: {today_str} (월요일)

아래는 Ackman 품질 스크리너가 선정한 S&P 500 상위 5종목이야.
빌 애크먼의 8가지 투자 원칙(단순한 사업, FCF 창출, 시장 지배력, 진입장벽, 높은 자본수익률,
제한된 외부 리스크, 건전한 재무, 탁월한 경영진)에 기반해 분석해줘.

[Top 5 종목 데이터]
{chr(10).join(stock_info)}

[출력 규칙]
- 한국어, 친절한 말투 (~예요/~해요 체)
- 인사말/서두/맺음말 금지. 아래 3개 섹션만 출력.
- 총 1500자 이내.

=== 반드시 출력할 3개 섹션 ===

📰 주간 시장 동향
(필수) 지난 주 미국 시장과 주요 이벤트를 Google 검색해서 2~3줄 요약.

🏰 Top 5 비즈니스 품질 분석
각 종목을 아래 형식으로:
**종목명(티커)**
해자(moat), 경쟁우위, 경영진 질을 1~2줄로 평가. 데이터에 기반해서.
종목 사이에 [SEP] 한 줄.

⚠️ 리스크 요인
Top 5 중 주의해야 할 종목이나 시장 리스크. 없으면 "✅ 양호" 한 줄."""

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=prompt,
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
                temperature=0.2,
            ),
        )

        def extract_text(resp):
            try:
                if resp.text:
                    return resp.text
            except Exception:
                pass
            try:
                parts = resp.candidates[0].content.parts
                texts = [p.text for p in parts if hasattr(p, 'text') and p.text]
                if texts:
                    return '\n'.join(texts)
            except Exception:
                pass
            return None

        text = extract_text(response)
        if not text:
            log("AI 품질 분석: 응답 없음", "WARN")
            return None

        # 검증: 📰 또는 시장 키워드 있어야 유효
        if '📰' not in text and '시장' not in text:
            log("AI 응답 검증 실패 — 재시도")
            response = client.models.generate_content(
                model='gemini-2.5-flash',
                contents=prompt,
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                    temperature=0.4,
                ),
            )
            text = extract_text(response)
            if not text:
                return None

        import re
        # Markdown → HTML
        html = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        html = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', html)
        html = re.sub(r'(?<!\w)\*(?!\s)(.+?)(?<!\s)\*(?!\w)', r'<i>\1</i>', html)
        html = re.sub(r'#{1,3}\s*', '', html)
        html = re.sub(r'\n*\[SEP\]\n*', '\n──────────────────\n', html)

        today = datetime.now()
        if HAS_PYTZ:
            kst = pytz.timezone('Asia/Seoul')
            today = datetime.now(kst)
        date_str = today.strftime('%Y년 %m월 %d일')

        lines = [
            '━━━━━━━━━━━━━━━━━━━',
            ' [2/3] 🏰 AI 품질 분석',
            '━━━━━━━━━━━━━━━━━━━',
            f'📅 {date_str}',
            '',
            html,
            '',
            '─────────────────',
            '👉 다음: 포트폴리오 추천 [3/3]',
        ]

        log("AI 품질 분석 완료")
        return '\n'.join(lines)

    except Exception as e:
        log(f"AI 품질 분석 실패: {e}", "ERROR")
        return None


def create_system_log(universe_count, collected, filtered, errors, elapsed, config):
    """시스템 로그 메시지"""
    now = datetime.now()
    if HAS_PYTZ:
        kst = pytz.timezone('Asia/Seoul')
        now = datetime.now(kst)
    time_str = now.strftime('%Y.%m.%d %H:%M')

    env = 'GitHub Actions' if config.get('is_github_actions') else 'Local'
    minutes = int(elapsed // 60)
    seconds = int(elapsed % 60)

    lines = ['🔧 <b>시스템 로그</b>']
    lines.append(f'{time_str} KST · {env}')
    lines.append(f'\n📊 Ackman Quality Screen v1.0')

    if errors == 0:
        lines.append(f'✅ 수집 성공 ({collected}/{universe_count})')
    else:
        lines.append(f'⚠️ 수집 완료 ({collected}/{universe_count}, 실패 {errors})')

    lines.append(f'하드 필터 통과: {filtered}개')

    # DB 범위
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute('SELECT DISTINCT date FROM quality_screening ORDER BY date')
        dates = [r[0] for r in cur.fetchall()]
        conn.close()
        if dates:
            lines.append(f'\n📂 DB: {dates[0]} ~ {dates[-1]} ({len(dates)}주)')
    except Exception:
        pass

    lines.append(f'\n⏱️ 소요: {minutes}분 {seconds}초')
    return '\n'.join(lines)


# ============================================================
# 텔레그램 전송
# ============================================================

def send_telegram_long(message, config, chat_id=None):
    """긴 메시지를 4000자씩 분할 전송"""
    if not config.get('telegram_enabled', False):
        return False

    bot_token = config.get('telegram_bot_token', '')
    if chat_id is None:
        chat_id = config.get('telegram_private_id', '')

    if not bot_token or not chat_id:
        log("텔레그램 설정 불완전", "WARN")
        return False

    try:
        import urllib.request
        import urllib.parse

        chunks = []
        remaining = message.strip()
        while remaining:
            if len(remaining) <= 4000:
                chunks.append(remaining)
                break
            else:
                split_point = remaining[:4000].rfind('\n')
                if split_point <= 0:
                    split_point = 4000
                chunks.append(remaining[:split_point])
                remaining = remaining[split_point:].strip()

        chunks = [c for c in chunks if c.strip()]

        for chunk in chunks:
            url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            data = urllib.parse.urlencode({
                'chat_id': chat_id,
                'text': chunk,
                'parse_mode': 'HTML',
            }).encode()
            req = urllib.request.Request(url, data=data)
            urllib.request.urlopen(req, timeout=10)

        log(f"텔레그램 전송 완료 ({len(chunks)}개 메시지)")
        return True

    except Exception as e:
        log(f"텔레그램 전송 실패: {e}", "ERROR")
        return False


# ============================================================
# Git
# ============================================================

def git_commit_push(config):
    """Git commit + push"""
    if config.get('is_github_actions'):
        return  # GitHub Actions workflow handles git

    if not config.get('git_enabled', True):
        return

    try:
        subprocess.run(['git', 'add', '-A'], cwd=str(PROJECT_ROOT), check=True,
                        capture_output=True, timeout=30)
        result = subprocess.run(
            ['git', 'diff', '--staged', '--quiet'],
            cwd=str(PROJECT_ROOT), capture_output=True
        )
        if result.returncode != 0:
            today = datetime.now().strftime('%Y-%m-%d')
            subprocess.run(
                ['git', 'commit', '-m', f'Weekly update: {today}'],
                cwd=str(PROJECT_ROOT), check=True, capture_output=True, timeout=30
            )
            subprocess.run(
                ['git', 'push'], cwd=str(PROJECT_ROOT),
                check=True, capture_output=True, timeout=60
            )
            log("Git commit + push 완료")
        else:
            log("Git: 변경사항 없음")
    except Exception as e:
        log(f"Git 실패: {e}", "WARN")


# ============================================================
# 메인 실행
# ============================================================

def main():
    log("=" * 60)
    log("Ackman Quality Screen v1.0 — Weekly Screening")
    log("=" * 60)

    start_time = datetime.now()
    config = load_config()

    # 1. DB 초기화
    init_database()

    # 2. S&P 500 유니버스
    universe = fetch_sp500_universe()

    # 3. yfinance 데이터 수집
    raw_df, errors = collect_quality_data(universe)
    if raw_df.empty:
        log("데이터 수집 실패 — 종료", "ERROR")
        return 1

    # 4. 파생 지표
    raw_df = calculate_derived_metrics(raw_df)

    # 5. 하드 필터
    filtered_df = apply_hard_filters(raw_df)
    if filtered_df.empty:
        log("하드 필터 후 종목 없음 — 종료", "ERROR")
        return 1

    # 6. 품질 스코어링
    scored_df = calculate_quality_scores(filtered_df)

    # 7. DB 저장
    today_str = datetime.now().strftime('%Y-%m-%d')
    save_to_db(scored_df, today_str)

    # 8. 주간 비교
    top20_tickers = list(scored_df.head(20)['ticker'])
    new_entries, exited = get_weekly_changes(top20_tickers)
    log(f"주간 비교: 신규 {len(new_entries)}, 이탈 {len(exited)}")

    # 9. 포트폴리오
    portfolio_tickers = get_portfolio_with_continuity(scored_df, today_str, top_n=8)
    log(f"포트폴리오: {', '.join(portfolio_tickers)}")

    # 10. 포트폴리오 이력 기록
    log_portfolio_trades(portfolio_tickers, today_str, scored_df)

    # 11. 텔레그램
    elapsed = (datetime.now() - start_time).total_seconds()

    if config.get('telegram_enabled'):
        private_id = config.get('telegram_private_id')

        # [1/3] 품질 스코어카드
        msg1 = create_scorecard_message(scored_df, new_entries, exited)
        send_telegram_long(msg1, config, chat_id=private_id)
        log("[1/3] 품질 스코어카드 전송 완료")

        # [2/3] AI 품질 분석
        msg2 = run_ai_quality_analysis(config, scored_df, today_str)
        if msg2:
            send_telegram_long(msg2, config, chat_id=private_id)
            log("[2/3] AI 품질 분석 전송 완료")

        # [3/3] 포트폴리오 추천
        msg3 = create_portfolio_message(config, scored_df, portfolio_tickers, today_str)
        if msg3:
            send_telegram_long(msg3, config, chat_id=private_id)
            log("[3/3] 포트폴리오 추천 전송 완료")

        # 시스템 로그
        elapsed = (datetime.now() - start_time).total_seconds()
        msg_log = create_system_log(
            len(universe), len(raw_df), len(filtered_df), len(errors), elapsed, config
        )
        send_telegram_long(msg_log, config, chat_id=private_id)
        log("시스템 로그 전송 완료")

    # 12. Git
    git_commit_push(config)

    elapsed = (datetime.now() - start_time).total_seconds()
    log("=" * 60)
    log(f"전체 완료: {elapsed:.1f}초 소요")
    log("=" * 60)
    return 0


if __name__ == '__main__':
    sys.exit(main())
