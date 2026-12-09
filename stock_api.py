"""HTTP wrapper: lightweight stock analysis (ZhuLinsen/daily_stock_analysis).

Lightweight port of the upstream analysis chain, NOT a copy of the
upstream runtime. Upstream needs 82 requirements (akshare / efinance /
tushare / pytdx / baostock / yfinance / pandas / FastAPI / uvicorn /
discord.py, ~107M incl. docs) and its own FastAPI server on port 8000,
which does not fit this free Nodaroo box (single stdlib server on
$PORT, deps only python-dotenv / tqdm / requests / openai /
google-generativeai / edge-tts).

What was distilled from upstream (read-only, upstream main.py /
server.py never executed, upstream requirements.txt never installed):

  Pipeline (src/core/pipeline.py + src/services/analyzer_service.py):
    realtime quote -> ~60 trading days of K-line (~89 calendar days,
    for MA60) -> technicals -> fundamental context -> news/search
    intel -> LLM -> AnalysisResult + decision dashboard.
  AnalysisResult (src/analyzer.py:2144): sentiment_score 0-100
    (>70 strongly bullish, >60 bullish, 40-60 sideways, <40 bearish),
    trend_prediction, operation_advice (buy/add/hold/reduce/sell/
    watch), decision_type buy/hold/sell, confidence, plus
    trend/technical/fundamental/news text fields.
  Dashboard (analyzer.py, dashboard contract): core_conclusion
    {one_sentence}, data_perspective {technical/volume/position...
    + chip_structure}, intelligence {risk_alerts[], catalysts[]},
    battle_plan {sniper_points {buy_zone, stop_loss, take_profit},
    checklist[]}, phase_decision {...}.
  Gemini config (src/config.py): GEMINI_API_KEY / GEMINI_API_KEYS,
    GEMINI_MODEL (default gemini-4-hydrogen), GEMINI_MODEL_FALLBACK
    gemini-3.5-flash-lite, temperature 0.7, request delay 2s,
    max retries 5. Routed via LiteLLM as gemini/<model>. This
    wrapper reuses the server's existing model client instead
    (native google-generativeai, MODEL=gemini-3.5-flash-lite),
    temperature 0.7 to match upstream's default.
  Market review (src/core/market_review.py): major indices, up/down
    counts, limit up/down, leading sectors / leading concepts.

What this wrapper actually does (stdlib + requests only, plus the
server's existing model client for the LLM step):

  Quote (no key, tried in order, first success wins):
    1. Sina hq.sinajs.cn/list=sh... (verified live on dev VM)
    2. Tencent qt.gtimg.cn/q=... (upstream akshare_fetcher.py
       fallback; times out on the dev VM egress proxy, may work
       on Nodaroo which has direct internet)
    3. Eastmoney push2.eastmoney.com/api/qt/stock/get (502 on
       the dev VM egress proxy, may work on Nodaroo)
  K-line, ~120 days, qfq (no key):
    1. Tencent web.ifzq.gtimg.cn/appstock/app/fqkline/get
       (verified live on dev VM)
    2. Eastmoney push2his.eastmoney.com/api/qt/stock/kline/get
       (verified live on dev VM)
  Indices: Sina s_sh000001 / s_sz399001 / s_sz399006 (verified).
  Breadth + top gainers: Sina Market_Center.getHQNodeData node=hs_a
    (verified; one paged call, num=6000).
  Leading sectors: Eastmoney board clist (m:90+t:2, best effort;
    502 on the dev VM, returns null with an explicit note when
    unavailable — never invented).
  News / announcements: NOT included. Upstream needs a paid search
    key (SerpAPI / Tavily / Bocha / Brave / MiniMax) and none is
    configured; the response says so explicitly instead of
    inventing news. Fundamental fields (PE/PB etc.) are likewise
    not available from the no-key quote endpoints and are reported
    as unavailable, not guessed.

  Technicals are computed locally from the K-line closes/volumes:
    MA5/10/20/60, RSI6/RSI14, MACD(12,26,9) DIF/DEA, volume ratio
    (today vs 5-day average), 5/20/60-day change, 60-day high/low
    and price position. No number is ever invented: if a source
    fails, the field is null and the failure is named.

  Without a model client the endpoint returns quote + indicators
    only (no score, no advice). With one, Gemini is asked for a
    strict-JSON dashboard mirroring upstream's fields; a parse
    failure returns the raw text with parsed=null rather than a
    fabricated score.

Scope: A-shares and A-share indices only (sh/sz, incl. 688/301/002).
HK/US codes are rejected with an explicit message instead of a
wrong lookup. This is a research tool, not investment advice;
upstream's own disclaimer applies (股市有风险，投资需谨慎).
"""
import json
import math
import os
import re
import time
from datetime import datetime, timedelta

import requests

_HERE = os.path.dirname(os.path.abspath(__file__))
_WATCHLIST_FILE = os.path.join(_HERE, "stock_watchlist.json")
_TIMEOUT = 10
_UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}

# ---------------------------------------------------------------- codes

