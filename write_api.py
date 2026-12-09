"""HTTP wrapper for KKKKhazix/human-writing (Claude Code Skill, not a web app).

Exposes the skill as JSON endpoints on the same Nodaroo server, same
port, same Gemini model/key as bazi-skill:

  GET  /write          -> small HTML form page
  POST /write          -> write new piece (topic + materials + length + type)
  POST /write/rewrite  -> rewrite a draft (去AI味 / 改稿)
  POST /write/check    -> run scripts/check_prose.py on a text, return findings

Input JSON for POST /write:
  {
    "topic": "为什么小店不肯用线上预约",   # required
    "type": "zhihu",        # zhihu | gongzhonghao | blog | forum | story |
                            # novel | kepu | tutorial | review | speech |
                            # report | summary | other
    "length": "medium",     # short ~500字 | medium ~1500字 | long ~3000字 |
                            # unlimited 不限字数，按材料和题目需要写够
    "materials": ["...", "..."],  # concrete facts / experiences / numbers /
                            # quotes the piece must stand on (list or string)
    "style": "平实，带一点自嘲"      # optional tone hint
  }
Input JSON for POST /write/rewrite:
  { "draft": "...", "type": "zhihu", "note": "保留口语感，别写成报告" }
Input JSON for POST /write/check:
  { "text": "..." }

Prompt-size rule (from SKILL.md "按任务读取"): each LLM call sends the
FULL SKILL.md plus exactly ONE reference file, never all files at once:
  zhihu / gongzhonghao / blog / forum / other -> references/forum-prose.md
  story / novel                              -> references/fiction.md
  kepu                                       -> references/reality.md
  tutorial / review / speech / report / summary -> references/formats.md
  rewrite                                    -> references/revision.md
SKILL.md is ~10KB and one reference is ~5-13KB, so one call carries
roughly 15-23KB of Chinese prompt text.

Material gate (SKILL.md: 非虚构长文先数材料): for non-fiction types,
a medium/long/unlimited piece needs >= 5 concrete materials. Fewer than 5 and
the request is downgraded to a ~600字 short answer instead of padding
with invented examples or repeated explanations. Fiction is exempt:
it may invent characters, scenes and details.
"""
import json
import os
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))

# The skill ships nested: repo root / human-writing / SKILL.md.
# Accept either the whole clone (human-writing/human-writing/SKILL.md)
# or just the inner skill folder copied as human-writing/SKILL.md.
_SKILL_CANDIDATES = (
    os.path.join(_HERE, "human-writing", "human-writing"),
    os.path.join(_HERE, "human-writing"),
)


def _find_skill_dir():
    for cand in _SKILL_CANDIDATES:
        if os.path.isfile(os.path.join(cand, "SKILL.md")):
            return cand
    return _SKILL_CANDIDATES[0]


_SKILL_DIR = _find_skill_dir()
_CHECK_SCRIPT = os.path.join(_SKILL_DIR, "scripts", "check_prose.py")


