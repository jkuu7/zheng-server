"""HTTP wrapper for jinchenma94/bazi-skill (Claude Skill, not a web app).

Exposes its stdlib-only pai_pan.py as JSON endpoints on the same
MingLi server, same port, same Gemini model/key:

  POST /bazi        -> chart only (pillars, dayun, liunian, shensha)
  POST /bazi/agent  -> chart + Gemini interpretation (needs MODEL + key)
  GET  /bazi        -> small HTML form page

Input JSON for /bazi and /bazi/agent:
  {
    "solar": "1990-05-15",            # solar date, or
    "lunar": "1990-04-21", "leap": false,
    "hour": "12:00",                  # or "shichen": "午"
    "sex": "男",                      # required, 男/女
    "place": "北京",                   # optional
    "deceased_year": 2010,            # optional
    "question": "分析事业和性格"       # /bazi/agent only, optional
  }
At least one of solar/lunar is required. hour and shichen are
mutually exclusive. Unknown hour -> hour pillar is "未知".
"""
import importlib.util
import json
import os
import sys
from datetime import date

_HERE = os.path.dirname(os.path.abspath(__file__))
_SKILL = os.path.join(_HERE, "bazi-skill")
_SCRIPT = os.path.join(_SKILL, "scripts", "pai_pan.py")

_spec = importlib.util.spec_from_file_location("bazi_pai_pan", _SCRIPT)
pai_pan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pai_pan)