_INDEX_SINA = {
    "000001": "s_sh000001", "sh000001": "s_sh000001",
    "399001": "s_sz399001", "sz399001": "s_sz399001",
    "399006": "s_sz399006", "sz399006": "s_sz399006",
}


def normalize_code(raw):
    """'600519' / 'sh600519' / '600519.SH' -> ('600519', 'sh600519').

    Returns None for non-A-share codes (hk/US/...) — rejected, not guessed.
    """
    if raw is None:
        return None
    code = str(raw).strip().lower().replace(".sh", "").replace(".sz", "")
    code = code.replace("sh", "").replace("sz", "") if code.startswith(("sh", "sz")) else code
    code = re.sub(r"[^0-9]", "", code)
    if len(code) != 6 or not code.isdigit():
        return None
    if code in ("000001", "399001", "399006"):
        return code, "s_sh000001" if code == "000001" else "s_sz%s" % code
    if code[0] in ("6", "9"):
        return code, "sh" + code
    if code[0] in ("0", "3"):
        return code, "sz" + code
    return None


def _is_index(code):
    return code in ("000001", "399001", "399006")


def _eastmoney_secid(code):
    norm = normalize_code(code)
    if not norm:
        return None
    _, symbol = norm
    if symbol.startswith("s_"):
        return None
    return ("1." if symbol.startswith("sh") else "0.") + norm[0]


# ---------------------------------------------------------------- quote

def _parse_sina_quote(text, symbol):
    """Sina: var hq_str_sh600519="name,open,prev,price,high,low,..." (gbk)."""
    m = re.search(r'"([^"]*)"', text)
    if not m:
        return None
    fields = m.group(1).split(",")
    if len(fields) < 32 or not fields[0]:
        return None
    try:
        price = float(fields[3])
        prev = float(fields[2])
    except ValueError:
        return None
    return {
        "name": fields[0],
        "open": _f(fields[1]), "prev_close": prev, "price": price,
        "high": _f(fields[4]), "low": _f(fields[5]),
        "volume": _i(fields[8]), "amount": _f(fields[9]),
        "date": fields[30] if len(fields) > 30 else None,
        "time": fields[31] if len(fields) > 31 else None,
    }


def _parse_tencent_quote(text, symbol):
    """Tencent qt.gtimg.cn: v_sh600519="1~name~code~price~prev~open~...~"."""
    m = re.search(r'"([^"]*)"', text)
    if not m:
        return None
    f = m.group(1).split("~")
    if len(f) < 45 or not f[1]:
        return None
    try:
        price = float(f[3])
        prev = float(f[4])
    except ValueError:
        return None
    return {
        "name": f[1], "open": _f(f[5]), "prev_close": prev, "price": price,
        "high": _f(f[33]), "low": _f(f[34]),
        "volume": _i(f[6]), "amount": _f(f[37]),
        "date": None, "time": f[30] if len(f) > 30 else None,
    }


def _parse_eastmoney_quote(payload):
    d = (payload or {}).get("data") or {}
    if "f43" not in d:
        return None
    price = d.get("f43")
    prev = d.get("f60")
    if price is None or prev is None:
        return None
    return {
        "name": d.get("f58"), "open": _f(d.get("f46")),
        "prev_close": _f(prev), "price": _f(price),
        "high": _f(d.get("f44")), "low": _f(d.get("f45")),
        "volume": _i(d.get("f47")), "amount": _f(d.get("f48")),
        "date": None, "time": None,
    }


def fetch_quote(code):
    """One realtime quote. Returns (quote_dict, source, errors).

    quote_dict is None when every source failed; errors names each
    failed source so the caller can say so instead of inventing data.
    """
    norm = normalize_code(code)
    if not norm:
        raise ValueError("轻量版只支持 A 股/指数代码，如 600519、301251、000001；%s 不支持" % code)
    bare, symbol = norm
    errors = []
    if _is_index(bare):
        try:
            r = requests.get(
                "http://hq.sinajs.cn/list=%s" % symbol,
                headers={"Referer": "http://finance.sina.com.cn", **_UA},
                timeout=_TIMEOUT)
            r.encoding = "gbk"
            # index payload: name,price,change,change_pct,volume,amount
            m = re.search(r'"([^"]*)"', r.text)
            if m:
                f = m.group(1).split(",")
                price, chg = _f(f[1]), _f(f[2])
                return ({
                    "name": f[0], "open": None, "prev_close": (price - chg) if price is not None and chg is not None else None,
                    "price": price, "high": None, "low": None,
                    "volume": _i(f[4]), "amount": _f(f[5]),
                    "date": None, "time": None,
                }, "sina-index", [])
            errors.append("sina-index: empty payload")
        except Exception as e:  # noqa: BLE001 - report, don't raise
            errors.append("sina-index: %s: %s" % (type(e).__name__, str(e)[:120]))
        return None, None, errors
    # 1. Sina
    try:
        r = requests.get(
            "http://hq.sinajs.cn/list=%s" % symbol,
            headers={"Referer": "http://finance.sina.com.cn", **_UA},
            timeout=_TIMEOUT)
        r.encoding = "gbk"
        q = _parse_sina_quote(r.text, symbol)
        if q:
            return q, "sina", []
        errors.append("sina: empty/malformed payload")
    except Exception as e:  # noqa: BLE001
        errors.append("sina: %s: %s" % (type(e).__name__, str(e)[:120]))
    # 2. Tencent
    try:
        r = requests.get(
            "https://qt.gtimg.cn/q=%s" % symbol,
            headers={"Referer": "https://finance.qq.com", **_UA},
            timeout=8)
        r.encoding = "gbk"
        q = _parse_tencent_quote(r.text, symbol)
        if q:
            return q, "tencent", []
        errors.append("tencent: empty/malformed payload")
    except Exception as e:  # noqa: BLE001
        errors.append("tencent: %s: %s" % (type(e).__name__, str(e)[:120]))
    # 3. Eastmoney
    secid = _eastmoney_secid(bare)
    if secid:
        try:
            r = requests.get(
                "https://push2.eastmoney.com/api/qt/stock/get",
                params={"secid": secid,
                        "fields": "f43,f44,f45,f46,f47,f48,f57,f58,f60"},
                timeout=_TIMEOUT)
            q = _parse_eastmoney_quote(r.json())
            if q:
                return q, "eastmoney", []
            errors.append("eastmoney: empty payload")
        except Exception as e:  # noqa: BLE001
            errors.append("eastmoney: %s: %s" % (type(e).__name__, str(e)[:120]))
    return None, None, errors


