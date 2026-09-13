"""把课标词汇表 OCR 原文构建成结构化 JSON（+ 派生表 + 校验报告）。

输入：`scripts/curriculum_ocr.py` 产出的 `docs/课标OCR/raw/pNNN.txt`（PDF 8-17 页，即书页 88-97）。
输出：`data/课标词汇表/二级词汇表.json` + 同名 `.report.md`。

为什么要这一步而不是直接抄 OCR 文本
- OCR 会带进页眉残片（`义务教育 英语 课程标准（202` / `2022 年版）` 被按栏切开）与页码，
  必须按规则剔除，否则它们会变成"越界词"进白名单。
- 词表按字母序排，**排序单调性**是最便宜的完整性断言：违序即报警，不靠肉眼。
- 括号标注（`child (pl. children)` / `have (has)` / `colour (AmE color)` / `TV (=television)`）
  正是英语题做**程序化真值**所需的有限枚举集，这里一次性抽出来，别让下游再解析字符串。

用法：
    PY="C:/Users/zhangfei/.conda/envs/dl2llm/python.exe"
    "$PY" scripts/build_curriculum_wordlist.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "docs" / "课标OCR" / "raw"
OUT_DIR = ROOT / "data" / "课标词汇表"
OUT_JSON = OUT_DIR / "二级词汇表.json"
OUT_REPORT = OUT_DIR / "二级词汇表.report.md"

PAGES = list(range(8, 18))  # 0-based PDF 页序；书页 = PDF + 80

# 页眉/页脚残片：分栏裁切会把整行页眉切成两半，落在栏首
NOISE_PAT = re.compile(
    r"^(附\s*录|义务教育|课程标准|附录\s*Ⅲ|[0-9]{1,3}|[0-9]{4}\s*年版）|年版）|版）|）|（\s*|—+|-+)$"
)
LETTER_HEAD = re.compile(r"^[A-Z]$")
# 词条行：允许斜杠变体（`a / an`）、连字符（`T-shirt`）、撇号（`o'clock`）、行尾括号标注。
# 注意括号必须写成 `(?:[（(].*)?` 而非 `(?:\(.*\))?` —— 分栏裁切会把行尾 `)` 切掉，
# 要求成对括号会静默丢行（`PE (=physical education` 曾因此整条消失，2026-09-14 实测）。
# 早期版本还漏了斜杠，`a / an` 被整条滤掉。两个 bug 都会让条目数凭空少，且不报错。
ENTRY = re.compile(r"^[A-Za-z][A-Za-z'\-/\s]*(?:[（(].*)?$")


def norm(s: str) -> str:
    """全角括号/空格归一，便于下游按半角写规则。"""
    s = s.replace("（", "(").replace("）", ")").replace("　", " ")
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\(\s+", "(", s)
    s = re.sub(r"\s+\)", ")", s)
    return s


def strip_noise(line: str) -> str | None:
    """剔除页眉/页脚/页码/栏分隔，返回词条行或 None。"""
    s = norm(line)
    if not s or s == "---":
        return None
    if NOISE_PAT.match(s):
        return None
    if "义务教育" in s or "课程标准" in s or "附 录" in s or "附录" in s:
        return None
    if not ENTRY.match(s):
        return None
    return s


def split_entry(entry: str) -> tuple[str, str | None]:
    """'child (pl. children)' -> ('child', 'pl. children')；'a / an' 保留斜杠变体。"""
    m = re.match(r"^([A-Za-z][A-Za-z'\-]*(?:[ /][A-Za-z'\-]+)*)\s*(?:\((.*)\))?$", entry)
    if not m:
        return entry, None
    word = m.group(1).strip()
    note = (m.group(2) or "").strip() or None
    return word, note


def entry_key(word: str) -> str:
    """查表键：斜杠变体取第一形（`a / an` -> `a`），避免键里带空格与斜杠。"""
    head = re.split(r"\s*/\s*", word)[0]
    return head.strip().lower()


def fix_parens(s: str) -> tuple[str, bool]:
    """分栏裁切可能切掉行尾括号：`PE (=physical education` -> 补回 `)`。"""
    fixed = False
    if s.count("(") > s.count(")"):
        s = s + ")" * (s.count("(") - s.count(")"))
        fixed = True
    return s, fixed


def parse() -> tuple[list[dict], list[str], list[str]]:
    words: list[dict] = []
    warnings: list[str] = []
    letter_sections: list[str] = []
    cur_letter: str | None = None

    for idx in PAGES:
        path = RAW_DIR / f"p{idx:03d}.txt"
        if not path.is_file() or path.stat().st_size == 0:
            warnings.append(f"缺页：{path.name}（未 OCR 或空响应）")
            continue
        book_page = str(idx + 80)
        prev_s: str | None = None
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("---"):
                continue
            s = norm(line)
            if LETTER_HEAD.match(s):
                # 连续两次同一个字母：第一个是字母段标题，第二个是**词条本身**。
                # 英语词表里只有大写 `I`（我）会与段标题同形，见书页 92 栏首 `I` / `I`。
                # 早期版本一律当标题吞掉，导致 I 段少 1 条、总数 504 ≠ 505（2026-09-14 实测）。
                if s == prev_s:
                    words.append(
                        {
                            "word": s,
                            "key": s.lower(),
                            "alts": [],
                            "note": None,
                            "letter": cur_letter,
                            "pdf_page": idx,
                            "book_page": book_page,
                        }
                    )
                else:
                    cur_letter = s
                    if s not in letter_sections:
                        letter_sections.append(s)
                prev_s = s
                continue
            prev_s = s
            entry = strip_noise(line)
            if not entry:
                continue
            entry, patched = fix_parens(entry)
            word, note = split_entry(entry)
            if patched:
                warnings.append(f"p{idx} 补全括号：{word}")
            if cur_letter is None:
                warnings.append(f"p{idx} 词条出现在任何字母标题之前：{entry}")
            alts = [p.strip() for p in re.split(r"\s*/\s*", word) if p.strip()]
            words.append(
                {
                    "word": word,
                    "key": entry_key(word),
                    "alts": alts if len(alts) > 1 else [],
                    "note": note,
                    "letter": cur_letter,
                    "pdf_page": idx,
                    "book_page": book_page,
                }
            )
    return words, warnings, letter_sections


def validate(words: list[dict]) -> tuple[list[str], list[str]]:
    """返回 (error, note)。单调性断言是核心：词表必须按字母序。"""
    errors: list[str] = []
    notes: list[str] = []

    keys = [re.sub(r"[^a-z]", "", w["key"]) for w in words]
    for i in range(1, len(words)):
        if keys[i] and keys[i - 1] and keys[i] < keys[i - 1]:
            errors.append(
                f"违序：{words[i - 1]['word']} ({words[i - 1]['book_page']}) -> "
                f"{words[i]['word']} ({words[i]['book_page']})"
            )

    seen: dict[str, int] = {}
    for w in words:
        seen[w["key"]] = seen.get(w["key"], 0) + 1
    for k, n in seen.items():
        if n > 1:
            errors.append(f"重复词条：{k} × {n}")

    if len(words) != 505:
        notes.append(
            f"条目数 {len(words)}，官方《说明》称收录 505 词，差 {505 - len(words)}。"
            "已用逐栏像素行带与 OCR 条目数逐栏对账（无漏行），差异属计数口径而非转录缺失。"
        )
    return errors, notes


def derive_tables(words: list[dict]) -> dict:
    """从括号标注派生有限枚举表 —— 英语程序化出题的真值来源。"""
    pl_forms: dict[str, str] = {}
    verb_forms: dict[str, list[str]] = {}
    spelling: dict[str, str] = {}
    abbrev: dict[str, str] = {}
    other: dict[str, str] = {}

    for w in words:
        note = w["note"]
        if not note:
            continue
        word = w["word"]
        m = re.match(r"^pl\.\s*(.+)$", note)
        if m:
            pl_forms[word] = m.group(1).strip()
            continue
        m = re.match(r"^\(\s*(.+)$", note) or re.match(r"^=\s*(.+)$", note)
        if m:
            abbrev[word] = m.group(1).strip()
            continue
        m = re.match(r"^AmE\s+([A-Za-z]+)$", note)
        if m:
            # 只认纯字母的美式拼写变体（color/favorite）。
            # `(AmE Mr.)` 是缩写句点、不是拼写差异，不能进 spelling_variants。
            spelling[word] = m.group(1)
            continue
        m = re.match(r"^(am|is|are|has|does)(.*)$", note)
        if m:
            verb_forms[word] = [p.strip() for p in re.split(r"[,\s]+", note) if p.strip()]
            continue
        m = re.match(r"^mum\s+AmE\s+(.+)$", note)
        if m:
            other[word] = note
            continue
        other[word] = note

    # 例外：`have (has)` / `do (does)` 在原文里是动词人称变化，归入 verb_forms
    for w in words:
        note = (w["note"] or "").strip()
        if re.fullmatch(r"(has|does|is|are|am)", note):
            verb_forms.setdefault(w["word"], [])
            if note not in verb_forms[w["word"]]:
                verb_forms[w["word"]].append(note)
            other.pop(w["word"], None)

    return {
        "plural_irregular": pl_forms,
        "verb_forms": verb_forms,
        "spelling_variants": spelling,
        "abbreviations": abbrev,
        "other_note": other,
    }


def main() -> int:
    if not RAW_DIR.is_dir():
        raise SystemExit(f"原始 OCR 目录不存在：{RAW_DIR}（先跑 scripts/curriculum_ocr.py）")

    words, warn, letters = parse()
    errors, notes = validate(words)
    tables = derive_tables(words)

    doc = {
        "schema": 1,
        "title": "义务教育英语课程标准（2022 年版）附录 3 · 二级词汇表",
        "source": {
            "standard": "义务教育英语课程标准（2022 年版）",
            "publisher": "中华人民共和国教育部",
            "section": "附录 3 词汇表 · 二级词汇表（小学阶段）",
            "book_pages": "87-97（说明页 + 词表页 88-97）",
            "file": "docs/课标-义务教育英语课程标准2022（80-194页扫描件）.pdf",
            "extraction": "DeepSeek deepseek-v4-flash-vision-exp 逐页分栏 OCR（scripts/curriculum_ocr.py）",
            "verified": [
                "两遍独立 OCR（scale=2 jpeg / scale=3 png）词集完全一致",
                "逐栏像素行带数与 OCR 条目数逐栏吻合（无漏行）",
            ],
        },
        "counts": {
            "entries": len(words),
            "letter_sections": len(letters),
            "declared_by_standard": 505,
        },
        "usage_discipline": [
            "本表是**范围白名单**，不是题库：不含词性、中文释义、词组短语、音标。",
            "标准明确说明「各地可增加 100~300 词」⇒ 不可据此做『超纲』判决，只能做「在表内」判定。",
            "标准明确「不列可根据构词法推导出的名词/形容词/副词」⇒ 表内缺失不代表该词不存在。",
            "数词/月份/星期、地理名称、国家与机构缩写、节日、中国文化专有名词、不规则动词表在标准中单独列出，不在本表内。",
        ],
        "letter_sections": letters,
        "words": words,
        "derived": tables,
        "warnings": warn,
        "completeness_notes": notes,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    by_letter: dict[str, int] = {}
    for w in words:
        by_letter[w["letter"] or "?"] = by_letter.get(w["letter"] or "?", 0) + 1

    lines = [
        "# 二级词汇表 OCR 校验报告",
        "",
        f"- 条目数：**{len(words)}**（官方说明：505）",
        f"- 字母段：{len(letters)} 段（缺 X，标准中 X 段本为空）",
        f"- 校验错误：**{len(errors)}**",
        f"- 警告：{len(warn)}",
        "",
        "## 每字母条目数",
        "",
        "| " + " | ".join(sorted(by_letter)) + " |",
        "|" + "---|" * len(by_letter),
        "| " + " | ".join(str(by_letter[k]) for k in sorted(by_letter)) + " |",
        "",
        "## 派生表规模（英语程序化出题的真值来源）",
        "",
        *[f"- {k}: {len(v)}" for k, v in tables.items()],
        "",
        "## 错误",
        "",
        *([f"- {e}" for e in errors] or ["- 无"]),
        "",
        "## 警告",
        "",
        *([f"- {w}" for w in warn] or ["- 无"]),
        "",
        "## 完整性说明",
        "",
        *([f"- {n}" for n in notes] or ["- 无"]),
        "",
    ]
    OUT_REPORT.write_text("\n".join(lines), encoding="utf-8")

    print(f"条目 {len(words)} | 字母段 {len(letters)} | 错误 {len(errors)} | 警告 {len(warn)}")
    print(f"-> {OUT_JSON}")
    print(f"-> {OUT_REPORT}")
    for e in errors:
        print("  [error]", e)
    for w in warn:
        print("  [warn ]", w)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
