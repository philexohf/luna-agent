"""课标扫描件 OCR —— 用 DeepSeek 视觉模型把 PDF 指定页转成文本。

用途：把《义务教育英语课程标准（2022 年版）》附录词汇表（书页 88-97 / PDF 第 8-17 页，
0-based）等**纯扫描无文本层**的页，转成可校对的文本，作为课标词汇白名单的数据来源。

设计要点
- **逐页缓存**：每页转出 `raw/pNNN.txt`，重跑自动跳过已成功页（--force 重跑）。
  空响应视为失败、不落缓存（识图模型偶发返回空字符串，缓存它会把缺口固化）。
- **不猜内容**：提示词强制"逐字转写、不确定就标 [看不清]、不补全、不翻译、不加解释"。
  识图模型的默认行为是"帮你补全成通顺句子"，那对白名单是毒药。
- **按栏切割**：词表是**双栏排版**，整页直读会跨栏按行拼行（实测出现 `cat cup`、
  `sea sorry` 这类合并行，且漏掉 J/K/Q/R/U/V/X/Y/Z 字母标题）。`--columns 2`
  按内容 bbox 竖切成栏、逐栏单独送模型，从根上避免跨栏串行。
- 只读 PDF、只写 output 目录。

依赖：pypdf + Pillow + requests（调 API）。默认解释器
`C:/Users/zhangfei/.conda/envs/dl2llm/python.exe`（本机 dl2llm 环境已有三者）。

用法：
    PY="C:/Users/zhangfei/.conda/envs/dl2llm/python.exe"
    "$PY" scripts/curriculum_ocr.py --pages 13 --columns 2 --scale 2      # 双栏单页试跑
    "$PY" scripts/curriculum_ocr.py --pages 7-18 --columns 2 --scale 2   # 批量
    "$PY" scripts/curriculum_ocr.py --pages 13 --force --columns 1       # 整页直读对照
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PDF = ROOT / "docs" / "课标-义务教育英语课程标准2022（80-194页扫描件）.pdf"
DEFAULT_OUT = ROOT / "docs" / "课标OCR"
DEFAULT_MODEL = "deepseek-v4-flash-vision-exp"
DEFAULT_BASE = "https://api.deepseek.com"

PROMPT = """这是一页中文出版物的扫描图（可能是整页，也可能是整页横向切开的一栏）。请**逐字转写**图中的全部可见文字。

硬性要求：
1. 只输出图中确实存在的字符，**不要补全、不要润色、不要翻译、不要总结**。
2. 若图中有多栏，先完整输出左栏（从上到下），再输出右栏（从上到下），栏间用单独一行 `---` 分隔。
3. 保留原始阅读顺序：先上后下；同一行内的多个条目用一个空格分隔。
4. 看不清的单个字用 [看不清] 占位；整行看不清写 [整行不清]。
5. 页眉、页脚、页码、字母标题（如单独一行的 A / B）一律照抄，不要删、不要合并。
6. 英文单词按图上的原样保留（大小写、连字符、撇号、括号内标注照抄）。
7. 不要输出任何解释、不要加标题、不要用 Markdown 代码块包裹。

