"""上传附件支持 — 校验/提取/存储/读取（通用文件能力，非学科知识）。

单一来源：/api/upload 端点与 read_upload 工具共用本模块的提取与存储逻辑
（对齐「一处实现、两端注册」——避免 server/tools 各写一份的同步教训）。

支持类型：文本类（.md/.py/.txt/.json/.yaml/.csv/.log 等，UTF-8→GBK→latin-1 编码探测）
+ PDF（pypdf 提取文本层；扫描件无文本层/缺依赖 → 明确提示）
+ Word .docx（python-docx 按 body 顺序提取段落与表格文本，v2.18——试卷批改主流输入）。
.doc（老式二进制）不支持：提示另存为 .docx / .md。
"""

import hashlib
import re
import time
from pathlib import Path
from typing import Any

TEXT_EXTS = {
    ".md", ".py", ".txt", ".json", ".yaml", ".yml", ".csv", ".log",
    ".xml", ".html", ".js", ".ts", ".c", ".cpp", ".h", ".java", ".go",
    ".rs", ".sh", ".bat", ".ini", ".toml",
}
DOCX_EXT = ".docx"
PDF_EXT = ".pdf"
ALLOWED_EXTS = TEXT_EXTS | {PDF_EXT, DOCX_EXT}

# 提取文本落盘上限（原文照存；提取截断防超长文件撑爆上下文与磁盘）
MAX_TEXT_CHARS = 200_000

_ID_RE = re.compile(r"^[0-9a-f]{12}$")


def _decode_text(raw: bytes) -> str:
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_docx(path: Path) -> tuple[bool, str]:
    """python-docx 提取：按 body 顺序遍历段落与表格（表格单元格逐行提取），
    保持版面顺序——document.paragraphs 不含表格内文本，试卷答案常在表格中。"""
    try:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        doc = Document(str(path))
    except Exception as e:  # noqa: BLE001 - 损坏/加密/非 docx 转为友好提示
        return False, f"Word 文档解析失败: {e}（请确认是 .docx 格式且未加密）"
    parts: list[str] = []
    try:
        for child in doc.element.body.iterchildren():
            tag = child.tag
            if tag.endswith("}p"):
                parts.append(Paragraph(child, doc).text)
            elif tag.endswith("}tbl"):
                for row in Table(child, doc).rows:
                    for cell in row.cells:
                        parts.append(cell.text)
    except Exception as e:  # noqa: BLE001
        return False, f"Word 文档提取失败: {e}"
    text = "\n".join(parts).strip()
    if not text:
        return False, "该 Word 文档没有可提取的文本内容"
    return True, text


def extract_text(path: Path, ext: str) -> tuple[bool, str]:
    """(ok, 文本或错误提示)。text 类解码；pdf 类 pypdf 提取；docx 类 python-docx 提取。"""
    if ext in TEXT_EXTS:
        raw = path.read_bytes()
        if b"\x00" in raw[:512]:
            return False, "二进制文件（无法作为文本读取）"
        return True, _decode_text(raw)
    if ext == DOCX_EXT:
        try:
            import docx  # noqa: F401
        except ImportError:
            return False, "未安装 python-docx，无法解析 Word 文档。请先 `pip install python-docx`。"
        return _extract_docx(path)
    if ext == PDF_EXT:
        try:
            from pypdf import PdfReader
        except ImportError:
            return False, "未安装 pypdf，无法解析 PDF。请先 `pip install pypdf`。"
        try:
            reader = PdfReader(str(path))
            pages = [(p.extract_text() or "") for p in reader.pages]
        except Exception as e:  # noqa: BLE001 - 提取失败转为友好提示
            return False, f"PDF 解析失败: {e}"
        text = "\n\n".join(pages).strip()
        if not text:
            return False, "该 PDF 是扫描件（无文本层），暂不支持 OCR 解析"
        return True, text
    return False, f"不支持的文件类型: {ext}"


