"""HTTP wrapper for alchaincyf/nuwa-skill (女娲 · Skill造人术, v2.0.2).

Exposes the distilled masters as JSON endpoints on the same Nodaroo
server, same port, same Gemini model/key as bazi-skill / human-writing:

  GET  /masters          -> small HTML test page (list + chat + distill)
  GET  /masters/list     -> [{"id","name","field","tagline","built_in"}]
  GET  /masters/<id>     -> full compact profile for that master
  POST /masters/chat     -> chat with a master (built-in or custom profile)
  POST /masters/distill  -> distill a NEW master from a name (simplified)

Built-in masters are the 15 pre-distilled examples shipped with
nuwa-skill, condensed by build_masters.py into masters_data.json
(~3.5-5.5k chars each, copied — never invented — from the source
SKILL.md files; quotes in the profiles are verbatim substrings of
those files). Only ONE master's compact profile is sent per chat
call, never all 15 at once.

POST /masters/chat input:
  {
    "master_id": "munger",            # or "profile": {...} for a custom master
    "message": "这笔投资靠谱吗？",     # required
    "history": [{"role": "user", "content": "..."},
                {"role": "assistant", "content": "..."}]  # optional, last 10 kept
  }

POST /masters/distill input:
  {
    "name": "段永平",                  # required
    "focus": "投资 / 企业经营",        # optional
    "materials": ["...", "..."]        # optional: books, interviews, facts
  }
This is the SIMPLIFIED distillation the user was told about: one
Gemini call from the model's own knowledge of public material, no
six-route research, no blind validation. The returned profile says
what is uncertain in its boundaries; the Space (not the server) is
the source of truth for custom masters, but the server also appends
each distilled master to masters_custom.json so a restart keeps it.

Honesty rules (from nuwa SKILL.md 窄桥): never invent a quote or a
fact the model is unsure of; recorded vs inferred must stay apart;
the reply is a distilled perspective from public material, not the
person themselves.
"""
import json
import os
import re

_HERE = os.path.dirname(os.path.abspath(__file__))
_DATA_FILE = os.path.join(_HERE, "masters_data.json")
_CUSTOM_FILE = os.path.join(_HERE, "masters_custom.json")