# ---------------------------------------------------------------- K-line

def _parse_tencent_kline(payload, symbol):
    data = (payload or {}).get("data", {}).get(symbol, {})
    rows = data.get("qfqday") or []
    out = []
    for row in rows:
        try:
            # Tencent K-line volume is in 手 (lots of 100 shares);
            # quote volume is in 股, so convert here to keep units
            # consistent (volume_ratio etc. all compare 股).
            out.append({"date": row[0], "open": float(row[1]),
                        "close": float(row[2]), "high": float(row[3]),
                        "low": float(row[4]), "volume": float(row[5]) * 100})
        except (IndexError, TypeError, ValueError):
            continue
    return out


def _parse_eastmoney_kline(payload):
    data = (payload or {}).get("data") or {}
    out = []
    for line in data.get("klines") or []:
        parts = line.split(",")
        try:
            # Eastmoney kline volume is also in 手; convert to 股.
            out.append({"date": parts[0], "open": float(parts[1]),
                        "close": float(parts[2]), "high": float(parts[3]),
                        "low": float(parts[4]), "volume": float(parts[5]) * 100})
        except (IndexError, ValueError):
            continue
    return out


def fetch_kline(code, days=120):
    """~`days` daily bars (qfq). Returns (bars, source, errors)."""
    norm = normalize_code(code)
    if not norm or _is_index(norm[0]):
        return [], None, ["指数不取 K 线"]
    bare, symbol = norm
    errors = []
    try:
        r = requests.get(
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            params={"param": "%s,day,,,%d,qfq" % (symbol, days)},
            headers=_UA, timeout=_TIMEOUT)
        bars = _parse_tencent_kline(r.json(), symbol)
        if len(bars) >= 20:
            return bars, "tencent-kline", []
        errors.append("tencent-kline: only %d bars" % len(bars))
    except Exception as e:  # noqa: BLE001
        errors.append("tencent-kline: %s: %s" % (type(e).__name__, str(e)[:120]))
    secid = _eastmoney_secid(bare)
    if secid:
        try:
            end = datetime.now().strftime("%Y%m%d")
            beg = (datetime.now() - timedelta(days=days + 90)).strftime("%Y%m%d")
            r = requests.get(
                "https://push2his.eastmoney.com/api/qt/stock/kline/get",
                params={"secid": secid, "klt": "101", "fqt": "1",
                        "beg": beg, "end": end,
                        "fields1": "f1,f2,f3,f7",
                        "fields2": "f51,f52,f53,f54,f55,f56,f57"},
                timeout=_TIMEOUT)
            bars = _parse_eastmoney_kline(r.json())
            if len(bars) >= 20:
                return bars[-days:], "eastmoney-kline", []
            errors.append("eastmoney-kline: only %d bars" % len(bars))
        except Exception as e:  # noqa: BLE001
            errors.append("eastmoney-kline: %s: %s" % (type(e).__name__, str(e)[:120]))
    return [], None, errors


# ---------------------------------------------------------------- indicators

def _f(v):
    try:
        return float(v) if v not in (None, "", "-") else None
    except (TypeError, ValueError):
        return None


def _i(v):
    try:
        return int(float(v)) if v not in (None, "", "-") else None
    except (TypeError, ValueError):
        return None


def _ma(values, n):
    if len(values) < n:
        return None
    return sum(values[-n:]) / n


def _rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    gains, losses = 0.0, 0.0
    for i in range(-n, 0):
        d = closes[i] - closes[i - 1]
        if d > 0:
            gains += d
        else:
            losses -= d
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    rs = (gains / n) / (losses / n)
    return 100 - 100 / (1 + rs)