def _read_reference(name):
    try:
        with open(os.path.join(_SKILL, "references", name), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


CLASSICAL_TEXTS = _read_reference("classical-texts.md")


def bazi_chart(payload):
    """Run pai_pan.compute on a JSON payload, return a JSON dict."""
    if not isinstance(payload, dict):
        raise ValueError("request body must be a JSON object")
    solar = payload.get("solar")
    lunar = payload.get("lunar")
    if not solar and not lunar:
        raise ValueError("至少提供 solar 或 lunar 之一")
    hour = payload.get("hour")
    shichen = payload.get("shichen")
    if hour and shichen:
        raise ValueError("hour 与 shichen 互斥，只能传一个")
    sex = payload.get("sex") or "男"
    if sex not in ("男", "女"):
        raise ValueError("sex 必须是 男 或 女")
    place = payload.get("place")
    deceased_year = payload.get("deceased_year")

    hh = mm = None
    if hour:
        hh, mm = pai_pan.parse_hour(str(hour))
    if shichen and shichen not in pai_pan.ZHI_LIST:
        raise ValueError("shichen 必须是子丑寅卯辰巳午未申酉戌亥之一")

    solar_date = None
    lunar_display = None
    if solar:
        solar_date = pai_pan.parse_iso_date(str(solar), "--solar")
    if lunar:
        lunar_date = pai_pan.parse_iso_date(str(lunar), "--lunar")
        converted = pai_pan.lunar_to_solar(
            lunar_date.year, lunar_date.month, lunar_date.day,
            leap=bool(payload.get("leap")),
        )
        lunar_display = pai_pan.format_lunar(
            lunar_date.year, lunar_date.month, lunar_date.day,
            bool(payload.get("leap")),
        )
        if solar_date is None:
            solar_date = converted

    result = pai_pan.compute(
        solar_date=solar_date,
        hour=hh,
        minute=mm,
        shichen=shichen,
        sex=sex,
        place=place,
        deceased_year=int(deceased_year) if deceased_year else None,
        lunar_display=lunar_display if lunar and solar else None,
    )
    if lunar and not solar:
        result["lunar_text"] = lunar_display

    pillars = result["pillars"]
    chart = {
        "source": "jinchenma94/bazi-skill",
        "input": {
            "solar": result["solar_text"],
            "lunar": result["lunar_text"],
            "shichen": result["shichen_text"],
            "sex": result["sex"],
            "place": result["place"],
            "zishi": result["zishi"],
        },
        "pillars": {
            "year": {"gan": pillars["year"][0], "zhi": pillars["year"][1],
                     "shishen": pillars["year"][2], "canggan": pillars["year"][3]},
            "month": {"gan": pillars["month"][0], "zhi": pillars["month"][1],
                      "shishen": pillars["month"][2], "canggan": pillars["month"][3]},
            "day": {"gan": pillars["day"][0], "zhi": pillars["day"][1],
                    "shishen": pillars["day"][2], "canggan": pillars["day"][3]},
            "hour": {"gan": pillars["hour"][0], "zhi": pillars["hour"][1],
                     "shishen": pillars["hour"][2], "canggan": pillars["hour"][3]},
        },
        "pillars_text": "".join(
            pillars[k][0] + pillars[k][1] for k in ("year", "month", "day", "hour")
            if pillars[k][0] != "未知"
        ),
        "day_master": pillars["day"][0],
        "dayun": {
            "direction": "顺排" if result["forward"] else "逆排",
            "qiyun": result["qiyun_text"],
            "rows": [
                {"seq": seq, "ages": ages, "ganzhi": gz}
                for seq, ages, gz in result["dayun_rows"]
            ],
        },
        "liunian": {
            "current_year": result["current_year"],
            "current_ganzhi": result["current_gz"],
            "years": [
                "%d年%s" % (y, pai_pan.liunian_gz(y))
                for y in result["liunian_years"]
            ],
        },
        "shensha": list(result["shensha_lines"]),
        "warnings": list(result["warnings"]),
        "report": pai_pan.format_report(result),
    }
    # 当前大运与近 5 年流年（供解读提示词用，页面也用得上）
    birth_year = solar_date.year
    age = result["current_year"] - birth_year
    current_dayun = None
    import re
    for row in chart["dayun"]["rows"]:
        nums = [int(n) for n in re.findall(r"\d+", row["ages"])]
        if len(nums) >= 2 and nums[0] <= age <= nums[-1]:
            current_dayun = {
                "seq": row["seq"],
                "ages": row["ages"],
                "ganzhi": row["ganzhi"].replace("（小运）", ""),
            }
            break
    if current_dayun is None and chart["dayun"]["rows"]:
        current_dayun = {
            "seq": chart["dayun"]["rows"][-1]["seq"],
            "ages": chart["dayun"]["rows"][-1]["ages"],
            "ganzhi": chart["dayun"]["rows"][-1]["ganzhi"].replace("（小运）", ""),
        }
    chart["current_dayun"] = current_dayun
    chart["current_age"] = age
    chart["recent_years"] = [
        "%d年%s" % (y, pai_pan.liunian_gz(y))
        for y in range(result["current_year"] - 1, result["current_year"] + 4)
    ]
    return chart


def bazi_interpret(chart, question, model_client, background=None):
    """Ask the server's Gemini model client to interpret a bazi chart.

    Classic-style reading (the version before the user's four-module
    template): grounded in the pai_pan report and the classical texts,
    structured by 日主强弱 / 十神 / 五行 / 格局 / 大运流年.
    `background` is optional known facts (e.g. job, married 2024,
    changed jobs 2025) used to calibrate 用神 and the reading.
    Returns {"model": ..., "interpretation": ...} or, with no model
    client configured, {"model": None, "interpretation": None,
    "note": ...} alongside the chart.
    """
    if model_client is None:
        return {
            "model": None,
            "interpretation": None,
            "note": "未配置 LLM 模型，只返回排盘；配好 MODEL 和 GOOGLE_API_KEY 后重启可获得 AI 解读。",
        }
    current = chart.get("current_dayun") or {}
    current_ganzhi = current.get("ganzhi") or "未知"
    background_text = (background or "").strip() or "无，按原局推断"
    prompt = (
        "你是一位精通传统子平格局法的八字命理师，熟悉《滴天髓》《穷通宝典》"
        "《子平真诠》的论命规则。\n\n"
        "论命要求：\n"
        "1. 以下排盘已按节气与早晚子时算出，以它为准，不要改动四柱、大运、流年和神煞；"
        "只用排盘里实际出现的干支、十神、藏干、神煞和大运来论断，不要引入排盘里没有的地支。\n"
        "2. 命主现在约 %d 岁，当前大运是 %s大运（%s）。\n"
        "3. 有排盘依据的直接下结论；依据不足的说明不确定，不要编造具体事件。\n"
        "4. 语言平实具体：把十神、干支组合、神煞与宫位翻译成现代生活中的场景、行业、"
        "人际关系或身体部位，不要只堆空泛形容词。\n\n"
        "# 命主基础信息\n"
        "- 性别：%s\n"
        "- 出生信息：阳历 %s，农历 %s，时辰 %s，出生地：%s\n"
        "- 已知背景校准：%s\n\n"
        "## 排盘结果（以此为准，不得改动）\n%s\n\n"
        "## 经典论命规则摘要\n%s\n\n"
        "请按以下结构解读，引用经典规则时注明出处：\n"
        "1. **日主强弱**：日主旺衰、得令得地得势情况。\n"
        "2. **十神与性格**：贴身十神与月令所主的性格、行为模式。\n"
        "3. **五行与格局**：五行流通、核心格局、用神与忌神（明确选出 1-2 个字）。\n"
        "4. **事业财运**：适合的赚钱路径、合作与破财的注意点。\n"
        "5. **婚姻感情与六亲**：夫妻宫与配偶星的状态、相处特点。\n"
        "6. **大运走势**：各步大运的主题与吉凶，点出高光与低谷阶段。\n"
        "7. **当前大运与近几年流年**：当前大运的作用与主线，近几年流年逐年简断，"
        "注明流年干支冲合了原局或大运的哪个字。\n\n"
        "## 用户问题\n%s\n"
        % (
            chart.get("current_age"),
            current_ganzhi,
            current.get("ages") or "",
            chart["input"]["sex"],
            chart["input"]["solar"],
            chart["input"]["lunar"],
            chart["input"]["shichen"],
            chart["input"]["place"] or "未提供",
            background_text,
            chart["report"],
            CLASSICAL_TEXTS,
            question or "请全面解读此八字",
        )
    )
    text = model_client.generate(prompt)
    return {"model": model_client.model_name, "interpretation": text}


BAZI_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>八字排盘 (bazi-skill)</title>
<style>
body{font-family:system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;max-width:720px;margin:2em auto;padding:0 1em;line-height:1.7;color:#24221f;background:#f7f6f1}
h1{font-size:1.4em}h2{font-size:1.15em;border-bottom:1px solid #ded9cd;padding-bottom:.3em;margin-top:1.5em}
h3{font-size:1em;margin:1em 0 .3em}
label{display:block;margin:.6em 0 .2em}input,select{width:100%;padding:.5em;font-size:1em;box-sizing:border-box}
button{padding:.6em 1.2em;font-size:1em;margin:.8em .5em 0 0;cursor:pointer}
table{border-collapse:collapse;width:100%;margin:.5em 0}
th,td{border:1px solid #ded9cd;padding:.4em .6em;text-align:center}
th{background:#f1efe7}
.pillars{font-size:1.5em;letter-spacing:.3em;text-align:center;margin:.5em 0}
.muted{color:#6c675f;font-size:.9em}
.report{background:#fff;border:1px solid #ded9cd;border-radius:8px;padding:1em 1.2em;margin-top:1.2em}
.report ul{margin:.3em 0;padding-left:1.2em}
.status{color:#8a5a00}
@media print{
  body{background:#fff;margin:0;max-width:none}
  .no-print{display:none !important}
  .report{border:none;padding:0;margin:0}
}
</style>
</head><body>
<div class="no-print">
<h1>八字排盘 (bazi-skill)</h1>
<p class="muted">阳历或农历填一个即可；时辰可填钟点或时辰地支。来源：jinchenma94/bazi-skill，排盘脚本只用 Python 标准库，解读由 Gemini 生成，仅供参考。</p>
<form id="f">
<label>阳历生日 <input name="solar" type="date" value="1990-05-15"></label>
<label>农历生日 <input name="lunar" type="date"></label>
<label><input name="leap" type="checkbox" style="width:auto"> 农历闰月</label>
<label>出生钟点 <input name="hour" type="time" value="12:00"></label>
<label>或时辰 <select name="shichen"><option value="">(用钟点)</option><option>子</option><option>丑</option><option>寅</option><option>卯</option><option>辰</option><option>巳</option><option>午</option><option>未</option><option>申</option><option>酉</option><option>戌</option><option>亥</option></select></label>
<label>性别 <select name="sex"><option>男</option><option>女</option></select></label>
<label>出生地 <input name="place" placeholder="如：北京"></label>
<label>已知背景（可选，填1-2条已发生事实能大幅提高准确率）<input name="background" placeholder="如：目前从事IT行业 / 2024年已婚 / 2025年换过工作"></label>
<label>问题 <input name="question" value="请全面解读此八字"></label>
<button type="button" onclick="go('/bazi')">只排盘</button>
<button type="button" onclick="go('/bazi/agent')">排盘 + AI 解读</button>
</form>
</div>
<div id="out"><p class="muted no-print">结果会显示在这里。</p></div>
<div class="no-print" id="actions" style="display:none">
<button type="button" onclick="window.print()">导出 PDF</button>
<button type="button" onclick="copyReport()">复制报告</button>
<p class="muted">点“导出 PDF”后，在打印对话框里选“存储为 PDF”即可保存。</p>
</div>
<script>
function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
function md(t){
  // 小范围 Markdown 渲染：标题、粗体、列表、段落，原始字符不再原样输出
  const lines=String(t||'').split(/\\n/); let html='', inList=false;
  for(const raw of lines){
    const line=raw.trim();
    if(!line){ if(inList){html+='</ul>';inList=false;} continue; }
    const h=line.match(/^(#{1,3})\\s+(.*)$/);
    if(h){ if(inList){html+='</ul>';inList=false;} html+='<h3>'+esc(h[2]).replace(/\\*\\*(.+?)\\*\\*/g,'<strong>$1</strong>')+'</h3>'; continue; }
    const li=line.match(/^[-*]\\s+(.*)$/);
    if(li){ if(!inList){html+='<ul>';inList=true;} html+='<li>'+esc(li[1]).replace(/\\*\\*(.+?)\\*\\*/g,'<strong>$1</strong>')+'</li>'; continue; }
    if(inList){html+='</ul>';inList=false;}
    html+='<p>'+esc(line).replace(/\\*\\*(.+?)\\*\\*/g,'<strong>$1</strong>')+'</p>';
  }
  if(inList) html+='</ul>';
  return html;
}
function render(d){
  const p=d.pillars, cols=['year','month','day','hour'], names=['年柱','月柱','日柱','时柱'];
  let h='<div class="report"><h2>八字排盘报告</h2>';
  h+='<p>阳历：'+esc(d.input.solar)+'　农历：'+esc(d.input.lunar)+'　时辰：'+esc(d.input.shichen)+'　性别：'+esc(d.input.sex);
  if(d.input.place) h+='　出生地：'+esc(d.input.place);
  h+='</p><div class="pillars">'+esc(d.pillars_text)+'</div>';
  h+='<p>日主：'+esc(d.day_master)+'　'+esc(d.input.zishi!=='无'?'子时：'+d.input.zishi:'')+'</p>';
  h+='<h2>四柱</h2><table><tr><th></th>'+names.map(n=>'<th>'+n+'</th>').join('')+'</tr>';
  for(const row of [['gan','天干'],['zhi','地支'],['shishen','十神'],['canggan','藏干']]){
    h+='<tr><td>'+row[1]+'</td>'+cols.map(c=>'<td>'+esc(p[c][row[0]])+'</td>').join('')+'</tr>';
  }
  h+='</table>';
  h+='<h2>大运</h2><p>方向：'+esc(d.dayun.direction)+'　起运：'+esc(d.dayun.qiyun);
  if(d.current_dayun) h+='　当前约'+esc(d.current_age)+'岁，行'+esc(d.current_dayun.ganzhi)+'大运（'+esc(d.current_dayun.ages)+'）';
  h+='</p><table><tr><th>大运</th><th>年龄</th><th>干支</th></tr>';
  for(const r of d.dayun.rows) h+='<tr><td>'+esc(r.seq)+'</td><td>'+esc(r.ages)+'</td><td>'+esc(r.ganzhi)+'</td></tr>';
  h+='</table>';
  h+='<h2>流年</h2><p>当前：'+esc(d.liunian.current_year)+'年'+esc(d.liunian.current_ganzhi)+'</p><p class="muted">'+esc(d.liunian.years.join('、'))+'</p>';
  if(d.shensha&&d.shensha.length){ h+='<h2>神煞</h2><ul>'+d.shensha.map(s=>'<li>'+esc(s.replace(/^-\\s*/,''))+'</li>').join('')+'</ul>'; }
  if(d.warnings&&d.warnings.length){ h+='<h2>提示</h2><ul>'+d.warnings.map(w=>'<li>'+esc(w)+'</li>').join('')+'</ul>'; }
  const it=d.interpretation;
  if(it&&it.interpretation){ h+='<h2>AI 解读</h2>'+md(it.interpretation); }
  else if(it&&it.note){ h+='<p class="status">'+esc(it.note)+'</p>'; }
  h+='<p class="muted">命理分析仅供参考，人生在于自身的努力和选择。</p></div>';
  return h;
}
async function fetchJson(path,body){
  // 网络偶尔会截断大响应导致 JSON 解析失败，自动重试 3 次
  let lastErr=null;
  for(let i=0;i<3;i++){
    try{
      const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
      const text=await r.text();
      return JSON.parse(text);
    }catch(e){ lastErr=e; await new Promise(r=>setTimeout(r,500)); }
  }
  throw lastErr;
}
async function go(path){
  const out=document.getElementById('out');
  out.innerHTML='<p class="status">正在排盘，请稍候…</p>';
  document.getElementById('actions').style.display='none';
  const f=document.getElementById('f'), d=new FormData(f), p={};
  for(const [k,v] of d.entries()){ if(v!==''&&v!==null) p[k]=v; }
  p.leap=d.get('leap')==='on';
  if(p.shichen) delete p.hour;
  try{
    const data=await fetchJson(path,p);
    if(data.error) throw new Error(data.error.message||'请求失败');
    out.innerHTML=render(data);
    document.getElementById('actions').style.display='block';
    window.scrollTo(0,out.offsetTop);
  }catch(e){
    out.innerHTML='<p class="status">没拿到完整结果：'+esc(e.message)+'，请再点一次试试。</p>';
  }
}
function copyReport(){
  const t=document.querySelector('.report').innerText;
  navigator.clipboard.writeText(t).then(()=>alert('报告已复制'));
}
</script>
</body></html>
"""
