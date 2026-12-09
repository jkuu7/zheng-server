# MingLi + bazi-skill + human-writing + masters + stock — Nodaroo 部署

来源：muxiawei-ai/mingli-bench（MIT）+ jinchenma94/bazi-skill（MIT）
+ KKKKhazix/human-writing 1.2.0（MIT，活人感写作）
+ alchaincyf/nuwa-skill 2.0.2（MIT，女娲 · Skill造人术）
+ ZhuLinsen/daily_stock_analysis（MIT，股票智能分析系统，76k 星）。
同一台服务器、同一个端口（`python main.py`，监听 0.0.0.0:$PORT）跑五个服务，
LLM 共用服务器 `.env` 里的 `MODEL=gemini-3.5-flash-lite` 和 `GOOGLE_API_KEY`，
不用另配 key。

本地测试 2026-12-06 通过，详见 TEST_REPORT.md（测试报告不打进 zip）。

## 新增接口（stock，轻量版）

上游全量（82 个依赖：akshare / efinance / tushare / pytdx / baostock /
yfinance / pandas / FastAPI / uvicorn / discord.py 等，约 107M，自带
FastAPI 跑 8000 端口）不适合这台免费小服务器，没有原样搬。
轻量版只提炼了上游的分析链路与输出结构，用标准库 + requests + 服务器
现有的 google-generativeai 模型客户端实现：

- GET /stock — 股票分析表单页（输代码 / 大盘复盘）
- GET /stock/list — Zheng 的自选股（2026-12-06 提供）：
  301251 威尔高、301682 宏明电子、301319 唯特偶、002962 五方光电
  （名称由行情接口实时查，查不到只留代码，不编持仓）
- POST /stock/analyze — `{"code":"301251"}`，返回实时行情 + 本地技术指标
  （MA5/10/20/60、RSI6/14、MACD、量比、5/20/60 日涨跌、60 日位置）
  + Gemini 解读（评分 0-100 / 趋势 / 建议 / 置信度 / 核心结论 /
  技术·量能·位置 / 风险与催化 / 买卖点与止损止盈 / 操作清单 /
  短中期展望 / 风险提示）。无模型时只返回行情与指标。
  只支持 A 股/指数；港股/美股返回 400 明确拒绝，不猜。
  新闻/公告、PE/PB/业绩不在内：轻量版未配新闻搜索 key，无 key
  行情接口也不含基本面字段，接口会明确写“未提供”，不编数字。
- POST /stock/market-review — 大盘复盘：上证/深证/创业板指数 +
  全市场涨跌家数（新浪 hs_a 分页统计）+ 领涨个股前 5 + 领涨板块
  （东财板块接口，本机代理返回 502 时为 null 并注明，不编）+
  Gemini 复盘解读（无模型时只返回数据）。

原有接口不变：GET /、/health、/bazi、/write、/masters；POST /chart、/agent、
/bazi、/bazi/agent、/write、/write/rewrite、/write/check、/masters/chat、
/masters/distill、/masters/tts。

## 行情源（均无需 key，按顺序尝试，失败明确报错）

- 行情：新浪 hq.sinajs.cn（本机实测可用）→ 腾讯 qt.gtimg.cn（本机超时，
  服务器直连可能正常）→ 东财 push2（本机 502，服务器直连可能正常）
- K 线（约 120 根，前复权）：腾讯 web.ifzq.gtimg.cn（本机可用）→
  东财 push2his（本机可用）
- 指数：新浪 s_sh000001 / s_sz399001 / s_sz399006（本机可用）
- 涨跌家数：新浪 Market_Center hs_a，分 100 行/页并行拉全市场（本机可用）
- 领涨板块：东财板块 clist（本机 502，失败即 null + 注明）

## 文件

- main.py — Nodaroo 启动入口（已加 /stock 四条路由与 /health 列表）
- stock_api.py — 股票服务的 HTTP 包装（行情/K 线/指标/Gemini 提示词/复盘/自选股）
- stock_watchlist.json — 自选股代码（4 只，名称不写死，运行时查）
- bazi_api.py / write_api.py / masters_api.py / masters_tts.py / masters_data.json — 未动
- requirements.txt — python-dotenv, tqdm, requests, openai,
  google-generativeai + edge-tts==7.4.2（stock 未新增任何依赖）
- mingli-bench/、bazi-skill/、human-writing/ — 上游副本（未变）

## Nodaroo 步骤

1. 面板 python-server（https://panel.nodaroo.com/server/19e3cc3e）Files 上传
   `stock-nodaroo.zip`（先把服务器上旧的 zip 改名备份，再上传新包并解压覆盖）
   （Cloudflare 验证必须用 Zheng 的 iPhone 设备浏览器，云端浏览器过不了验证）
2. Console：`pip install -r requirements.txt`（已装过可跳过；stock 未新增依赖）
3. Startup 启动命令：`python main.py`（不变）
4. Start，Console 看到 `MingLi API server running`，访问 /health 应显示
   `"service": "mingli-bench + bazi-skill + human-writing + masters + stock"`，
   endpoints 含 `/stock`、`/stock/list`、`/stock/analyze`、`/stock/market-review`，
   model 为 `gemini-3.5-flash-lite`。服务器根目录的 `.env`（MODEL + GOOGLE_API_KEY）
   不要动，解压覆盖不要删它。

## 上线后验证（按顺序）

1. `GET /health` — model 不是 null，service 含 stock
2. `GET /stock/list` — 4 只：301251 威尔高、301682 宏明电子、301319 唯特偶、002962 五方光电
3. `POST /stock/analyze` `{"code":"301251"}` — 200，含行情、指标与 Gemini 解读
   （评分/趋势/建议齐全；这是第一次在服务器进程内真实跑 Gemini 解读，
   本地因出口代理问题只能用 REST 方式验证提示词与解析，见 TEST_REPORT.md）
4. `POST /stock/market-review` `{}` — 200，含三大指数与涨跌家数
5. 回归：POST /chart、/agent、/bazi、/bazi/agent、/write/check、GET /masters/list 仍正常