def _macd(closes):
    def ema(values, n):
        k = 2 / (n + 1)
        e = values[0]
        for v in values[1:]:
            e = v * k + e * (1 - k)
        return e
    if len(closes) < 35:
        return None, None
    dif = ema(closes, 12) - ema(closes, 26)
    # DEA: EMA9 of DIF series — recompute DIF series quickly
    difs = []
    for i in range(25, len(closes)):
        difs.append(ema(closes[:i + 1], 12) - ema(closes[:i + 1], 26))
    dea = ema(difs, 9) if len(difs) >= 9 else None
    return dif, dea


def compute_indicators(bars, quote=None):
    """Local technicals from closes/volumes. All derived, nothing invented."""
    closes = [b["close"] for b in bars]
    volumes = [b["volume"] for b in bars]
    if len(closes) < 20:
        return {"bars": len(closes), "error": "K 线不足 20 根，无法计算指标"}
    last = closes[-1]
    ma5, ma10, ma20, ma60 = (_ma(closes, n) for n in (5, 10, 20, 60))
    dif, dea = _macd(closes)
    hi60 = max(closes[-60:]) if len(closes) >= 60 else max(closes)
    lo60 = min(closes[-60:]) if len(closes) >= 60 else min(closes)
    avg_vol5 = sum(volumes[-6:-1]) / 5 if len(volumes) >= 6 else None
    # Volume ratio from K-line bars only: quote volume and K-line
    # volume come in different units depending on source (股 vs 手),
    # while all bars in one K-line series share a unit.
    vol_ratio = None
    if avg_vol5:
        vol_ratio = volumes[-1] / avg_vol5
    def chg(n):
        if len(closes) < n + 1:
            return None
        base = closes[-n - 1]
        return (last - base) / base * 100 if base else None
    pos = None
    if hi60 and lo60 and hi60 > lo60:
        pos = (last - lo60) / (hi60 - lo60) * 100
    return {
        "bars": len(closes),
        "last_close": last,
        "first_date": bars[0]["date"], "last_date": bars[-1]["date"],
        "ma5": _r2(ma5), "ma10": _r2(ma10), "ma20": _r2(ma20), "ma60": _r2(ma60),
        "ma_alignment": ("多头" if ma5 and ma20 and ma60 and ma5 > ma20 > ma60 else
                         "空头" if ma5 and ma20 and ma60 and ma5 < ma20 < ma60 else "纠缠"),
        "rsi6": _r1(_rsi(closes, 6)), "rsi14": _r1(_rsi(closes, 14)),
        "macd_dif": _r3(dif), "macd_dea": _r3(dea),
        "macd_signal": ("金叉" if dif is not None and dea is not None and dif > dea else "死叉"
                        if dif is not None and dea is not None else None),
        "change_5d_pct": _r2(chg(5)), "change_20d_pct": _r2(chg(20)),
        "change_60d_pct": _r2(chg(60)),
        "high_60d": _r2(hi60), "low_60d": _r2(lo60),
        "position_60d_pct": _r1(pos),
        "volume_ratio": _r2(vol_ratio),
    }


def _r1(v):
    return round(v, 1) if v is not None else None


def _r2(v):
    return round(v, 2) if v is not None else None


def _r3(v):
    return round(v, 3) if v is not None else None


def local_read(quote, ind):
    """Factual one-line reads from quote + indicators (no score, no advice)."""
    lines = []
    if quote and quote.get("price") is not None and quote.get("prev_close"):
        pct = (quote["price"] - quote["prev_close"]) / quote["prev_close"] * 100
        lines.append("现价 %.2f，涨跌 %+.2f%%（昨收 %.2f）" % (quote["price"], pct, quote["prev_close"]))
    if ind.get("ma_alignment"):
        lines.append("均线%s排列（MA5 %.2f / MA20 %.2f / MA60 %s）" % (
            ind["ma_alignment"], ind.get("ma5") or 0, ind.get("ma20") or 0,
            ("%.2f" % ind["ma60"]) if ind.get("ma60") else "不足 60 根"))
    if ind.get("rsi14") is not None:
        hot = "偏热" if ind["rsi14"] >= 70 else "偏冷" if ind["rsi14"] <= 30 else "中性"
        lines.append("RSI14 %.1f（%s）" % (ind["rsi14"], hot))
    if ind.get("macd_signal"):
        lines.append("MACD %s（DIF %.3f / DEA %.3f）" % (
            ind["macd_signal"], ind.get("macd_dif") or 0, ind.get("macd_dea") or 0))
    if ind.get("position_60d_pct") is not None:
        lines.append("现价处于近 60 日区间 %.0f%% 位置" % ind["position_60d_pct"])
    if ind.get("volume_ratio") is not None:
        lines.append("量比 %.2f（今日成交量 / 近 5 日均量）" % ind["volume_ratio"])
    return lines


# ---------------------------------------------------------------- LLM

