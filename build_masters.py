#!/usr/bin/env python3
"""Condense the 15 pre-distilled nuwa-skill examples into compact
master profiles (masters_data.json) for the Nodaroo masters service.

Reads ONLY ~/workspace/custom-skills/nuwa-skill/examples/*/SKILL.md
and writes masters_data.json next to this script. Nothing is invented:
every string in the output is copied (and trimmed) from the source
file it came from. Quotes are extracted verbatim from the source text,
so they can be checked with a substring test.

Two layouts exist in the repo:
  v2 (munger, steve-jobs): 我是谁 / 我怎么动手（招式） /
      我用什么看世界（心智模型） / 我的快速判断（启发式） /
      你可能以为我会这么说（常见误读） / 我怎么说话 / 案例索引 /
      我没想清楚的事 / 边界
  v1 (other 13): 身份卡 / 核心心智模型 / 决策启发式 / 表达DNA /
      价值观与反模式 / 诚实边界 / 附录：快速参考 / 关键引用
  theme (x-mastery-mentor): 导师定位 / 问题路由 / 执行规则 /
      诚实边界 — no identity card, no models section.

Usage: python3 build_masters.py [--check]
  --check: after building, verify every profile (non-empty sections,
  every quote is a verbatim substring of its source file) and print
  a per-master char count.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.expanduser("~/workspace/custom-skills/nuwa-skill/examples")
OUT = os.path.join(HERE, "masters_data.json")

# id -> (display name, field). Names/fields come from the repo README
# (已蒸馏人物 table) and the H1 of each SKILL.md.
META = {
    "steve-jobs": ("乔布斯", "产品 / 设计 / 战略"),
    "elon-musk": ("马斯克", "工程 / 成本 / 第一性原理"),
    "munger": ("芒格", "投资 / 多元思维 / 逆向思考"),
    "feynman": ("费曼", "学习 / 教学 / 科学思维"),
    "naval": ("纳瓦尔", "财富 / 杠杆 / 人生哲学"),
    "taleb": ("塔勒布", "风险 / 反脆弱 / 不确定性"),
    "paul-graham": ("Paul Graham", "创业 / 写作 / 产品 / 人生哲学"),
    "zhang-yiming": ("张一鸣", "产品 / 组织 / 全球化 / 人才"),
    "karpathy": ("Karpathy", "AI / 工程 / 教育 / 开源"),
    "ilya-sutskever": ("Ilya Sutskever", "AI 安全 / scaling / 研究品味"),
    "mrbeast": ("MrBeast", "内容创造 / YouTube 方法论"),
    "trump": ("特朗普", "谈判 / 权力 / 传播 / 行为预判"),
    "zhangxuefeng": ("张雪峰", "教育选择 / 职业规划 / 阶层流动"),
    "sun-yuchen": ("孙宇晨", "营销 / 注意力经济 / 叙事操控"),
    "x-mentor": ("X 导师", "X / Twitter 运营全栈"),
}
DIR_TO_ID = {
    "steve-jobs-perspective": "steve-jobs",
    "elon-musk-perspective": "elon-musk",
    "munger-perspective": "munger",
    "feynman-perspective": "feynman",
    "naval-perspective": "naval",
    "taleb-perspective": "taleb",
    "paul-graham-perspective": "paul-graham",
    "zhang-yiming-perspective": "zhang-yiming",
    "andrej-karpathy-perspective": "karpathy",
    "ilya-sutskever-perspective": "ilya-sutskever",
    "mrbeast-perspective": "mrbeast",
    "trump-perspective": "trump",
    "zhangxuefeng-perspective": "zhangxuefeng",
    "sun-yuchen-perspective": "sun-yuchen",
    "x-mastery-mentor": "x-mentor",
}


def clean(text):
    """Strip markdown decoration, collapse whitespace."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)  # links -> text
    text = re.sub(r"[*_`>#]+", "", text)
    text = re.sub(r"\n{2,}", "\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def trunc(text, limit):
    text = clean(text)
    if len(text) <= limit:
        return text
    cut = text[:limit]
    # prefer ending at a sentence boundary
    for sep in ("。", "！", "？", "；", "\n"):
        idx = cut.rfind(sep)
        if idx > limit * 0.6:
            return cut[: idx + 1]
    return cut + "……"


def split_sections(text):
    """Split markdown into {heading: body} on ## headings."""
    sections = {}
    current = None
    buf = []
    for line in text.splitlines():
        m = re.match(r"##\s+(.*)", line)
        if m:
            if current is not None:
                sections[current] = "\n".join(buf).strip()
            current = m.group(1).strip()
            buf = []
        elif current is not None:
            buf.append(line)
    if current is not None:
        sections[current] = "\n".join(buf).strip()
    return sections


def find_section(sections, *keywords):
    # keywords are tried in order (first keyword wins, across all
    # sections): e.g. "我怎么动手" must beat "我怎么评一个产品".
    for kw in keywords:
        for title, body in sections.items():
            if kw in title:
                return body
    return ""


def table_rows(body, max_rows=5, max_len=150):
    """Parse a markdown table into 'col2：…，正确做法：…' strings."""
    rows = []
    for line in body.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 2 or set(cells[0]) <= set("-: "):
            continue
        if cells[0] in ("#", "反模式") or cells[1] in ("反模式", "为什么禁"):
            continue
        text = cells[1]
        if len(cells) >= 4 and cells[3]:
            text += "，正确做法：" + cells[3]
        rows.append(trunc(text, max_len))
        if len(rows) >= max_rows:
            break
    return rows


def split_subsections(body):
    """Split a section body into [(### title, body)]."""
    out = []
    current = None
    buf = []
    for line in body.splitlines():
        m = re.match(r"###\s+(.*)", line)
        if m:
            if current is not None:
                out.append((current, "\n".join(buf).strip()))
            current = m.group(1).strip()
            buf = []
        else:
            buf.append(line)
    if current is not None:
        out.append((current, "\n".join(buf).strip()))
    return out


def bullets(body, limit=10, max_len=120):
    items = []
    for line in body.splitlines():
        line = line.strip()
        if line.startswith(("- ", "* ", "• ")):
            items.append(trunc(line[2:], max_len))
        elif re.match(r"^\d+[.、]\s", line):
            items.append(trunc(re.sub(r"^\d+[.、]\s*", "", line), max_len))
        if len(items) >= limit:
            break
    return items


def first_lines(body, max_len=500):
    """First meaningful paragraph(s) of a section, trimmed."""
    paras = [p.strip() for p in body.split("\n\n") if p.strip()]
    text = "\n".join(paras[:2])
    return trunc(text, max_len)


def extract_quotes(text, limit=2, max_len=120):
    """Verbatim quoted strings from the source text.

    Only Chinese/English quotation marks count; the returned string
    is a literal substring of the source, so it is checkable.
    """
    quotes = []
    for m in re.finditer(r"[“\"]([^”\"\n]{8,120})[”\"]", text):
        q = m.group(1).strip()
        if q and q not in quotes and "http" not in q:
            quotes.append(q)
        if len(quotes) >= limit:
            break
    return quotes


def parse_frontmatter_tagline(text):
    m = re.match(r"---\n(.*?)\n---", text, re.S)
    if not m:
        return ""
    fm = m.group(1)
    dm = re.search(r"description:\s*\"([^\"]+)\"", fm, re.S)
    if dm:
        desc = dm.group(1)
    else:
        dm = re.search(r"description:\s*\|\n((?:\s+.*\n)+)", fm)
        if not dm:
            return ""
        desc = " ".join(l.strip() for l in dm.group(1).splitlines())
    # strip trigger-word instructions, keep the first clause
    desc = desc.split("说「")[0]
    desc = re.sub(r"泛泛的.*$", "", desc)
    return trunc(desc, 110)


def de_bullet(text):
    """Drop leading '- ' markers so condensed text reads as prose."""
    return re.sub(r"(?m)^\s*-\s+", "", text)


def build_profile(mid, source_path):
    text = open(source_path, encoding="utf-8").read()
    name, field = META[mid]
    sections = split_sections(text)
    tagline = parse_frontmatter_tagline(text) or field

    is_v2 = mid in ("munger", "steve-jobs")
    is_theme = mid == "x-mentor"

    # ---- identity ----
    if is_v2:
        identity = trunc(find_section(sections, "我是谁"), 500)
    elif is_theme:
        identity = trunc(find_section(sections, "导师定位"), 500)
    else:
        identity = trunc(find_section(sections, "身份卡"), 500)

    # ---- moves （招式） ----
    moves = []
    if is_v2:
        body = find_section(sections, "我怎么动手", "我怎么评一个产品")
        for title, sub in split_subsections(body)[:8]:
            sub = sub.replace("**", "")
            when_m = re.search(r"什么时候[：:]\s*(.+)", sub)
            how_m = re.search(r"我会做[：:]\s*(.+)", sub, re.S)
            moves.append({
                "name": trunc(title, 30),
                "when": trunc(when_m.group(1).split("\n")[0]
                              if when_m else sub.split("\n")[0], 80),
                "how": trunc(de_bullet(how_m.group(1))
                             if how_m else de_bullet(sub), 180),
            })
    elif is_theme:
        body = find_section(sections, "执行规则")
        for title, sub in split_subsections(body)[:6]:
            moves.append({
                "name": trunc(title, 30),
                "when": trunc(sub.split("\n")[0], 80),
                "how": trunc(sub, 180),
            })
    else:
        # v1 has no 招式 section: use the 决策启发式 items as observable
        # moves (each is a named, concrete procedure in the source).
        body = find_section(sections, "决策启发式")
        subs = split_subsections(body)
        if subs:
            for title, sub in subs[:8]:
                moves.append({
                    "name": trunc(re.sub(r"^\d+[.、]\s*", "", title), 30),
                    "when": trunc(de_bullet(sub).split("\n")[0], 80),
                    "how": trunc(de_bullet(sub), 180),
                })
        else:
            for item in bullets(body, limit=8, max_len=180):
                moves.append({"name": item[:30], "when": "", "how": item})

    # ---- mental models ----
    models = []
    if is_v2:
        body = find_section(sections, "我用什么看世界")
    elif is_theme:
        # theme has no models section: each 问题路由 row (question type
        # -> scenario + references) is a working model.
        route = find_section(sections, "问题路由")
        for line in route.splitlines():
            line = line.strip()
            if not line.startswith("|"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) < 2 or cells[0] in ("用户问题类型", ""):
                continue
            if set(cells[0]) <= set("-: "):
                continue
            models.append({
                "name": trunc(cells[0], 30),
                "summary": trunc(cells[1] + (
                    "，参考：" + cells[2] if len(cells) > 2 and cells[2]
                    else ""), 180),
                "fails_when": "",
            })
            if len(models) >= 5:
                break
        body = ""
    else:
        body = find_section(sections, "核心心智模型")
    if body:
        for title, sub in split_subsections(body)[:7]:
            clean_title = re.sub(r"^模型[一二三四五六七\d①②③④⑤⑥:：\s]*", "", title)
            clean_title = re.sub(r"^[（(][^）)]+[）)]\s*", "", clean_title)
            fails = ""
            fm = re.search(r"(?:什么时候不灵|失效|不灵|局限)[：:]\s*(.+)",
                           sub)
            if fm:
                fails = trunc(fm.group(1), 80)
            models.append({
                "name": trunc(clean_title or title, 30),
                "summary": trunc(de_bullet(sub), 180),
                "fails_when": fails,
            })

    # ---- heuristics ----
    if is_v2:
        body = find_section(sections, "我的快速判断")
        heuristics = bullets(body, limit=10, max_len=120)
    elif is_theme:
        # theme heuristics live in the 通用规则 subsection of 执行规则,
        # not in the scenario steps (which mention file formats).
        exec_body = find_section(sections, "执行规则")
        general = ""
        for title, sub in split_subsections(exec_body):
            if "通用规则" in title:
                general = sub
                break
        heuristics = bullets(general, limit=10, max_len=120)
        if len(heuristics) < 5:
            heuristics += bullets(find_section(sections, "CHECKPOINT"),
                                  limit=10, max_len=120)
    else:
        body = find_section(sections, "决策启发式")
        subs = split_subsections(body)
        heuristics = []
        if subs:
            for title, sub in subs[:10]:
                first = sub.split("\n")[0].strip()
                rule = (re.sub(r"^\d+[.、]\s*", "", title) + "："
                        + first) if first else title
                heuristics.append(trunc(rule, 120))
        else:
            heuristics = bullets(body, limit=10, max_len=120)
        # appendix "会问的第一个问题 / 不会做的事" adds quick rules
        appendix = find_section(sections, "附录")
        for item in bullets(appendix, limit=4, max_len=120):
            if item not in heuristics:
                heuristics.append(item)

    # ---- voice ----
    if is_v2:
        voice_body = find_section(sections, "我怎么说话")
        quotes = extract_quotes(voice_body, limit=2)
        if not quotes:
            quotes = extract_quotes(
                find_section(sections, "我是谁"), limit=2)
    elif is_theme:
        # theme voice: what the mentor does / will not do, plus its
        # general rules — the 执行规则 steps are procedure, not voice.
        exec_body = find_section(sections, "执行规则")
        general = ""
        for title, sub in split_subsections(exec_body):
            if "通用规则" in title:
                general = sub
                break
        voice_body = (find_section(sections, "导师定位") + "\n" + general)
        quotes = []
    else:
        voice_body = find_section(sections, "表达DNA")
        if not voice_body:
            # mrbeast has no 表达DNA section; its voice lives in the
            # content-formula handbook.
            voice_body = find_section(sections, "内容创造公式手册")
        quotes = extract_quotes(voice_body, limit=2)
        if not quotes:
            quotes = extract_quotes(find_section(sections, "关键引用"),
                                    limit=2)
    voice = {
        "style": trunc(de_bullet(voice_body), 400),
        "quotes": quotes,
    }

    # ---- boundaries ----
    if is_v2:
        b_text = (find_section(sections, "边界") + "\n"
                  + find_section(sections, "我没想清楚的事"))
        boundaries = bullets(b_text, limit=6, max_len=120)
        if not boundaries:
            boundaries = [trunc(b_text, 300)]
    elif is_theme:
        boundaries = bullets(find_section(sections, "诚实边界"),
                             limit=6, max_len=120)
    else:
        boundaries = bullets(find_section(sections, "诚实边界"),
                             limit=6, max_len=120)
    if not boundaries:
        boundaries = [trunc(find_section(sections, "诚实边界"), 300)]

    # ---- misreadings ----
    if is_v2:
        m_text = find_section(sections, "常见误读", "你可能以为")
        misreadings = bullets(m_text, limit=5, max_len=150)
        if not misreadings:
            misreadings = [trunc(m_text, 300)]
    elif is_theme:
        misreadings = table_rows(find_section(sections, "反例黑名单"),
                                 max_rows=5, max_len=150)
        if not misreadings:
            misreadings = bullets(find_section(sections, "反例黑名单"),
                                  limit=5, max_len=150)
    else:
        v_text = find_section(sections, "价值观与反模式")
        misreadings = []
        for title, sub in split_subsections(v_text):
            if "拒绝" in title or "反模式" in title or "反对" in title:
                misreadings += bullets(sub, limit=3, max_len=150)
        if not misreadings:
            misreadings = bullets(v_text, limit=5, max_len=150)
        tension = find_section(sections, "内在张力")
        if tension:
            t = trunc(tension, 150)
            if t and t not in misreadings:
                misreadings.append(t)

    profile = {
        "id": mid,
        "name": name,
        "field": field,
        "tagline": tagline,
        "identity": identity,
        "moves": moves[:8],
        "models": models[:7],
        "heuristics": heuristics[:10],
        "voice": voice,
        "boundaries": boundaries[:6],
        "misreadings": misreadings[:5],
        "source": "alchaincyf/nuwa-skill examples/%s/SKILL.md"
                  % os.path.basename(os.path.dirname(source_path)),
        "built_in": True,
    }
    return profile


def main():
    check = "--check" in sys.argv
    masters = []
    for dirname in sorted(DIR_TO_ID):
        mid = DIR_TO_ID[dirname]
        path = os.path.join(SRC, dirname, "SKILL.md")
        masters.append(build_profile(mid, path))
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"masters": masters}, f, ensure_ascii=False, indent=1)
    print("wrote %s (%d masters, %d bytes)"
          % (OUT, len(masters), os.path.getsize(OUT)))
    if not check:
        return 0
    errors = []
    for m in masters:
        src = open(os.path.join(
            SRC, [d for d, i in DIR_TO_ID.items() if i == m["id"]][0],
            "SKILL.md"), encoding="utf-8").read()
        total = len(json.dumps(m, ensure_ascii=False))
        print("%-16s chars=%5d moves=%d models=%d heur=%d quotes=%d "
              "bound=%d misread=%d"
              % (m["id"], total, len(m["moves"]), len(m["models"]),
                 len(m["heuristics"]), len(m["voice"]["quotes"]),
                 len(m["boundaries"]), len(m["misreadings"])))
        for field in ("identity", "moves", "models", "heuristics",
                      "boundaries", "misreadings"):
            if not m[field]:
                errors.append("%s: empty %s" % (m["id"], field))
        if not m["voice"]["style"] and m["id"] != "x-mentor":
            errors.append("%s: empty voice.style" % m["id"])
        for q in m["voice"]["quotes"]:
            if q not in src:
                errors.append("%s: quote NOT verbatim in source: %s"
                              % (m["id"], q))
        if total < 1500:
            errors.append("%s: profile suspiciously short (%d chars)"
                          % (m["id"], total))
    if errors:
        print("CHECK FAILED:")
        for e in errors:
            print("  -", e)
        return 1
    print("CHECK OK: all 15 profiles non-empty, all quotes verbatim.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
