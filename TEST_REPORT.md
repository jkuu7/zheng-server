# Stock（daily_stock_analysis 轻量版）— 本地测试报告 2026-12-06

本地包：`~/workspace/stock-deploy/`，zip 见 `stock-nodaroo.zip`。
服务器仍是 Nodaroo python-server（se5.nodaroo.fun:26031），本地测试端口
18041（无模型）/ 18042（有模型），测试时间 2026-12-06 23:2x CST。
当日是周日，行情为 2026-12-04（周五）收盘数据。

自选股（Zheng 2026-12-06 23:19 CST 提供）：301251 威尔高、301682 宏明电子、
301319 唯特偶、002962 五方光电。名称由新浪行情接口实时查到，不是我编的。

## 0. 上游提炼（只读代码，未执行上游 main.py/server.py，未装上游 requirements）

- 链路（`src/core/pipeline.py` + `src/services/analyzer_service.py`）：
  实时行情 → 约 60 个交易日 K 线（约 89 天，算 MA60）→ 技术指标 →
  基本面 → 新闻/搜索情报 → LLM → AnalysisResult + 决策仪表盘。
- AnalysisResult（`src/analyzer.py:2144`）：sentiment_score 0-100
  （>70 强烈看多，>60 看多，40-60 震荡，<40 看空）、trend_prediction、
  operation_advice（买入/加仓/持有/减仓/卖出/观望）、decision_type、
  confidence；仪表盘：core_conclusion.one_sentence、
  data_perspective、intelligence{risk_alerts[], catalysts[]}、
  battle_plan{sniper_points{buy_zone, stop_loss, take_profit}, checklist[]}、
  phase_decision。轻量版提示词照此结构要 JSON（phase_decision 未要，
  轻量版不做多 Agent 编排）。
- Gemini 配置（`src/config.py`）：GEMINI_API_KEY / GEMINI_API_KEYS，
  GEMINI_MODEL 默认 gemini-4-hydrogen、GEMINI_MODEL_FALLBACK
  gemini-3.5-flash-lite、temperature 0.7、重试 5 次，经 LiteLLM
  以 `gemini/<model>` 调用。轻量版复用服务器现有模型客户端
  （原生 google-generativeai，MODEL=gemini-3.5-flash-lite），
  temperature 同样 0.7。
- 大盘复盘（`src/core/market_review.py`）：主要指数、涨跌家数、
  涨跌停、领涨板块/领涨题材。轻量版取指数 + 涨跌家数 + 领涨个股前 5 +
  领涨板块（东财接口失败时为 null，不编）。
- 上游 AGENTS.md 已读：做减法、稳定性优先、不写死密钥/模型名/端口。
  轻量版遵守了这条：不搬全量，只做最小可用链路。

## 1. 执行风险检查

- 只读了上游 `src/`、`data_provider/`、`AGENTS.md` 与 README；
  没有执行 `main.py` / `server.py` / `webui.py`，没有
  `pip install -r requirements.txt`（上游），没有运行任何上游脚本。
- 上游代码里没有发现凭证外发/可疑行为：key 只从环境变量读
  （`GEMINI_API_KEY` 等），config 打印时各 token 均为 `<redacted>`；
  唯一 `eval` 在 `main.py:142` 是 `engine.eval("1 + 1")` 自检，
  与部署无关。通知渠道（Telegram/Discord/Slack/邮箱）只在用户配了
  webhook/token 后才发，轻量版一个都没接。
- 本地构建只复制了 masters-deploy 的文件（`cp -r` 后删了
  `__pycache__` / 旧 zip / 旧 TEST_REPORT.md）；`find` 确认
  stock-deploy 下无 `.git` / `*hook*` / `.env` / key。
  zip 里也没有 `.git` / `__pycache__` / `.env` / key（grep 无 AIza）。
- 部署包依赖与原来完全一致，未新增任何依赖。

## 2. 行情源实测（本机出口代理环境）