_ANALYZE_PROMPT = """你是一位 A 股分析师，只根据下面给出的真实行情与技术指标做判断。
严禁编造新闻、公告、财报数字、资金流向、机构观点；没有的数据就写“未知/未提供”，不要猜。

股票：{name}（{code}）
行情（{quote_date}，来源 {quote_source}）：现价 {price}，昨收 {prev_close}，涨跌 {change_pct}%，今开 {open}，最高 {high}，最低 {low}，成交量 {volume} 股，成交额 {amount} 元。
技术指标（K 线 {bars} 根，{first_date} 至 {last_date}，来源 {kline_source}）：{indicators}
本地事实要点：{local_read}
新闻/公告：未提供（轻量版未配置新闻搜索，请勿编造任何消息面内容）。
基本面（PE/PB/业绩）：未提供，请勿编造。

只返回以下 JSON（不要 markdown 代码块以外的任何文字），字段缺失就填 null 或空数组：
{{
  "score": 0-100 的整数（>70 强烈看多，>60 看多，40-60 震荡，<40 看空；必须与趋势、建议一致）,
  "trend": "强烈看多/看多/震荡/看空/强烈看空",
  "advice": "买入/加仓/持有/减仓/卖出/观望",
  "confidence": "高/中/低",
  "core_conclusion": {{"one_sentence": "一句话核心结论"}},
  "data_perspective": {{"technical": "技术面一句话", "volume": "量能一句话", "position": "位置一句话"}},
  "intelligence": {{"risk_alerts": ["风险1", "风险2"], "catalysts": ["催化1"]}},
  "battle_plan": {{"sniper_points": {{"buy_zone": "买点区间或条件", "stop_loss": "止损位", "take_profit": "止盈位"}}, "checklist": ["操作检查项1", "操作检查项2"]}},
  "outlook": {{"short_term": "1-3 日展望", "medium_term": "1-2 周展望"}},
  "risk_warning": "风险提示一句话"
}}
最后加一句：本分析仅供研究参考，不构成投资建议。"""


def _generate_with_retry(model_client, prompt, min_chars=100):
    text = model_client.generate(prompt) or ""
    text = text.strip()
    if len(text) < min_chars:
        retry = model_client.generate(prompt) or ""
        if len(retry.strip()) > len(text):
            text = retry.strip()
    return text