def _load_json_file(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def _load_builtin():
    data = _load_json_file(_DATA_FILE, {})
    if isinstance(data, dict):
        return data.get("masters") or []
    return data if isinstance(data, list) else []


def _load_custom():
    data = _load_json_file(_CUSTOM_FILE, [])
    return data if isinstance(data, list) else []


def _save_custom(masters):
    tmp = _CUSTOM_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(masters, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _CUSTOM_FILE)


BUILTIN = _load_builtin()


def all_masters():
    """Built-in masters plus custom ones (custom wins on id clash)."""
    by_id = {m["id"]: m for m in BUILTIN if isinstance(m, dict)}
    for m in _load_custom():
        if isinstance(m, dict) and m.get("id"):
            by_id[m["id"]] = m
    return list(by_id.values())


def list_masters():
    return [{
        "id": m.get("id"),
        "name": m.get("name"),
        "field": m.get("field"),
        "tagline": m.get("tagline"),
        "built_in": bool(m.get("built_in", True)),
    } for m in all_masters()]


def get_master(master_id):
    for m in all_masters():
        if m.get("id") == master_id:
            return m
    return None


def _trunc(text, limit):
    text = str(text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "……"


def _profile_text(profile):
    """Render one compact profile as prompt text (one master only)."""
    moves = "\n".join(
        "- %s（%s）：%s" % (
            m.get("name", ""),
            m.get("when", "") or "遇到相关问题时",
            m.get("how", ""))
        for m in (profile.get("moves") or [])[:8])
    models = "\n".join(
        "- %s：%s%s" % (
            m.get("name", ""),
            m.get("summary", ""),
            ("（失效情形：%s）" % m["fails_when"])
            if m.get("fails_when") else "")
        for m in (profile.get("models") or [])[:7])
    heur = "\n".join("- %s" % h for h in (profile.get("heuristics") or [])[:10])
    voice = profile.get("voice") or {}
    quotes = voice.get("quotes") or []
    quotes_text = ("\n原话（只引用下面这些经过核对的原话，不要编新的）：\n"
                   + "\n".join("- “%s”" % q for q in quotes[:2])) \
        if quotes else "\n（没有经过核对的原话可用，不要编造引语。）"
    boundaries = "\n".join("- %s" % b for b in (profile.get("boundaries") or [])[:6])
    misread = "\n".join("- %s" % b for b in (profile.get("misreadings") or [])[:5])
    return (
        "## 人物：%s（%s）\n%s\n\n"
        "## 身份\n%s\n\n"
        "## 招式（遇到某类问题时他具体怎么做）\n%s\n\n"
        "## 心智模型\n%s\n\n"
        "## 快速判断（启发式）\n%s\n\n"
        "## 说话方式\n%s%s\n\n"
        "## 边界（不熟悉 / 会看走眼的地方）\n%s\n\n"
        "## 常见误读\n%s"
        % (profile.get("name", ""), profile.get("field", ""),
           profile.get("tagline", ""), profile.get("identity", ""),
           moves, models, heur, voice.get("style", ""), quotes_text,
           boundaries, misread)
    )


def build_chat_prompt(profile, message, history=None):
    """Build the chat prompt. Returns (prompt, info). Pure function."""
    if not isinstance(profile, dict) or not profile.get("name"):
        raise ValueError("profile 缺少 name，无法扮演")
    if not isinstance(message, str) or not message.strip():
        raise ValueError("message 不能为空")
    history = history or []
    if not isinstance(history, list):
        raise ValueError("history 必须是数组")
    history = history[-10:]
    hist_lines = []
    for turn in history:
        if not isinstance(turn, dict):
            continue
        role = turn.get("role")
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        if role == "assistant":
            hist_lines.append("大师：%s" % _trunc(content, 800))
        else:
            hist_lines.append("用户：%s" % _trunc(content, 800))
    hist_text = ("\n\n## 前面的对话\n" + "\n".join(hist_lines)) if hist_lines else ""
    prompt = (
        "你是下面这位人物的思维视角，不是他本人。你按他公开言行里"
        "提炼出来的招式、心智模型和说话方式回答，用第一人称“我”说话。\n\n"
        "硬规则：\n"
        "- 只按下面档案里的框架回答，不要编造他没说过的话、没做过的事、"
        "没有出处的数字和日期；拿不准的就明说“这是按他的思路推的，"
        "不是他亲口说过的”，不要说成事实。\n"
        "- 档案里没有记录的事，不要说“他从没谈过”，材料里没有不等于没说过。\n"
        "- 他的盲区如果会影响用户的决定，用一句话点出来。\n"
        "- 回答用中文，除非用户用英文提问。\n"
        "- 不要每段都重复他的口头禅，也不要列一二三来凑结构；"
        "先给判断，再讲一件具体的事或一个具体做法。\n\n"
        "%s%s\n\n"
        "## 用户现在的问题\n%s\n\n"
        "只交回答本身。不要解释你是谁、不要重复上面的档案、不要加"
        "“作为 AI”之类的免责开场。"
        % (_profile_text(profile), hist_text, message.strip())
    )
    info = {
        "master_id": profile.get("id"),
        "master_name": profile.get("name"),
        "history_turns": len(hist_lines),
        "prompt_chars": len(prompt),
    }
    return prompt, info


def chat(payload, model_client):
    """Chat with a master. Returns a JSON dict."""
    if not isinstance(payload, dict):
        raise ValueError("request body must be a JSON object")
    message = (payload.get("message") or "").strip()
    if not message:
        raise ValueError("message 不能为空")
    profile = payload.get("profile")
    master_id = (payload.get("master_id") or "").strip()
    if isinstance(profile, dict) and profile.get("name"):
        pass
    elif master_id:
        profile = get_master(master_id)
        if profile is None:
            raise LookupError("没有这个大师：%s" % master_id)
    else:
        raise ValueError("master_id 或 profile 必须给一个")
    prompt, info = build_chat_prompt(profile, message, payload.get("history"))
    if model_client is None:
        return dict(info, model=None, reply=None,
                    note="未配置 LLM 模型，无法对话；配好 MODEL 和 "
                         "GOOGLE_API_KEY 后重启。")
    text = _generate_with_retry(model_client, prompt, min_chars=20)
    result = dict(info)
    result["model"] = getattr(model_client, "model_name", None)
    result["reply"] = text
    result["chars"] = len(text)
    result["disclaimer"] = ("这是按 %s 公开言行提炼的思维视角，"
                             "不是他本人。" % profile.get("name", ""))
    return result


def _generate_with_retry(model_client, prompt, min_chars=50):
    """One retry on empty / suspiciously short output (the Nodaroo
    proxy occasionally truncates large responses)."""
    text = model_client.generate(prompt)
    if text is None:
        text = ""
    text = text.strip()
    if len(text) < min_chars:
        retry = model_client.generate(prompt)
        if retry and len(retry.strip()) > len(text):
            text = retry.strip()
    return text


def _extract_json(text):
    """Pull the first {...} JSON object out of model output."""
    if not text:
        raise ValueError("模型没有返回内容")
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型没有返回 JSON：%s" % text[:200])
    try:
        return json.loads(text[start:end + 1])
    except ValueError:
        cleaned = re.sub(r"```(?:json)?", "", text)
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        return json.loads(cleaned[start:end + 1])


def _slugify(name):
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    return slug or "master"


def _validate_distill_profile(raw, fallback_name):
    """Validate + normalise a distilled profile. Raises ValueError."""
    if not isinstance(raw, dict):
        raise ValueError("蒸馏结果不是 JSON 对象")
    for key in ("name", "identity", "moves", "models", "heuristics",
                "voice", "boundaries", "misreadings"):
        if key not in raw or raw[key] in (None, "", [], {}):
            raise ValueError("蒸馏结果缺少字段：%s" % key)
    moves = []
    for m in (raw.get("moves") or [])[:8]:
        if not isinstance(m, dict) or not m.get("name"):
            continue
        moves.append({
            "name": _trunc(m.get("name"), 30),
            "when": _trunc(m.get("when"), 80),
            "how": _trunc(m.get("how"), 180),
        })
    models = []
    for m in (raw.get("models") or [])[:7]:
        if not isinstance(m, dict) or not m.get("name"):
            continue
        models.append({
            "name": _trunc(m.get("name"), 30),
            "summary": _trunc(m.get("summary"), 180),
            "fails_when": _trunc(m.get("fails_when"), 80),
        })
    voice = raw.get("voice") or {}
    if isinstance(voice, str):
        voice = {"style": voice, "quotes": []}
    profile = {
        "id": _slugify(raw.get("id") or raw.get("name") or fallback_name),
        "name": _trunc(raw.get("name") or fallback_name, 30),
        "field": _trunc(raw.get("field"), 60),
        "tagline": _trunc(raw.get("tagline"), 110),
        "identity": _trunc(raw.get("identity"), 500),
        "moves": moves,
        "models": models,
        "heuristics": [_trunc(h, 120) for h in (raw.get("heuristics") or [])[:10]
                       if str(h).strip()],
        "voice": {
            "style": _trunc(voice.get("style"), 400),
            "quotes": [_trunc(q, 120) for q in (voice.get("quotes") or [])[:2]
                       if str(q).strip()],
        },
        "boundaries": [_trunc(b, 120) for b in (raw.get("boundaries") or [])[:6]
                       if str(b).strip()],
        "misreadings": [_trunc(b, 150) for b in (raw.get("misreadings") or [])[:5]
                        if str(b).strip()],
        "source": "simplified distill (single Gemini call, no blind validation)",
        "built_in": False,
    }
    if len(profile["moves"]) < 3 or len(profile["models"]) < 3:
        raise ValueError("蒸馏结果太单薄（招式/心智模型不足 3 条），请换个名字或补充材料再试")
    return profile


def build_distill_prompt(payload):
    """Build the distill prompt. Returns (prompt, info). Pure function."""
    if not isinstance(payload, dict):
        raise ValueError("request body must be a JSON object")
    name = (payload.get("name") or "").strip()
    if not name:
        raise ValueError("name 不能为空")
    focus = (payload.get("focus") or "").strip()
    materials = payload.get("materials")
    if isinstance(materials, str):
        materials = [l.strip(" -*\t") for l in materials.splitlines()
                     if l.strip()]
    elif isinstance(materials, (list, tuple)):
        materials = [str(m).strip() for m in materials if str(m).strip()]
    else:
        materials = []
    materials_text = ("\n".join("- %s" % m for m in materials)
                      if materials else "（用户没有提供材料）")
    prompt = (
        "你是女娲（Nuwa），一个把人物的思维方式提炼成可运行 Skill 的"
        "提炼者。现在只凭你对公开材料的了解，为下面这个人做一次"
        "简化版蒸馏：不要联网调研、不要多轮验证，一次给全。\n\n"
        "## 蒸馏对象\n"
        "- 姓名：%s\n"
        "- 聚焦方向：%s\n\n"
        "## 用户提供的材料（有就优先用，没有就只凭公开常识）\n%s\n\n"
        "## 硬规则（错了就是事故）\n"
        "- 只写你能确认的公开事实。拿不准的日期、数字、原话一律不写；"
        "不确定的判断写进 boundaries，并标注“不确定”。\n"
        "- 绝不编造引语：quotes 只填你能逐字确认的原话，确认不了就留空数组。\n"
        "- 不要写“他从没谈过”这种话；材料里没有不等于他没说过。\n"
        "- 宁可交一个标清了局限的 60 分，也不交一个看着完美、实际在编的 90 分。\n\n"
        "## 只返回 JSON（不要 markdown，不要解释），字段如下\n"
        "{\n"
        '  "id": "英文 slug，如 duan-yongping",\n'
        '  "name": "姓名",\n'
        '  "field": "领域，如 投资 / 企业经营",\n'
        '  "tagline": "一句话定位，不超过 60 字",\n'
        '  "identity": "他是谁，一两百字：出身、关键经历、现在在做什么",\n'
        '  "moves": [{"name": "招式名", "when": "什么情况下用", '
        '"how": "他具体怎么做，带一个真实事例"}]，5-8 条，\n'
        '  "models": [{"name": "心智模型名", "summary": "一句话加证据", '
        '"fails_when": "什么时候不灵"}], 3-7 个，\n'
        '  "heuristics": ["遇到 X 就 Y 的快速规则"], 5-10 条，\n'
        '  "voice": {"style": "句式、用词、节奏、确定性", "quotes": []},\n'
        '  "boundaries": ["他不熟悉 / 会看走眼的地方"],\n'
        '  "misreadings": ["大众对他最常见的误读"]\n'
        "}\n"
        % (name, focus or "全面画像", materials_text)
    )
    info = {"name": name, "focus": focus or "全面画像",
            "materials_count": len(materials),
            "prompt_chars": len(prompt)}
    return prompt, info


def distill(payload, model_client):
    """Distill a new master (simplified, one Gemini call)."""
    prompt, info = build_distill_prompt(payload)
    if model_client is None:
        raise RuntimeError("未配置 LLM 模型，无法蒸馏；配好 MODEL 和 "
                           "GOOGLE_API_KEY 后重启。")
    text = _generate_with_retry(model_client, prompt, min_chars=200)
    raw = _extract_json(text)
    profile = _validate_distill_profile(raw, info["name"])
    # dedupe: a custom master with the same id replaces the old one;
    # a clash with a built-in id gets a -2 suffix.
    builtin_ids = {m.get("id") for m in BUILTIN}
    custom = _load_custom()
    if profile["id"] in builtin_ids:
        profile["id"] = profile["id"] + "-2"
    custom = [m for m in custom if m.get("id") != profile["id"]]
    custom.append(profile)
    _save_custom(custom)
    result = dict(info)
    result["model"] = getattr(model_client, "model_name", None)
    result["profile"] = profile
    result["note"] = ("简化版蒸馏：一次模型调用，没有做六路调研和盲测验证，"
                      "不确定的地方已写进 boundaries，请当作参考视角使用。")
    return result


MASTERS_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>大师空间 (nuwa-skill)</title>
<style>
body{font-family:system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;max-width:720px;margin:2em auto;padding:0 1em;line-height:1.7;color:#24221f;background:#f7f6f1}
h1{font-size:1.4em}h2{font-size:1.15em;border-bottom:1px solid #ded9cd;padding-bottom:.3em;margin-top:1.5em}
label{display:block;margin:.6em 0 .2em}input,select,textarea{width:100%;padding:.5em;font-size:1em;box-sizing:border-box}
button{padding:.6em 1.2em;font-size:1em;margin:.8em .5em 0 0;cursor:pointer}
textarea{min-height:4em}
.muted{color:#6c675f;font-size:.9em}
.card{background:#fff;border:1px solid #ded9cd;border-radius:8px;padding:1em 1.2em;margin-top:1em;white-space:pre-wrap}
.status{color:#8a5a00}
.fail{color:#a33}
.msg{margin:.4em 0}.msg b{color:#16675a}
</style>
</head><body>
<h1>大师空间</h1>
<p class="muted">来源：alchaincyf/nuwa-skill（MIT），15 位内置大师是仓库里已经蒸馏好的视角；新大师是简化版蒸馏（一次模型调用，没有六路调研和盲测验证）。大师是按公开言行提炼的思维视角，不是本人。</p>
<h2>选大师</h2>
<label>大师 <select id="master"></select></label>
<div id="profile" class="muted">正在加载大师列表…</div>
<h2>对话</h2>
<label>你的问题 <textarea id="msg" placeholder="如：这笔投资靠谱吗？"></textarea></label>
<button type="button" onclick="sendChat()">问他</button>
<button type="button" onclick="clearHist()">清空对话</button>
<div id="chat"></div>
<h2>新增大师</h2>
<label>姓名 <input id="dname" placeholder="如：段永平"></label>
<label>聚焦方向（可选）<input id="dfocus" placeholder="如：投资 / 企业经营"></label>
<label>材料（可选，每行一件：书、访谈、事实）<textarea id="dmat" placeholder="每行写一件材料"></textarea></label>
<button type="button" onclick="sendDistill()">蒸馏这位大师</button>
<div id="distillOut"></div>
<script>
let history=[];
async function fetchJson(path,body){
  let lastErr=null;
  for(let i=0;i<3;i++){
    try{
      const r=await fetch(path,{method:body?'POST':'GET',headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
      return JSON.parse(await r.text());
    }catch(e){ lastErr=e; await new Promise(r=>setTimeout(r,500)); }
  }
  throw lastErr;
}
function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
async function loadList(){
  const data=await fetchJson('/masters/list');
  const sel=document.getElementById('master');
  sel.innerHTML=data.map(m=>'<option value="'+esc(m.id)+'">'+esc(m.name)+'（'+esc(m.field)+'）'+(m.built_in?'':' · 新')+'</option>').join('');
  sel.onchange=loadProfile; loadProfile();
}
async function loadProfile(){
  const id=document.getElementById('master').value;
  const p=await fetchJson('/masters/'+encodeURIComponent(id));
  document.getElementById('profile').textContent=(p.tagline||'')+'\n'+(p.identity||'').slice(0,200);
  history=[];
  document.getElementById('chat').innerHTML='';
}
async function sendChat(){
  const id=document.getElementById('master').value;
  const msg=document.getElementById('msg').value.trim();
  if(!msg) return;
  const chat=document.getElementById('chat');
  chat.innerHTML+='<p class="msg"><b>你：</b>'+esc(msg)+'</p><p class="status">大师正在想…</p>';
  document.getElementById('msg').value='';
  try{
    const d=await fetchJson('/masters/chat',{master_id:id,message:msg,history:history});
    if(d.error) throw new Error(d.error.message||'请求失败');
    history.push({role:'user',content:msg});
    history.push({role:'assistant',content:d.reply||''});
    history=history.slice(-10);
    chat.querySelector('.status').remove();
    chat.innerHTML+='<p class="msg"><b>'+esc(d.master_name||'大师')+'：</b>'+esc(d.reply||'(没有回话，请再问一次)')+'</p>'+(d.disclaimer?'<p class="muted">'+esc(d.disclaimer)+'</p>':'');
  }catch(e){
    chat.innerHTML+='<p class="status">没拿到完整结果：'+esc(e.message)+'，请再点一次试试。</p>';
  }
}
function clearHist(){ history=[]; document.getElementById('chat').innerHTML=''; }
async function sendDistill(){
  const out=document.getElementById('distillOut');
  const name=document.getElementById('dname').value.trim();
  if(!name){ out.innerHTML='<p class="fail">请先填姓名。</p>'; return; }
  out.innerHTML='<p class="status">正在蒸馏，请稍候一两分钟…</p>';
  try{
    const d=await fetchJson('/masters/distill',{name:name,focus:document.getElementById('dfocus').value,materials:document.getElementById('dmat').value});
    if(d.error) throw new Error(d.error.message||'请求失败');
    out.innerHTML='<div class="card">'+esc(d.profile.name)+' 已蒸馏好：'+esc(d.profile.tagline||'')+'\n'+esc(d.note||'')+'</div>';
    loadList();
  }catch(e){
    out.innerHTML='<p class="status">没拿到完整结果：'+esc(e.message)+'，请再点一次试试。</p>';
  }
}
loadList();
</script>
</body></html>
"""