直接输出转写结果。"""


def parse_pages(spec: str) -> list[int]:
    """'11' -> [11]；'7-19' -> [7..19]；'7,9,11' -> [7,9,11]（均为 0-based PDF 页序）。"""
    out: list[int] = []
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return sorted(set(out))


def load_api_key(path, provider: str = "deepseek") -> str:
    """从 api_key.json 取 provider 对应的 key（兼容旧单槽格式）。"""
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if isinstance(data.get("keys"), dict) and data["keys"].get(provider):
        return str(data["keys"][provider]).strip()
    if data.get("api_key") and str(data.get("provider") or provider) == provider:
        return str(data["api_key"]).strip()
    raise SystemExit(f"api_key.json 里找不到 provider={provider} 的 key")


def page_image(pdf_path, page_index: int):
    """抽出该页内嵌扫描图（PIL.Image）。"""
    from pypdf import PdfReader

    reader = PdfReader(str(pdf_path))
    images = list(reader.pages[page_index].images or [])
    if not images:
        raise RuntimeError(f"page {page_index} 无内嵌图像（可能是纯文本页）")
    img = images[0].image
    return img if img.mode in ("RGB", "L") else img.convert("RGB")


def content_bbox(img, th: int = 210, min_ink: int = 2):
    """按阈值找内容外框，用来切栏（页边空白不进视野）。"""
    import numpy as np

    a = np.asarray(img.convert("L"))
    dark = a < th
    rows = np.where(dark.sum(axis=1) > min_ink)[0]
    cols = np.where(dark.sum(axis=0) > min_ink)[0]
    if not len(rows) or not len(cols):
        return (0, 0, img.width, img.height)
    return (int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1)


def encode(img, scale: int, fmt: str) -> tuple[bytes, str]:
    from PIL import Image

    if scale != 1:
        img = img.resize((img.width * scale, img.height * scale), Image.LANCZOS)
    buf = io.BytesIO()
    if fmt == "jpeg":
        img.convert("RGB").save(buf, format="JPEG", quality=92)
        mime = "image/jpeg"
    else:
        img.save(buf, format="PNG")
        mime = "image/png"
    return buf.getvalue(), mime


def call_vision(key, model, base_url, img_bytes, mime, timeout: int = 240) -> str:
    import requests

    b64 = base64.b64encode(img_bytes).decode("ascii")
    payload = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 8192,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            }
        ],
    }
    resp = requests.post(
        f"{base_url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json=payload,
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:400]}")
    return (resp.json()["choices"][0]["message"].get("content") or "").strip()


def ocr_page(key, model, base_url, img, columns: int, scale: int, fmt: str, retries: int = 2) -> str:
    """整页或分栏转写。columns>1 时按内容 bbox 竖切成等宽栏，逐栏单独送模型。"""
    if columns <= 1:
        pieces = [(img, "")]
    else:
        x0, y0, x1, y1 = content_bbox(img)
        width = (x1 - x0) / columns
        pieces = [
            (img.crop((int(x0 + i * width), y0, int(x0 + (i + 1) * width), y1)), f"--- 栏 {i + 1} ---")
            for i in range(columns)
        ]
    parts: list[str] = []
    for sub, header in pieces:
        data, mime = encode(sub, scale, fmt)
        text = ""
        for attempt in range(retries + 1):
            try:
                text = call_vision(key, model, base_url, data, mime)
            except Exception:  # noqa: BLE001
                text = ""
            if text:
                break
            time.sleep(1.0 + attempt)
        if not text:
            raise RuntimeError("模型连续返回空响应")
        if header:
            parts.append(f"\n{header}\n{text}")
        else:
            parts.append(text)
    return "\n".join(parts).strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", default=str(DEFAULT_PDF))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--pages", required=True, help="0-based PDF 页序，如 13 或 7-18 或 7,9,11")
    ap.add_argument("--columns", type=int, default=2, help="版式栏数：1=整页直读，2=按内容 bbox 切两栏")
    ap.add_argument("--scale", type=int, default=2, help="扫描图放大倍数（Lanczos），默认 2")
    ap.add_argument("--format", default="jpeg", choices=["jpeg", "png"])
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--base-url", default=DEFAULT_BASE)
    ap.add_argument("--api-key-file", default=str(ROOT / "api_key.json"))
    ap.add_argument("--force", action="store_true", help="忽略缓存重跑")
    ap.add_argument("--sleep", type=float, default=1.0, help="页间间隔秒，避免打爆限流")
    args = ap.parse_args()

    pdf_path = Path(args.pdf)
    out_dir = Path(args.out)
    raw_dir = out_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    if not pdf_path.is_file():
        raise SystemExit(f"PDF 不存在：{pdf_path}")

    pages = parse_pages(args.pages)
    key = load_api_key(args.api_key_file)
    print(f"PDF   : {pdf_path.name}")
    print(f"模型  : {args.model}  (columns={args.columns}, scale={args.scale}, {args.format})")
    print(f"页序  : {pages}  -> {raw_dir}")
    print("-" * 70)

    ok, skipped, failed = 0, 0, []
    for idx in pages:
        dst = raw_dir / f"p{idx:03d}.txt"
        if dst.is_file() and dst.stat().st_size > 0 and not args.force:
            print(f"p{idx:03d}  跳过（已有缓存 {dst.stat().st_size} 字节）")
            skipped += 1
            continue
        t0 = time.time()
        try:
            text = ocr_page(key, args.model, args.base_url, page_image(pdf_path, idx), args.columns, args.scale, args.format)
        except Exception as exc:  # noqa: BLE001 —— 单页失败不中断整批
            print(f"p{idx:03d}  失败：{type(exc).__name__}: {exc}")
            failed.append(idx)
            continue
        if not text:
            print(f"p{idx:03d}  失败：空文本（不落缓存）")
            failed.append(idx)
            continue
        dst.write_text(text, encoding="utf-8")
        latin = len(re.findall(r"[A-Za-z]+", text))
        han = len(re.findall(r"[\u4e00-\u9fff]", text))
        print(f"p{idx:03d}  OK  {len(text):5d} 字符 | 英文串 {latin:4d} | 汉字 {han:4d} | {time.time() - t0:.1f}s")
        ok += 1
        if args.sleep:
            time.sleep(args.sleep)

    parts = []
    for idx in pages:
        f = raw_dir / f"p{idx:03d}.txt"
        if f.is_file() and f.stat().st_size > 0:
            parts.append(f"\n\n===== PDF page {idx} =====\n" + f.read_text(encoding="utf-8"))
    if parts:
        combined = out_dir / "transcript_pages.txt"
        combined.write_text("".join(parts).lstrip(), encoding="utf-8")
        print("-" * 70)
        print(f"合并 -> {combined}")

    print(f"完成：成功 {ok} / 跳过 {skipped} / 失败 {len(failed)} {failed if failed else ''}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