| 源 | 结果 |
|---|---|
| 新浪行情 hq.sinajs.cn（A 股/指数） | 200，可用；4 只自选股名称与价格均取到 |
| 腾讯行情 qt.gtimg.cn | 超时（本机代理）；作第二顺位，服务器直连可能正常 |
| 东财行情 push2 stock/get | 502（本机代理）；作第三顺位，服务器直连可能正常 |
| 腾讯 K 线 web.ifzq.gtimg.cn fqkline | 200，可用；120 根，前复权 |
| 东财 K 线 push2his kline/get | 200，可用（备用） |
| 新浪指数 s_sh000001/s_sz399001/s_sz399006 | 200，可用 |
| 新浪 hs_a 全市场（涨跌家数） | 200，可用（见 §3 的分页修复） |
| 东财板块 clist（领涨板块） | 502（本机代理）；失败即 null + 注明，服务器直连可能正常 |

## 3. 测试中发现并修复的两个 bug

1. **量比单位错（已修复）**：第一版量比 301251 算出 90.15。
   根因是 K 线成交量单位是 手、行情成交量单位是 股，
   直接相除放大了约 100 倍。修复：两处 K 线解析把成交量 ×100
   换算成股；量比改用 K 线内部（最后一根 / 前 5 根均量）计算，
   不再混用两个源的单位。修复后 4 只量比为 0.90 / 0.71 / 1.20 / 1.00，
   与 12-04 当天成交量量级一致。Gemini 第二次验证也确认量比 0.90
   表述正确。教训：凡是跨源相除的量，先对单位。
2. **涨跌家数只取了第一页（已修复）**：新浪 hs_a 接口 `num` 上限
   100 行/页，第一版 `num=6000` 只拿到 100 只（全是涨幅前 100），
   上涨 100 / 下跌 0 是错的。修复：100 行/页并行拉 60 页（10 并发，
   约 10 秒），5581 只全量统计：上涨 460 / 下跌 5095 / 平盘 26，
   涨幅 ≥9.9% 42 家、跌幅 ≤-9.9% 132 家，与三大指数当日
   -1.24% / -3.03% / -4.48% 的普跌一致。`limit_up/down` 是
   ±9.9% 的粗略口径（科创/创业板可涨 20%），不是精确涨跌停数，
   已在代码注释与本报告写明。

另有一次偶发：重跑时 301319 的腾讯 K 线某次返回不足 20 根，
东财备用也同时失败，接口按设计返回了 indicators 带 error、
kline_errors 具名（未编数字、未崩溃）；紧接着重查即恢复 120 根。
属于上游接口波动，轻量版已按“失败具名”处理。

## 4. 本地无模型测试（PORT=18041，model=null）

| 测试 | 结果 |
|---|---|
| GET /health | 200，service 含 stock，endpoints 含 /stock、/stock/list、/stock/analyze、/stock/market-review，model null |
| GET /stock | 200，表单页 4766 字节 |
| GET /stock/list | 200，4 只，名称齐全：301251 威尔高、301682 宏明电子、301319 唯特偶、002962 五方光电 |
| POST /stock/analyze 301251 | 200，威尔高 52.51（昨收 57.09，-8.02%），sina + tencent-kline，120 根，MA20 47.23，RSI14 62.8，MACD 金叉，量比 0.90，无模型只返行情+指标 |
| POST /stock/analyze 301682 | 200，宏明电子 88.00（昨收 92.65，-5.02%），120 根，RSI14 50.3，MACD 金叉，量比 0.71 |
| POST /stock/analyze 301319 | 200，唯特偶 52.80（昨收 58.77，-10.16%），120 根，RSI14 53.8，MACD 金叉，量比 1.20 |
| POST /stock/analyze 002962 | 200，五方光电 11.41（昨收 12.00，-4.92%），120 根，RSI14 44.0，MACD 金叉，量比 1.00 |
| POST /stock/market-review | 200，上证 3618.689（-1.24%）、深证 10701.06（-3.03%）、创业板 2354.09（-4.48%）；涨跌 460/5095/26；领涨板块 null（东财 502，已注明） |
| POST /stock/analyze hk00700 | 400，明确拒绝港股，不猜 |
| POST /stock/analyze 缺 code | 400，`code 不能为空` |
| POST /chart（回归） | 200，1978-04-05 18:00 → 戊午/丙辰/丁酉/己酉 |
| POST /bazi（回归） | 200，pillars_text 戊午丙辰丁酉己酉，day_master 丁 |
| GET /write（回归） | 200，5123 字节 |
| POST /write/check（回归） | 200，passed，汉字数 12 |
| GET /masters/list（回归） | 200，16 位 |