def _extract_json(text):
    if not text:
        return None, "empty LLM output"
    body = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)\s*```", body, re.S)
    if m:
        body = m.group(1)
    start = body.find("{")
    end = body.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None, "no JSON object in LLM output"
    try:
        return json.loads(body[start:end + 1]), None
    except json.JSONDecodeError as e:
        return None, "JSON parse failed: %s" % e


def build_analyze_prompt(quote, bare, q_source, k_source, ind, local_lines):
    """Build the Gemini prompt from fetched data. Pure function (also
    used by the local test to run the same prompt through the REST
    helper when the in-process gRPC transport is blocked by the VM
    egress proxy — see TEST_REPORT.md)."""
    if quote.get("prev_close"):
        change_pct = round((quote["price"] - quote["prev_close"]) / quote["prev_close"] * 100, 2)
    else:
        change_pct = None
    return _ANALYZE_PROMPT.format(
        name=quote.get("name") or bare, code=bare,
        quote_date=quote.get("date") or "未知日期", quote_source=q_source,
        price=quote.get("price"), prev_close=quote.get("prev_close"),
        change_pct=change_pct, open=quote.get("open"), high=quote.get("high"),
        low=quote.get("low"), volume=quote.get("volume"), amount=quote.get("amount"),
        bars=ind.get("bars"), first_date=ind.get("first_date"),
        last_date=ind.get("last_date"), kline_source=k_source or "无",
        indicators=json.dumps(ind, ensure_ascii=False),
        local_read="；".join(local_lines) or "无")


def analyze_stock(code, model_client):
    """POST /stock/analyze body. model_client None => quote+indicators only."""
    norm = normalize_code(code)
    if not norm:
        raise ValueError("轻量版只支持 A 股/指数代码，如 600519、301251、000001；%s 不支持" % code)
    bare, _ = norm
    quote, q_source, q_errors = fetch_quote(bare)
    if quote is None:
        raise RuntimeError("行情全部失败（%s），未取到任何数据，不编数字" % "; ".join(q_errors))
    bars, k_source, k_errors = ([], None, []) if _is_index(bare) else fetch_kline(bare)
    ind = compute_indicators(bars, quote) if bars else {"bars": 0, "error": "指数不取 K 线"}
    if quote.get("prev_close"):
        change_pct = round((quote["price"] - quote["prev_close"]) / quote["prev_close"] * 100, 2)
    else:
        change_pct = None
    result = {
        "source": "ZhuLinsen/daily_stock_analysis 轻量版（未搬全量上游）",
        "code": bare, "name": quote.get("name"),
        "quote": quote, "quote_source": q_source,
        "quote_errors": q_errors,
        "kline_source": k_source, "kline_errors": k_errors,
        "indicators": ind, "local_read": local_read(quote, ind),
        "news": None,
        "news_note": "未配置新闻搜索（SerpAPI/Tavily 等），本次分析不含新闻/公告，不编消息面内容。",
        "fundamental_note": "未提供 PE/PB/业绩等基本面数据（无 key 行情接口不含该字段），不编基本面数字。",
        "model": getattr(model_client, "model_name", None) if model_client else None,
        "interpretation": None,
        "interpretation_raw": None,
        "interpretation_error": None,
    }
    if model_client is None:
        result["note"] = "未配置 LLM 模型，只返回本地行情与技术指标；配好 MODEL 和 GOOGLE_API_KEY 后重启可获得 Gemini 解读。"
        return result
    prompt = build_analyze_prompt(quote, bare, q_source, k_source, ind,
                                  result["local_read"])
    raw = _generate_with_retry(model_client, prompt)
    parsed, err = _extract_json(raw)
    result["interpretation_raw"] = raw
    if err:
        result["interpretation_error"] = err + "；已保留模型原文，未编造评分。"
    else:
        result["interpretation"] = parsed
    return result


# ---------------------------------------------------------------- market review

def _fetch_sina_indices():
    try:
        r = requests.get(
            "http://hq.sinajs.cn/list=s_sh000001,s_sz399001,s_sz399006",
            headers={"Referer": "http://finance.sina.com.cn", **_UA},
            timeout=_TIMEOUT)
        r.encoding = "gbk"
        out = []
        for m in re.finditer(r'"([^"]*)"', r.text):
            f = m.group(1).split(",")
            if len(f) < 4:
                continue
            price, chg, pct = _f(f[1]), _f(f[2]), _f(f[3])
            out.append({"name": f[0], "price": price, "change": chg,
                        "change_pct": pct,
                        "prev_close": round(price - chg, 2) if price is not None and chg is not None else None,
                        "volume": _i(f[4]), "amount": _f(f[5])})
        return out, []
    except Exception as e:  # noqa: BLE001
        return [], ["sina-index: %s: %s" % (type(e).__name__, str(e)[:120])]


def _fetch_breadth():
    """Up/down counts across A-shares, Sina Market Center node=hs_a.

    The endpoint caps `num` at 100 rows per page, so the full market
    (~5,300 stocks) is fetched page by page (10 concurrent workers,
    up to 60 pages = 6,000 rows) and counted locally. `limit_up` /
    `limit_down` count moves of >= +9.9% / <= -9.9% (a rough proxy:
    STAR/ChiNext boards allow 20%, so this is not an exact 涨停 count).
    """
    from concurrent.futures import ThreadPoolExecutor

    def _page(page):
        try:
            r = requests.get(
                "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
                params={"page": page, "num": 100, "sort": "changepercent",
                        "asc": 0, "node": "hs_a", "symbol": "", "_s_r_a": "page"},
                timeout=20)
            rows = r.json()
            return rows if isinstance(rows, list) else []
        except Exception:  # noqa: BLE001 - a failed page just drops out
            return []

    try:
        with ThreadPoolExecutor(max_workers=10) as pool:
            pages = list(pool.map(_page, range(1, 61)))
        rows = [x for page in pages for x in page]
        if not rows:
            return None, ["sina-hs_a: empty list"]
        up = sum(1 for x in rows if _f(x.get("changepercent")) is not None and _f(x["changepercent"]) > 0)
        down = sum(1 for x in rows if _f(x.get("changepercent")) is not None and _f(x["changepercent"]) < 0)
        flat = sum(1 for x in rows if _f(x.get("changepercent")) == 0)
        limit_up = sum(1 for x in rows if _f(x.get("changepercent")) is not None and _f(x["changepercent"]) >= 9.9)
        limit_down = sum(1 for x in rows if _f(x.get("changepercent")) is not None and _f(x["changepercent"]) <= -9.9)
        top = [{"code": x.get("code"), "name": x.get("name"),
                "change_pct": _f(x.get("changepercent")), "price": _f(x.get("trade"))}
               for x in pages[0][:5]]
        return {"total": len(rows), "up": up, "down": down, "flat": flat,
                "limit_up": limit_up, "limit_down": limit_down,
                "pages": sum(1 for p in pages if p),
                "top_gainers": top}, []
    except Exception as e:  # noqa: BLE001
        return None, ["sina-hs_a: %s: %s" % (type(e).__name__, str(e)[:120])]


def _fetch_leading_sectors():
    """Eastmoney industry boards, best effort (502 on dev VM proxy)."""
    try:
        r = requests.get(
            "https://push2.eastmoney.com/api/qt/clist/get",
            params={"fid": "f3", "po": 0, "pn": 1, "pz": 5, "np": 1,
                    "fltt": 2, "invt": 2, "fs": "m:90+t:2",
                    "fields": "f12,f14,f2,f3"},
            timeout=_TIMEOUT)
        data = (r.json().get("data") or {}).get("diff") or []
        if not data:
            return None, ["eastmoney-board: empty diff"]
        return [{"code": d.get("f12"), "name": d.get("f14"),
                 "price": _f(d.get("f2")), "change_pct": _f(d.get("f3"))}
                for d in data], []
    except Exception as e:  # noqa: BLE001
        return None, ["eastmoney-board: %s: %s" % (type(e).__name__, str(e)[:120])]


_MARKET_PROMPT = """你是一位 A 股复盘分析师，只根据下面给出的真实大盘数据做判断，严禁编造新闻、政策、资金流向。
指数：{indices}
涨跌家数：{breadth}
领涨板块：{sectors}
领涨个股前 5：{top_gainers}
只返回以下 JSON（不要 markdown 代码块以外的任何文字）：
{{"summary": "大盘一句话总结", "bias": "偏多/偏空/震荡", "watch": ["明日关注点1", "明日关注点2"], "risk_warning": "风险提示一句话"}}
最后加一句：本复盘仅供研究参考，不构成投资建议。"""


def market_review(model_client):
    indices, idx_errors = _fetch_sina_indices()
    breadth, br_errors = _fetch_breadth()
    sectors, sec_errors = _fetch_leading_sectors()
    result = {
        "source": "ZhuLinsen/daily_stock_analysis 轻量版大盘复盘",
        "date": datetime.now().strftime("%Y-%m-%d"),
        "indices": indices, "index_errors": idx_errors,
        "breadth": breadth, "breadth_errors": br_errors,
        "leading_sectors": sectors, "sector_errors": sec_errors,
        "sectors_note": ("领涨板块未取到（东财板块接口在本机返回 502，服务器直连可能正常）；"
                         "不编板块涨幅。" if sectors is None else None),
        "model": getattr(model_client, "model_name", None) if model_client else None,
        "interpretation": None, "interpretation_raw": None,
        "interpretation_error": None,
    }
    if not indices and breadth is None:
        raise RuntimeError("大盘数据全部失败（%s），未取到任何数据" %
                           "; ".join(idx_errors + br_errors))
    if model_client is None:
        result["note"] = "未配置 LLM 模型，只返回本地大盘数据；配好 MODEL 和 GOOGLE_API_KEY 后重启可获得 Gemini 复盘解读。"
        return result
    prompt = _MARKET_PROMPT.format(
        indices=json.dumps(indices, ensure_ascii=False),
        breadth=json.dumps(breadth, ensure_ascii=False),
        sectors=json.dumps(sectors, ensure_ascii=False),
        top_gainers=json.dumps((breadth or {}).get("top_gainers"), ensure_ascii=False))
    raw = _generate_with_retry(model_client, prompt)
    parsed, err = _extract_json(raw)
    result["interpretation_raw"] = raw
    if err:
        result["interpretation_error"] = err + "；已保留模型原文，未编造结论。"
    else:
        result["interpretation"] = parsed
    return result


# ---------------------------------------------------------------- watchlist

def load_watchlist():
    try:
        with open(_WATCHLIST_FILE, encoding="utf-8") as f:
            data = json.load(f)
        codes = data.get("stocks") or []
        return [str(c) for c in codes]
    except (FileNotFoundError, ValueError, AttributeError):
        return []


def list_watchlist():
    """GET /stock/list: Zheng's watchlist with names filled when the
    quote source returns them; a missing name stays null, never guessed."""
    codes = load_watchlist()
    stocks = []
    if codes:
        symbols = []
        for c in codes:
            norm = normalize_code(c)
            if norm:
                symbols.append(norm[1])
        try:
            r = requests.get(
                "http://hq.sinajs.cn/list=%s" % ",".join(symbols),
                headers={"Referer": "http://finance.sina.com.cn", **_UA},
                timeout=_TIMEOUT)
            r.encoding = "gbk"
            names = {}
            for m in re.finditer(r'hq_str_(\w+)="([^"]*)"', r.text):
                fields = m.group(2).split(",")
                if fields and fields[0]:
                    names[m.group(1)] = fields[0]
            for c in codes:
                norm = normalize_code(c)
                stocks.append({"code": c,
                               "name": names.get(norm[1]) if norm else None})
        except Exception:  # noqa: BLE001 - names stay null, codes still listed
            stocks = [{"code": c, "name": None} for c in codes]
    return {
        "stocks": stocks,
        "count": len(stocks),
        "example": ["600519"],
        "example_note": "示例代码（贵州茅台），仅作接口示例，不是 Zheng 的持仓。",
        "note": "Zheng 的自选股（2026-12-06 提供）；名称取自实时行情接口，查不到时只留代码。",
    }


# ---------------------------------------------------------------- HTML page

STOCK_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>股票分析（轻量版）</title>
<style>
body{font-family:system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;max-width:720px;margin:2em auto;padding:0 1em;line-height:1.7;color:#24221f;background:#f7f6f1}
h1{font-size:1.4em}h2{font-size:1.15em;border-bottom:1px solid #ded9cd;padding-bottom:.3em;margin-top:1.5em}
label{display:block;margin:.6em 0 .2em}input,select{width:100%;padding:.5em;font-size:1em;box-sizing:border-box}
button{padding:.6em 1.2em;font-size:1em;margin:.8em .5em 0 0;cursor:pointer}
.muted{color:#6c675f;font-size:.9em}
.report{background:#fff;border:1px solid #ded9cd;border-radius:8px;padding:1em 1.2em;margin-top:1.2em;white-space:pre-wrap}
.status{color:#8a5a00}.fail{color:#a33}
table{border-collapse:collapse}td,th{border:1px solid #ded9cd;padding:.3em .6em;text-align:left}
</style>
</head><body>
<h1>股票分析（轻量版）</h1>
<p class="muted">来源：ZhuLinsen/daily_stock_analysis（MIT），轻量版：只取免费公开行情 + 本地技术指标 + Gemini 解读，不含新闻/公告（未配搜索 key，不编消息），仅供研究参考，不构成投资建议。</p>
<p class="muted">自选股：<span id="wl">加载中…</span></p>
<label>股票代码（A 股，如 600519、301251）<input id="code" value="301251"></label>
<button onclick="analyze()">分析这只</button>
<button onclick="review()">大盘复盘</button>
<div id="out"><p class="muted">结果会显示在这里。</p></div>
<script>
function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
async function fetchJson(path,body){
  const r=await fetch(path,{method:body?'POST':'GET',headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
  return JSON.parse(await r.text());
}
async function loadList(){
  try{
    const d=await fetchJson('/stock/list');
    document.getElementById('wl').textContent=d.stocks.map(s=>s.code+(s.name?' '+s.name:'')).join('、')||'（空）';
  }catch(e){ document.getElementById('wl').textContent='加载失败'; }
}
function render(d){
  let h='<div class="report">';
  if(d.error) return '<div class="report"><p class="fail">'+esc(d.error.message||'请求失败')+'</p></div>';
  if(d.note) h+='<p class="status">'+esc(d.note)+'</p>';
  if(d.name||d.code) h+='<h2>'+esc(d.name||'')+'（'+esc(d.code)+'）</h2>';
  if(d.quote) h+='<p>现价 '+esc(d.quote.price)+'，昨收 '+esc(d.quote.prev_close)+'，今开 '+esc(d.quote.open)+'，最高 '+esc(d.quote.high)+'，最低 '+esc(d.quote.low)+'，成交量 '+esc(d.quote.volume)+'，行情来源 '+esc(d.quote_source||'')+'</p>';
  if(d.indicators) h+='<p>指标：MA5 '+esc(d.indicators.ma5)+' / MA20 '+esc(d.indicators.ma20)+' / MA60 '+esc(d.indicators.ma60)+'，RSI14 '+esc(d.indicators.rsi14)+'，MACD '+esc(d.indicators.macd_signal)+'，量比 '+esc(d.indicators.volume_ratio)+'，60 日位置 '+esc(d.indicators.position_60d_pct)+'%</p>';
  if(d.local_read) h+='<p>'+d.local_read.map(esc).join('<br>')+'</p>';
  if(d.indices) h+='<h2>大盘复盘 '+esc(d.date||'')+'</h2>'+d.indices.map(x=>'<p>'+esc(x.name)+' '+esc(x.price)+'（'+esc(x.change_pct)+'%）</p>').join('')+(d.breadth?'<p>上涨 '+esc(d.breadth.up)+' 家 / 下跌 '+esc(d.breadth.down)+' 家 / 平盘 '+esc(d.breadth.flat)+' 家，涨停 '+esc(d.breadth.limit_up)+'，跌停 '+esc(d.breadth.limit_down)+'</p>':'')+(d.sectors_note?'<p class="status">'+esc(d.sectors_note)+'</p>':'');
  const it=d.interpretation;
  if(it){ h+='<h2>Gemini 解读</h2><p>评分 '+esc(it.score)+' / 趋势 '+esc(it.trend)+' / 建议 '+esc(it.advice)+' / 置信度 '+esc(it.confidence)+'</p>'; if(it.core_conclusion) h+='<p>'+esc(it.core_conclusion.one_sentence)+'</p>'; if(it.battle_plan&&it.battle_plan.sniper_points) h+='<p>买点 '+esc(it.battle_plan.sniper_points.buy_zone)+'，止损 '+esc(it.battle_plan.sniper_points.stop_loss)+'，止盈 '+esc(it.battle_plan.sniper_points.take_profit)+'</p>'; if(it.intelligence&&it.intelligence.risk_alerts) h+='<p>风险：'+it.intelligence.risk_alerts.map(esc).join('；')+'</p>'; if(it.summary) h+='<p>'+esc(it.summary)+'（偏向 '+esc(it.bias)+'）</p>'; }
  if(d.interpretation_error) h+='<p class="status">解读解析失败：'+esc(d.interpretation_error)+'</p>';
  if(d.news_note) h+='<p class="muted">'+esc(d.news_note)+'</p>';
  h+='<p class="muted">模型：'+esc(d.model||'未配置')+'</p></div>';
  return h;
}
async function analyze(){
  const out=document.getElementById('out');
  out.innerHTML='<p class="status">正在分析，请稍候…</p>';
  try{ out.innerHTML=render(await fetchJson('/stock/analyze',{code:document.getElementById('code').value.trim()})); }
  catch(e){ out.innerHTML='<p class="status">没拿到完整结果：'+esc(e.message)+'，请再点一次试试。</p>'; }
}
async function review(){
  const out=document.getElementById('out');
  out.innerHTML='<p class="status">正在复盘，请稍候…</p>';
  try{ out.innerHTML=render(await fetchJson('/stock/market-review',{})); }
  catch(e){ out.innerHTML='<p class="status">没拿到完整结果：'+esc(e.message)+'，请再点一次试试。</p>'; }
}
loadList();
</script>
</body></html>
"""
