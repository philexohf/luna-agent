"""docx 样式工具（教学工具箱共享）：段落/字体格式复制、按锚点插入段落。

模板驱动生成（试卷出卷/教案生成）共用——以模板为基底写 docx 时，
深拷贝模板段落的 pPr/rPr 保留版式，再插入新内容。
"""

from __future__ import annotations

import copy

from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph


def clone_pPr(dst_p: Paragraph, src_p: Paragraph, drop_num: bool = False) -> None:
    """复制段落格式（pPr）；drop_num=True 时剥离 Word 自动编号（新题用显式文本题号）。

    CT_P.pPr 是只读 property——用 lxml insert 把 pPr 放到段落首子元素位置。
    """
    src_pPr = src_p._p.pPr
    if src_pPr is None:
        return
    new_pPr = copy.deepcopy(src_pPr)
    if drop_num:
        for el in new_pPr.findall(qn("w:numPr")):
            new_pPr.remove(el)
    old = dst_p._p.pPr
    if old is not None:
        dst_p._p.remove(old)
    dst_p._p.insert(0, new_pPr)


def clone_rPr(dst_run, src_p: Paragraph) -> None:
    """复制首个 run 的字体格式（rPr）。CT_R.rPr 只读——用 lxml insert。"""
    for r in src_p.runs:
        if r._r.rPr is not None:
            new_rPr = copy.deepcopy(r._r.rPr)
            old = dst_run._r.rPr
            if old is not None:
                dst_run._r.remove(old)
            dst_run._r.insert(0, new_rPr)
            return


def insert_para_after(anchor: Paragraph, text: str, style_src: Paragraph,
                      empty: bool = False) -> Paragraph:
    """在 anchor 之后插入新段落（复制样式源段落格式），返回新段落。"""
    new_p = OxmlElement("w:p")
    anchor._p.addnext(new_p)
    para = Paragraph(new_p, style_src._parent)
    clone_pPr(para, style_src, drop_num=True)
    if not empty:
        run = para.add_run(text)
        clone_rPr(run, style_src)
    return para