## 5. 真实 Gemini 测试（custom.gemini 凭证机制，key 未进任何文件/日志）

**服务器进程内调用未通过（本机环境限制，不是代码问题）：**
PORT=18042，MODEL=gemini-3.5-flash-lite，GOOGLE_API_KEY 用
`dynamic_credential_entry("custom.gemini")` 的 surrogate 注入进程环境
（未打印、未落盘）。/health 正常显示 model 为 gemini-3.5-flash-lite，
说明客户端构造成功；但 POST /stock/analyze 在 120 秒超时。
服务器日志显示 google-generativeai 的 gRPC 传输在本机出口代理上
握手失败：`CERTIFICATE_VERIFY_FAILED: self signed certificate in
certificate chain`（代理 MITM 证书不在 gRPC 自带根证书里），
与之前 Edge TTS WebSocket 被代理搞坏是同一类本机环境问题。
Nodaroo 服务器是直连互联网、无 MITM 代理，mingli 的 /agent 在
线上跑 Gemini 正常，所以服务器进程内调用预期正常——但**必须在
上线后按 README 验证第 3 步实测**，本地无法代替。

**同一提示词经 REST 方式验证通过（只跑 301251 一只，不浪费额度）：**
用 `custom.gemini` 的 `gemini.py` 助手（urllib + surrogate，
同凭证机制）直接调 `generateContent`，提示词与服务器内
`stock_api.build_analyze_prompt` 生成的完全一致（1594 字，
temperature 0.7），2.9 秒返回，`_extract_json` 解析通过：
score **45**、trend **震荡**、advice **观望**、confidence **中**；
核心结论“威尔高今日大幅下挫跌逾 8%，均线纠缠，短期面临回调压力，
建议保持观望”；量能“量比 0.90，未见异常放大”；止损 46.00；
风险项含“基本面与新闻数据未提供，存在信息盲区风险”
（模型自己承认了数据边界，没有编消息面）。
修正前那版提示词（量比 90.15）模型也原样引用了错误数字，
证明提示词里的数字会被模型直接采用——量比 bug 的修复是必要的，
且已验证。

## 6. 已知限制

- 轻量版无新闻/公告、无 PE/PB/业绩：未配新闻搜索 key，无 key
  行情接口也不含基本面字段；接口明确写“未提供”，不编。
  想补需另配 SerpAPI/Tavily 等 key（上游支持，轻量版未接）。
- 仅 A 股/指数；港股/美股/日股等返回 400。
- 领涨板块依赖东财板块接口，本机 502；服务器直连若仍失败，
  该字段保持 null + 注明，不影响其余复盘数据。
- 大盘复盘拉全市场约 10 秒（56 页并行），属正常耗时。
- 本地未验证服务器进程内 Gemini 调用（见 §5），上线后必须实测。

## 7. 打包

- `stock-nodaroo.zip` **2.3M，286 个文件**（masters 的 284 + stock_api.py、
  stock_watchlist.json），含 README_DEPLOY.md，
  不含 TEST_REPORT.md、`.git`、`__pycache__`、`.env`、key。
- main.py diff（相对 masters-deploy）：仅 docstring（FIVE 服务 +
  stock 说明 + 历史行）、`import stock_api`、/stock 与 /stock/list
  的 GET 路由、/health 的 service 与 endpoints、/stock/analyze 与
  /stock/market-review 的 POST 路由、启动打印加 stock；
  bazi_api.py / write_api.py / masters_api.py / masters_tts.py /
  masters_data.json 一字未动。

## 8. 上线后验证（给父代理）

1. `GET /health` — service 含 stock，model 为 gemini-3.5-flash-lite
2. `GET /stock/list` — 4 只，名称齐全
3. `POST /stock/analyze` `{"code":"301251"}` — 200，含行情、指标
   与 Gemini 解读（评分/趋势/建议齐全）← 本地未验证的唯一环节
4. `POST /stock/market-review` `{}` — 200，含三大指数与涨跌家数
5. 回归：POST /chart、/agent、/bazi、/bazi/agent、/write/check、
   GET /masters/list 仍正常
