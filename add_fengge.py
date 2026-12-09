#!/usr/bin/env python3
"""Add 峰哥 (Feng Ge) as the 16th built-in master to masters_data.json.

Source: single downloaded file feng-ge-SKILL.md from
YixiaJack/feng-ge-skill (MIT, commit 9416674), NOT a git clone —
no .git / hooks are ever copied in. Reuses build_masters.py's
parsing (v1 layout: 身份卡 / 核心心智模型 / 决策启发式 / 表达DNA /
价值观与反模式 / 诚实边界) and then fixes the places where the
generic v1 path is lossy for this file:

  - model names: strip the leading "1. " numbering and the
    parenthesised nickname, e.g. '1. 辩证反转（"这是个好事儿啊"）'
    -> '辩证反转'.
  - models' fails_when: the source writes "**局限**：" (bold markers
    between the keyword and the colon), which the generic regex
    misses; re-extract after stripping asterisks.
  - moves' names: the 决策启发式 items are a numbered list, not ###
    subsections, so the generic path uses item[:30] as the name;
    split at the first ，/。 instead for a readable name.
  - boundaries: take only the "做不到" numbered items from 诚实边界,
    not the "能做的" bullets that precede them.
  - misreadings: the 反模式 bullets under 价值观与反模式 plus the
    first 内在张力 item (the generic path would take the 核心价值
    ranking items, which are not misreadings).
  - tagline/source: first sentence of the frontmatter description,
    and source "YixiaJack/feng-ge-skill (MIT)".

Usage: python3 add_fengge.py [--check]
  --check: verify all 16 profiles (non-empty sections, every feng-ge
  quote is a verbatim substring of feng-ge-SKILL.md) and confirm the
  original 15 entries are unchanged vs /tmp/masters_data_before.json.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_masters as bm

HERE = os.path.dirname(os.path.abspath(__file__))
SRC_FILE = os.path.join(HERE, "feng-ge-SKILL.md")
OUT = os.path.join(HERE, "masters_data.json")
BEFORE = "/tmp/masters_data_before.json"

bm.META["feng-ge"] = ("峰哥", "社会观察 / 人生选择 / 内容创作")


def _first_sentence(text):
    for sep in ("。", "！", "？"):
        idx = text.find(sep)
        if idx > 0:
            return text[: idx + 1]
    return text


def fix_profile(profile, text):
    sections = bm.split_sections(text)

    # tagline: first sentence of the frontmatter description
    m = re.match(r"---\n(.*?)\n---", text, re.S)
    if m:
        dm = re.search(r"description:\s*\|\n((?:\s+.*\n)+)", m.group(1))
        if dm:
            desc = " ".join(l.strip() for l in dm.group(1).splitlines())
            profile["tagline"] = _first_sentence(desc)

    profile["source"] = "YixiaJack/feng-ge-skill (MIT)"

    # identity: drop the trailing "---" rule line the section split
    # leaves behind.
    profile["identity"] = re.sub(r"\n---\s*$", "",
                                 profile["identity"]).strip()

    # Model names + fails_when, re-derived straight from the source
    # subsections (in order, zipped with the parsed models) instead
    # of from the already-cleaned profile names — bm.trunc's clean()
    # strips ">" and would turn "真实 > 意义" into "真实 意义", which
    # also broke the fails_when lookup for that model. The source
    # writes "**局限**：" (bold markers between keyword and colon),
    # which the generic regex misses; re-extract after stripping
    # asterisks.
    models_body = bm.find_section(sections, "核心心智模型")
    for model, (title, sub) in zip(profile["models"],
                                   bm.split_subsections(models_body)):
        clean_name = re.sub(r"^\d+[.、]\s*", "", title)
        clean_name = re.split(r"[（(]", clean_name)[0].strip()
        model["name"] = clean_name[:30]
        sub_no_bold = sub.replace("**", "")
        fm = re.search(r"(?:什么时候不灵|失效|不灵|局限)[：:]\s*(.+)",
                       sub_no_bold)
        model["fails_when"] = bm.trunc(fm.group(1), 80) if fm else ""
        # drop a trailing half-cut terminology table from the summary
        idx = model.get("summary", "").find("完整术语体系")
        if idx > 0:
            model["summary"] = model["summary"][:idx].rstrip()

    # move names: split each heuristic item at the first ，/。/；/：/（
    for move in profile["moves"]:
        how = move.get("how", "")
        name = re.split(r"[，。；：(（]", how)[0].strip()
        move["name"] = name[:30]

    # boundaries: only the "做不到" items from 诚实边界
    b_body = bm.find_section(sections, "诚实边界")
    idx = b_body.find("做不到")
    if idx >= 0:
        profile["boundaries"] = bm.bullets(b_body[idx:], limit=6, max_len=120)

    # misreadings: 反模式 bullets + first 内在张力 item
    v_text = bm.find_section(sections, "价值观与反模式")
    mis = []
    lines = v_text.splitlines()
    in_anti = False
    for line in lines:
        s = line.strip()
        if "反模式" in s and s.startswith("**"):
            in_anti = True
            continue
        if in_anti:
            if s.startswith("**") or s.startswith("##"):
                break
            if s.startswith("- "):
                mis.append(bm.trunc(s[2:], 150))
    tension = bm.find_section(sections, "内在张力")
    t_items = bm.bullets(tension, limit=1, max_len=150)
    mis += t_items
    if mis:
        profile["misreadings"] = mis[:5]
    return profile


def main():
    check = "--check" in sys.argv
    text = open(SRC_FILE, encoding="utf-8").read()
    profile = bm.build_profile("feng-ge", SRC_FILE)
    profile = fix_profile(profile, text)

    data = json.load(open(OUT, encoding="utf-8"))
    masters = data["masters"]
    masters = [m for m in masters if m.get("id") != "feng-ge"]
    masters.append(profile)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"masters": masters}, f, ensure_ascii=False, indent=1)
    total = len(json.dumps(profile, ensure_ascii=False))
    print("feng-ge: chars=%d moves=%d models=%d heur=%d quotes=%d "
          "bound=%d misread=%d" % (
              total, len(profile["moves"]), len(profile["models"]),
              len(profile["heuristics"]), len(profile["voice"]["quotes"]),
              len(profile["boundaries"]), len(profile["misreadings"])))
    print("wrote %s (%d masters)" % (OUT, len(masters)))
    if not check:
        return 0

    errors = []
    # original 15 unchanged vs the pre-change backup
    before = json.load(open(BEFORE, encoding="utf-8"))["masters"]
    after = json.load(open(OUT, encoding="utf-8"))["masters"]
    before_by_id = {m["id"]: m for m in before}
    for m in after:
        if m["id"] == "feng-ge":
            continue
        if m != before_by_id.get(m["id"]):
            errors.append("existing master changed: %s" % m["id"])
    print("existing 15 unchanged: %s"
          % ("yes" if len(errors) == 0 else "NO"))

    for m in after:
        src = text if m["id"] == "feng-ge" else None
        print("%-16s chars=%5d moves=%d models=%d heur=%d quotes=%d "
              "bound=%d misread=%d"
              % (m["id"], len(json.dumps(m, ensure_ascii=False)),
                 len(m["moves"]), len(m["models"]), len(m["heuristics"]),
                 len(m["voice"]["quotes"]), len(m["boundaries"]),
                 len(m["misreadings"])))
        for field in ("identity", "moves", "models", "heuristics",
                      "boundaries", "misreadings"):
            if not m[field]:
                errors.append("%s: empty %s" % (m["id"], field))
        if not m["voice"]["style"]:
            errors.append("%s: empty voice.style" % m["id"])
        if src is not None:
            for q in m["voice"]["quotes"]:
                if q not in src:
                    errors.append("%s: quote NOT verbatim: %s"
                                  % (m["id"], q))
    if errors:
        print("CHECK FAILED:")
        for e in errors:
            print("  -", e)
        return 1
    print("CHECK OK: 16 profiles non-empty, feng-ge quotes verbatim, "
          "existing 15 unchanged.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