def save_upload(uploads_dir: str, name: str, data: bytes, config: dict) -> tuple[bool, str, dict | None]:
    """校验 + 提取 + 落盘。返回 (ok, file_id 或错误信息, 元信息或 None)。"""
    ext = Path(name or "").suffix.lower()
    if ext not in ALLOWED_EXTS:
        return False, f"不支持的文件类型: {ext or '（无扩展名）'}（支持: {', '.join(sorted(ALLOWED_EXTS))}）", None
    max_mb = int(config.get("max_size_mb", 10))
    if len(data) > max_mb * 1024 * 1024:
        return False, f"文件超过大小上限 {max_mb}MB", None
    file_id = hashlib.sha1(f"{time.time_ns()}-{name}".encode()).hexdigest()[:12]
    base = Path(uploads_dir)
    base.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^\w.\-]+", "_", name)[:80]
    orig_path = base / f"{file_id}_{safe_name}"
    orig_path.write_bytes(data)
    ok, text = extract_text(orig_path, ext)
    if not ok:
        orig_path.unlink(missing_ok=True)  # 提取失败不保留垃圾文件
        return False, text, None
    text = text[:MAX_TEXT_CHARS]
    (base / f"{file_id}.txt").write_text(text, encoding="utf-8")
    return True, file_id, {
        "file_id": file_id,
        "name": name,
        "size": len(data),
        "ext": ext,
        "chars": len(text),
        "preview": text[:300],
    }


def upload_text_path(uploads_dir: str, file_id: str) -> Path | None:
    # 入口统一校验：file_id 必须是 12 位 hex——否则 Path 拼接会路径穿越
    # （"../..\\Windows\\xxx" 能读出 uploads 目录外的任意 .txt，2026-08-15 评审修复）。
    if not _ID_RE.match(file_id):
        return None
    p = Path(uploads_dir) / f"{file_id}.txt"
    return p if p.is_file() else None


def upload_meta(uploads_dir: str, file_id: str) -> dict | None:
    """从落盘文件重建元信息（管理区列表用）。"""
    base = Path(uploads_dir)
    txt = base / f"{file_id}.txt"
    if not txt.is_file():
        return None
    origs = sorted(base.glob(f"{file_id}_*"))
    name = origs[0].name[len(file_id) + 1:] if origs else "（原文已清理）"
    size = origs[0].stat().st_size if origs else txt.stat().st_size
    return {
        "file_id": file_id,
        "name": name,
        "size": size,
        "chars": txt.stat().st_size,
        "mtime": int(txt.stat().st_mtime),
    }


def list_uploads(uploads_dir: str) -> list[dict]:
    base = Path(uploads_dir)
    if not base.is_dir():
        return []
    # 只认提取文本文件 {12位id}.txt——原文（fid_<name>.txt）同名后缀会被 glob 误收
    metas = [
        m for m in (upload_meta(uploads_dir, p.stem) for p in base.glob("*.txt") if _ID_RE.match(p.stem)) if m
    ]
    metas.sort(key=lambda m: m.get("mtime", 0), reverse=True)
    return metas


def delete_upload(uploads_dir: str, file_id: str) -> bool:
    if not _ID_RE.match(file_id):
        return False
    base = Path(uploads_dir)
    deleted = False
    for p in list(base.glob(f"{file_id}_*")) + [base / f"{file_id}.txt"]:
        try:
            p.unlink()
            deleted = True
        except OSError:
            pass
    return deleted


def build_attachment_block(uploads_dir: str, file_id: str, max_chars: int = 2000) -> str:
    """注入到用户消息的附件标记块（截断 + read_upload 指引）。"""
    p = upload_text_path(uploads_dir, file_id)
    if p is None:
        return f"[附件 {file_id}]（已删除或不可用）"
    text = p.read_text(encoding="utf-8")
    excerpt = text[:max_chars]
    truncated = len(text) > max_chars
    block = f"[附件 {file_id}]\n{excerpt}"
    if truncated:
        block += f"\n……（内容截断，全文 {len(text)} 字符，用 read_upload(file_id='{file_id}') 读取）"
    return block


def read_upload_handler(uploads_dir: str, args: dict[str, Any]) -> str:
    """read_upload 工具 handler：按 file_id 读附件全文（与项目根无关）。"""
    file_id = str(args.get("file_id", "")).strip()
    if not file_id:
        return "参数错误: 缺少 file_id（来自对话中的 [附件 xxx] 标记）"
    p = upload_text_path(uploads_dir, file_id)
    if p is None:
        return f"附件不存在或已删除: {file_id}（设置面板可查看现有附件）"
    return p.read_text(encoding="utf-8")