def _read_text(relpath):
    try:
        with open(os.path.join(_SKILL_DIR, relpath), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


SKILL_MD = _read_text("SKILL.md")

TYPE_REF = {
    "zhihu": "forum-prose.md",
    "gongzhonghao": "forum-prose.md",
    "blog": "forum-prose.md",
    "forum": "forum-prose.md",
    "other": "forum-prose.md",
    "story": "fiction.md",
    "novel": "fiction.md",
    "kepu": "reality.md",
    "tutorial": "formats.md",
    "review": "formats.md",
    "speech": "formats.md",
    "report": "formats.md",
    "summary": "formats.md",
}

# Fiction may invent; everything else is non-fiction and bound by the
# material gate and the no-invented-facts rule.
FICTION_TYPES = {"story", "novel"}

LENGTH_TARGETS = {
    "short": 500,
    "medium": 1500,
    "long": 3000,
    "unlimited": None,  # 不限字数：不设目标字数，按材料和题目需要写够
}

TYPE_LABELS = {
    "zhihu": "知乎回答",
    "gongzhonghao": "公众号文章",
    "blog": "博客长文",
    "forum": "论坛长帖",
    "story": "故事（虚构）",
    "novel": "小说（虚构）",
    "kepu": "科普",
    "tutorial": "教程",
    "review": "评测",
    "speech": "口播/演讲稿",
    "report": "报告",
    "summary": "总结",
    "other": "通用长帖",
}


def _split_materials(materials):
    """Normalise materials (list or free text) into non-empty items."""
    if not materials:
        return []
    if isinstance(materials, str):
        items = [line.strip(" -*\t") for line in materials.splitlines()]
        return [it for it in items if it]
    if isinstance(materials, (list, tuple)):
        return [str(it).strip() for it in materials if str(it).strip()]
    return [str(materials).strip()]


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


def build_write_prompt(payload):
    """Build the write prompt. Returns (prompt, info). Pure function."""
    if not isinstance(payload, dict):
        raise ValueError("request body must be a JSON object")
    topic = (payload.get("topic") or "").strip()
    if not topic:
        raise ValueError("topic 不能为空")
    wtype = (payload.get("type") or "zhihu").strip()
    if wtype not in TYPE_REF:
        raise ValueError("type 必须是 %s 之一" % "、".join(sorted(TYPE_REF)))
    length = (payload.get("length") or "medium").strip()
    if length not in LENGTH_TARGETS:
        raise ValueError("length 必须是 short、medium、long 或 unlimited")
    materials = _split_materials(payload.get("materials"))
    style = (payload.get("style") or "").strip()
    target = LENGTH_TARGETS[length]  # None = unlimited, no target
    is_fiction = wtype in FICTION_TYPES

    # Material gate: non-fiction long pieces need >= 5 concrete materials.
    # Unlimited counts as long here: with too few materials it is capped
    # to ~600 chars rather than inventing facts to fill space.
    material_note = ""
    if not is_fiction and (target is None or target >= 1200) and len(materials) < 5:
        target = 600
        material_note = (
            "材料只有 %d 件，不足 5 件，按规则不写长稿，"
            "改交一篇约 600 字的短答，不要用假例子和重复解释凑字数。"
            % len(materials)
        )
    if target is None:
        target_line = "- 目标字数：不限，按材料和题目需要写够，写完为止，不凑字数也不刻意收尾\n"
    else:
        target_line = "- 目标字数：约 %d 字（上下浮动不超过 20%%）\n" % target
    type_note = {
        "report": "报告写法：结构清晰，用小标题分节，先结论后展开，数字和事实只用材料里的，末尾给结论或建议，不写抒情和口语闲聊。",
        "summary": "总结写法：先提炼要点再展开，讲清做了什么、结果如何、接下来怎么办，只总结材料里的内容，不加新事实、不展开成故事。",
    }.get(wtype, "")

    ref_name = TYPE_REF[wtype]
    ref_text = _read_text(os.path.join("references", ref_name))
    materials_text = (
        "\n".join("- %s" % m for m in materials)
        if materials
        else "（用户没有提供具体材料）"
    )
    fiction_note = (
        "这是虚构创作，可以创造人物、地点、现场、对白、心理和结局，"
        "但人物、时间、因果与世界规则要前后接得上，每段都要有动作、"
        "选择、关系变化、信息变化或后果。"
        if is_fiction
        else "这是非虚构写作，真人、现实事件、数字、引语和用户经历都要核准，"
        "用户没提供的亲历、现场、对白和心理不能补成事实，没有来源的"
        "精确时间、神态、天气、房间摆设和对白都是假细节，一律不写。"
        "只用下面给出的材料和你能确认的公开常识写，材料不够就写短，"
        "绝不能临时想出“比如有个人”之类的例子来撑篇幅。"
    )
    prompt = (
        "你是一位活人感写作的中文作者，按下面附上的写作规则写稿。\n\n"
        "## 写作任务\n"
        "- 文体：%s\n"
        "%s"
        "- 题目：%s\n"
        "%s"
        "%s"
        "- 语气提示：%s\n\n"
        "## 用户提供的材料（文章只能靠这些材料站住）\n%s\n\n"
        "%s\n\n"
        "## 写作规则（全文照做，优先级高于你的默认写作习惯）\n%s\n\n"
        "## 文体参考（只读这一份）\n%s\n\n"
        "只交作品本身。不要展示提纲、规则检查和创作过程，不要解释你是怎么写的。"
        % (
            TYPE_LABELS[wtype],
            ("- " + type_note + "\n") if type_note else "",
            topic,
            target_line,
            ("- " + material_note + "\n") if material_note else "",
            style or "无特别要求，按默认散文写法",
            materials_text,
            fiction_note,
            SKILL_MD,
            ref_text,
        )
    )
    info = {
        "source": "KKKKhazix/human-writing 1.2.0",
        "type": wtype,
        "type_label": TYPE_LABELS[wtype],
        "length": length,
        "target_chars": target,
        "materials_count": len(materials),
        "reference": ref_name,
        "material_note": material_note,
        "prompt_chars": len(prompt),
    }
    return prompt, info


def build_rewrite_prompt(payload):
    """Build the rewrite prompt. Returns (prompt, info). Pure function."""
    if not isinstance(payload, dict):
        raise ValueError("request body must be a JSON object")
    draft = (payload.get("draft") or "").strip()
    if not draft:
        raise ValueError("draft 不能为空")
    wtype = (payload.get("type") or "other").strip()
    if wtype not in TYPE_REF:
        raise ValueError("type 必须是 %s 之一" % "、".join(sorted(TYPE_REF)))
    note = (payload.get("note") or "").strip()
    ref_text = _read_text(os.path.join("references", "revision.md"))
    draft_chars = len(draft)
    prompt = (
        "你是一位中文改稿编辑，按下面附上的改稿规则改稿，目标是去 AI 味，"
        "让文章像一个见过事、查过材料的人在说话。\n\n"
        "## 改稿要求\n"
        "- 文体：%s\n"
        "- 原稿约 %d 字，改后篇幅保持相近（上下浮动不超过 20%%），"
        "不要为了凑字数加新段，也不要把文章缩成提纲。\n"
        "- 用户补充要求：%s\n"
        "- 改稿顺序：先保护原稿已经活着的地方，再拆掉模型摆出来的姿势，"
        "按 revision.md 的七遍检查，最后冷读一遍。\n\n"
        "## 原稿\n%s\n\n"
        "## 写作规则（SKILL.md，成稿禁令以此为准）\n%s\n\n"
        "## 改稿规则（revision.md，初稿完成后才执行）\n%s\n\n"
        "只交改后的全文。不要解释改了什么，不要列出检查清单，不要展示修改过程。"
        % (
            TYPE_LABELS[wtype],
            draft_chars,
            note or "无",
            draft,
            SKILL_MD,
            ref_text,
        )
    )
    info = {
        "source": "KKKKhazix/human-writing 1.2.0",
        "type": wtype,
        "type_label": TYPE_LABELS[wtype],
        "draft_chars": draft_chars,
        "reference": "revision.md",
        "prompt_chars": len(prompt),
    }
    return prompt, info


def write_new(payload, model_client):
    """Write a new piece. Returns a JSON dict."""
    prompt, info = build_write_prompt(payload)
    if model_client is None:
        return dict(info, model=None, text=None,
                    note="未配置 LLM 模型，只返回写作计划；配好 MODEL 和 "
                         "GOOGLE_API_KEY 后重启可获得成稿。")
    text = _generate_with_retry(
        model_client, prompt,
        min_chars=min(200, (info["target_chars"] or 1500) // 3))
    result = dict(info)
    result["model"] = getattr(model_client, "model_name", None)
    result["text"] = text
    result["chars"] = len(text)
    try:
        result["check"] = check_text(text)
    except Exception as error:  # check must never sink the draft
        result["check"] = {"passed": None, "error": str(error)}
    return result


def rewrite(payload, model_client):
    """Rewrite a draft (去AI味 / 改稿). Returns a JSON dict."""
    prompt, info = build_rewrite_prompt(payload)
    if model_client is None:
        return dict(info, model=None, text=None,
                    note="未配置 LLM 模型，无法改稿；配好 MODEL 和 "
                         "GOOGLE_API_KEY 后重启。")
    text = _generate_with_retry(
        model_client, prompt, min_chars=min(200, info["draft_chars"] // 3))
    result = dict(info)
    result["model"] = getattr(model_client, "model_name", None)
    result["text"] = text
    result["chars"] = len(text)
    try:
        result["check"] = check_text(text)
    except Exception as error:
        result["check"] = {"passed": None, "error": str(error)}
    return result


def _parse_check_output(stdout, returncode):
    """Parse check_prose.py stdout into findings. Pure function.

    Exit 0 = no failures, 1 = failures found, 2 = could not read input.
    """
    failures = []
    warnings = []
    han_count = 0
    section = None
    for line in stdout.splitlines():
        if line.startswith("汉字数"):
            try:
                han_count = int(line.split()[1])
            except (IndexError, ValueError):
                pass
        elif line.startswith("需要修改"):
            section = failures
        elif line.startswith("需要人工判断"):
            section = warnings
        elif line.startswith("- ") and section is not None:
            section.append(line[2:].strip())
    return {
        "passed": returncode == 0,
        "returncode": returncode,
        "han_count": han_count,
        "failures": failures,
        "warnings": warnings,
        "failure_count": len(failures),
        "warning_count": len(warnings),
    }


def check_text(text):
    """Run scripts/check_prose.py on `text`, return its findings.

    Allow-list: only this one script, invoked by absolute path with
    argv (no shell), input via stdin ("-" path). Nothing else runs.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text 不能为空")
    script = os.path.abspath(_CHECK_SCRIPT)
    if os.path.basename(script) != "check_prose.py":
        raise RuntimeError("检查脚本路径不在 allow-list 内")
    if not os.path.isfile(script):
        raise RuntimeError("检查脚本不存在：%s" % script)
    proc = subprocess.run(
        [sys.executable, script, "-"],
        input=text,
        capture_output=True,
        text=True,
        timeout=60,
        shell=False,
    )
    out = proc.stdout or ""
    if proc.returncode == 2:
        raise RuntimeError("检查脚本无法读取输入：%s" % (proc.stderr or "").strip())
    result = _parse_check_output(out, proc.returncode)
    result["raw"] = out
    return result


WRITE_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>活人感写作 (human-writing)</title>
<style>
body{font-family:system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;max-width:720px;margin:2em auto;padding:0 1em;line-height:1.7;color:#24221f;background:#f7f6f1}
h1{font-size:1.4em}h2{font-size:1.15em;border-bottom:1px solid #ded9cd;padding-bottom:.3em;margin-top:1.5em}
label{display:block;margin:.6em 0 .2em}input,select,textarea{width:100%;padding:.5em;font-size:1em;box-sizing:border-box}
button{padding:.6em 1.2em;font-size:1em;margin:.8em .5em 0 0;cursor:pointer}
textarea{min-height:6em}
.muted{color:#6c675f;font-size:.9em}
.report{background:#fff;border:1px solid #ded9cd;border-radius:8px;padding:1em 1.2em;margin-top:1.2em;white-space:pre-wrap}
.status{color:#8a5a00}
.fail{color:#a33}
</style>
</head><body>
<h1>活人感写作 (human-writing 1.2.0)</h1>
<p class="muted">来源：KKKKhazix/human-writing（MIT）。写出来的稿子像一个见过事、查过材料的人在说话，去掉机构腔、营销腔和模型腔。非虚构长文至少要 5 件具体材料，材料不够会自动改交约 600 字短答，不编例子凑字数。</p>
<form id="f">
<label>题目 <input name="topic" placeholder="如：为什么小店不肯用线上预约"></label>
<label>文体 <select name="type">
<option value="zhihu">知乎回答</option><option value="gongzhonghao">公众号文章</option>
<option value="blog">博客长文</option><option value="forum">论坛长帖</option>
<option value="story">故事（虚构）</option><option value="novel">小说（虚构）</option>
<option value="kepu">科普</option><option value="tutorial">教程</option>
<option value="review">评测</option><option value="speech">口播/演讲稿</option>
<option value="report">报告</option><option value="summary">总结</option>
<option value="other">通用长帖</option></select></label>
<label>篇幅 <select name="length">
<option value="short">短 ~500字</option><option value="medium" selected>中 ~1500字</option>
<option value="long">长 ~3000字</option><option value="unlimited">不限</option></select></label>
<label>具体材料（每行一件：经历、数字、原话、事实；非虚构长文至少 5 件）<textarea name="materials" placeholder="每行写一件材料，如：帮亲戚弄过一次线上预约，熟客晚到半小时是常事"></textarea></label>
<label>语气提示（可选）<input name="style" placeholder="如：平实，带一点自嘲"></label>
<label>已有草稿（改稿用，留空则只写新稿）<textarea name="draft" placeholder="粘贴需要去 AI 味 / 改稿的初稿"></textarea></label>
<label>改稿补充要求（可选）<input name="note" placeholder="如：保留口语感，别写成报告"></label>
<button type="button" onclick="go('/write')">写新稿</button>
<button type="button" onclick="go('/write/rewrite')">改稿</button>
<button type="button" onclick="checkOnly()">只检查草稿</button>
</form>
<div id="out"><p class="muted">结果会显示在这里。</p></div>
<script>
function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
async function fetchJson(path,body){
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
function renderCheck(c){
  if(!c) return '';
  if(c.error) return '<p class="status">检查未运行：'+esc(c.error)+'</p>';
  let h='<h2>检查（check_prose.py）</h2><p>汉字数 '+esc(c.han_count)+'，硬性问题 '+esc(c.failure_count)+' 处，需人工判断 '+esc(c.warning_count)+' 处。'+(c.passed?'未发现硬性问题。':'')+'</p>';
  if(c.failures&&c.failures.length) h+='<p class="fail">需要修改：</p><ul>'+c.failures.map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul>';
  if(c.warnings&&c.warnings.length) h+='<p>需要人工判断：</p><ul>'+c.warnings.map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul>';
  return h;
}
function render(d){
  let h='<div class="report">';
  if(d.note) h+='<p class="status">'+esc(d.note)+'</p>';
  if(d.material_note) h+='<p class="status">'+esc(d.material_note)+'</p>';
  if(d.text){ h+='<h2>成稿（约 '+esc(d.chars)+' 字）</h2><div>'+esc(d.text)+'</div>'; }
  if(d.check) h+=renderCheck(d.check);
  h+='<p class="muted">模型：'+esc(d.model||'未配置')+'　文体：'+esc(d.type_label||d.type||'')+'　参考：'+esc(d.reference||'')+'</p></div>';
  return h;
}
function readForm(){
  const f=document.getElementById('f'), d=new FormData(f), p={};
  for(const [k,v] of d.entries()){ if(v!==''&&v!==null) p[k]=v; }
  return p;
}
async function go(path){
  const out=document.getElementById('out');
  out.innerHTML='<p class="status">正在写，请稍候…</p>';
  const p=readForm();
  if(path==='/write/rewrite' && !p.draft){ out.innerHTML='<p class="fail">改稿需要先粘贴草稿。</p>'; return; }
  try{
    const data=await fetchJson(path,p);
    if(data.error) throw new Error(data.error.message||'请求失败');
    out.innerHTML=render(data);
    window.scrollTo(0,out.offsetTop);
  }catch(e){
    out.innerHTML='<p class="status">没拿到完整结果：'+esc(e.message)+'，请再点一次试试。</p>';
  }
}
async function checkOnly(){
  const out=document.getElementById('out');
  const p=readForm();
  if(!p.draft){ out.innerHTML='<p class="fail">请先在“已有草稿”里粘贴要检查的文字。</p>'; return; }
  out.innerHTML='<p class="status">正在检查…</p>';
  try{
    const data=await fetchJson('/write/check',{text:p.draft});
    if(data.error) throw new Error(data.error.message||'请求失败');
    out.innerHTML='<div class="report">'+renderCheck(data)+'</div>';
  }catch(e){
    out.innerHTML='<p class="status">没拿到完整结果：'+esc(e.message)+'，请再点一次试试。</p>';
  }
}
</script>
</body></html>
"""
