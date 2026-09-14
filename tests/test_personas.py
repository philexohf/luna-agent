"""六位导师「设定」的一致性守卫（2026-09-14 新增）。

为什么要有这个测试
------------------
导师设定分散在**四处**、靠人手工同步：
  `prompts/personas/*.md`（人格 + tools 白名单）
  `teaching/persona.py::KNOWN_TOOL_NAMES`（白名单校验门槛）
  `teaching/tools.py::_TOOL_ORDER`（装配层的工具全集）
  `config.yaml::mentors.*.skills`（导师 ↔ 技能文件绑定）

这四处任一处漏同步，都**不会自己报错**，只会静默降级。本轮复查实测到四类：

  1. **白名单写了不存在的工具名** → `parse_persona` 抛错 → 整份人格被拒 → 该导师从注册表
     消失（`valid_styles` 少一项），只有一行 `logger.warning`；界面上直接看不到这位导师。
  2. **新增工具后忘同步 `KNOWN_TOOL_NAMES`** → 导师**写不进**该工具（后果同 1）。
     `english_verify` 本轮就是这样漏的：`english.py` 生成的题面、`skills/english.md` 第 5 条
     与反例第 65 行**三处**都写着「必须调用 english_verify」，而奥斯特拉根本拿不到它——
     更糟的是改 persona 想补也补不上（会被 1 的校验直接拒掉，导师整个消失）。
  3. **技能文件要求调用 X，但该导师白名单没有 X** → 模型被反复要求做一件做不到的事。
     实测：阿尔忒弥斯（科学）绑了 `math-tutor` 却没有 math_*；欧若拉（通用）绑了
     `math-tutor` + `chinese` 却没有 math_*/chinese_*。技能是**绑定**进来的，不看白名单。
  4. **`system.md` 提到的工具对某位导师不可见** → 同上，且影响面最大（它对所有导师生效）。
     实测：`teaching_skill_save` 只在露娜的白名单里，其余 5 位却被要求「沉淀技能卡」。

断言从这里出发，把四类都钉住。`prompts/` 与 `config.yaml` 都在版本控制内，CI 可跑。
"""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.persona import (  # noqa: E402
    KNOWN_TOOL_NAMES,
    ManifestError,
    list_personas,
    parse_persona,
)
from luna_agent.teaching.tools import _TOOL_ORDER, make_tools  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
PROMPTS = REPO_ROOT / "prompts"
PERSONAS = PROMPTS / "personas"
SKILLS = PROMPTS / "skills"

# 官方导师名单：写死在此，是为了让「某位导师被静默挤掉」变成红灯
EXPECTED_MENTORS = {"luna", "artemis", "ishtar", "aurora", "ostara", "yaoji"}


def _config() -> dict:
    return yaml.safe_load((REPO_ROOT / "config.yaml").read_text(encoding="utf-8"))


def _registry():
    return list_personas(str(PROMPTS))


def _mentions(text: str) -> set[str]:
    """文本里出现的工具名（按词边界，避免 `read` 命中 `already`）。"""
    return {
        t
        for t in KNOWN_TOOL_NAMES
        if re.search(r"(?<![a-z_])" + re.escape(t) + r"(?![a-z_])", text)
    }


def _bound_skill_files(pid: str, manifest) -> list[Path]:
    """该导师实际注入的技能文件（manifest 优先，缺省回退 config）。"""
    names = list(manifest.skills) or (_config().get("mentors", {}).get(pid) or {}).get("skills") or []
    return [SKILLS / f"{n}.md" for n in names]


class TestToolNameRegistry:
    """白名单校验门槛 vs 装配层工具全集，必须双向一致。"""

    def test_known_names_equal_tool_order(self):
        assert set(KNOWN_TOOL_NAMES) == set(_TOOL_ORDER), (
            f"KNOWN_TOOL_NAMES 与 _TOOL_ORDER 不一致。"
            f"本表多出（幽灵工具）: {sorted(set(KNOWN_TOOL_NAMES) - set(_TOOL_ORDER))}；"
            f"本表缺失（导师将写不进该工具）: {sorted(set(_TOOL_ORDER) - set(KNOWN_TOOL_NAMES))}"
        )

    def test_both_lists_have_no_duplicates(self):
        assert len(KNOWN_TOOL_NAMES) == len(set(KNOWN_TOOL_NAMES))
        assert len(_TOOL_ORDER) == len(set(_TOOL_ORDER))

    def test_make_tools_only_builds_declared_names(self, tmp_path):
        """装配出来的工具名必须都在 _TOOL_ORDER 内（防 _TOOL_ORDER 写错名字）。"""
        built = {t.name for t in make_tools(str(tmp_path))}
        assert built <= set(_TOOL_ORDER), f"未登记的装配输出: {sorted(built - set(_TOOL_ORDER))}"

    def test_english_verify_is_whitelistable(self):
        """回归钉：英语导师必须能拿到判题工具。

        本轮的 bug 是 KNOWN_TOOL_NAMES 缺 english_verify —— 后果不是「工具失效」，
        而是**整份人格被拒、导师从注册表消失**，所以这里同时断言到 persona 解析层。
        """
        assert "english_verify" in KNOWN_TOOL_NAMES
        manifest = parse_persona((PERSONAS / "ostara.md").read_text(encoding="utf-8"), source="ostara")
        assert "english_verify" in manifest.tools


class TestOfficialMentors:
    """六位官方导师必须齐全、可解析、字段完整。"""

    def test_all_six_registered_without_errors(self):
        reg, errors = _registry()
        assert errors == [], f"人格解析错误（该导师会静默消失）: {errors}"
        assert set(reg) == EXPECTED_MENTORS, f"导师名单不符: {sorted(reg)}"

    def test_id_matches_filename(self):
        reg, _ = _registry()
        for pid, manifest in reg.items():
            assert manifest.id == pid
            assert (PERSONAS / f"{pid}.md").is_file()

    def test_required_fields_filled(self):
        reg, _ = _registry()
        for pid, m in reg.items():
            assert m.name.strip(), pid
            assert m.role.strip(), pid
            assert m.tagline.strip(), pid
            assert m.subject.strip(), f"{pid}: subject 为空（前端选择器会显示空白）"

    def test_tagline_follows_identity_dash_duty_convention(self):
        """tagline 统一为「神话身份——职责关键词」，前端选择器靠它区分导师。"""
        reg, _ = _registry()
        for pid, m in reg.items():
            assert "——" in m.tagline, f"{pid}: tagline 缺少「——」，选不出职责"

    def test_body_carries_demo_line(self):
        """人格正文都要带一条「示范」——它是口吻的可执行锚点，不是装饰。"""
        reg, _ = _registry()
        for pid, m in reg.items():
            assert "示范" in m.body, f"{pid}: 正文缺少「示范」句"
            assert len(m.body) > 80, f"{pid}: 正文过短，人格形同虚设"

    def test_subjects_are_distinct(self):
        reg, _ = _registry()
        subjects = [m.subject for m in reg.values()]
        assert len(subjects) == len(set(subjects)), f"学科重复: {subjects}"

    def test_persona_files_have_no_bom(self):
        """BOM 看字节，不看终端渲染（aurora.md 曾带 BOM，与导入模板产物不一致）。"""
        for path in sorted(PERSONAS.glob("*.md")):
            raw = path.read_bytes()
            assert raw[:3] != b"\xef\xbb\xbf", f"{path.name} 带 UTF-8 BOM"


class TestToolVisibility:
    """导师看得见的工具，必须覆盖所有指令要求它调用的工具。"""

    def test_whitelisted_tools_all_exist(self):
        reg, _ = _registry()
        for pid, m in reg.items():
            ghost = sorted(set(m.tools) - set(_TOOL_ORDER))
            assert not ghost, f"{pid}: 白名单含未装配工具 {ghost}（会被静默过滤）"

    def test_tools_required_by_system_prompt_are_visible_to_every_mentor(self):
        """system.md 对所有导师生效，它提到的工具每位导师都必须看得到。"""
        required = _mentions((PROMPTS / "system.md").read_text(encoding="utf-8"))
        reg, _ = _registry()
        for pid, m in reg.items():
            missing = sorted(required - set(m.tools))
            assert not missing, f"{pid}: system.md 要求用 {missing}，但白名单里没有 → 被要求做做不到的事"

    def test_tools_required_by_bound_skills_are_visible(self):
        """绑定技能文件里写着「必须调用 X」的工具，必须在该导师白名单内。

        技能是按 config/manifest 绑定注入的，**不看工具白名单**——两者错配就会
        让模型反复尝试调用看不见的工具（阿尔忒弥斯/欧若拉曾如此）。
        """
        reg, _ = _registry()
        offenders = {}
        for pid, m in reg.items():
            text = m.body
            for path in _bound_skill_files(pid, m):
                if path.is_file():
                    text += path.read_text(encoding="utf-8")
            missing = sorted(_mentions(text) - set(m.tools))
            if missing:
                offenders[pid] = missing
        assert not offenders, f"技能/正文要求调用但导师看不到的工具: {offenders}"


class TestSkillBindings:
    """导师 ↔ 技能文件的绑定必须双向无悬空。"""

    def test_bound_skill_files_exist(self):
        reg, _ = _registry()
        for pid, m in reg.items():
            for path in _bound_skill_files(pid, m):
                assert path.is_file(), f"{pid}: 绑定了不存在的技能文件 {path.name}"

    def test_no_orphan_skill_files(self):
        """每个技能文件都该被至少一位导师绑定，否则是死文件。"""
        reg, _ = _registry()
        bound: set[str] = set()
        for pid, m in reg.items():
            bound |= {p.stem for p in _bound_skill_files(pid, m)}
        orphans = sorted({p.stem for p in SKILLS.glob("*.md")} - bound)
        assert not orphans, f"未被任何导师绑定的技能文件: {orphans}"

    def test_config_mentors_and_personas_are_one_to_one(self):
        keys = set((_config().get("mentors") or {}))
        reg, _ = _registry()
        assert keys == set(reg), (
            f"config.mentors 与 personas 不匹配：仅 config={sorted(keys - set(reg))}，"
            f"仅 persona={sorted(set(reg) - keys)}"
        )


class TestDegradationIsLoud:
    """降级必须出声。静默降级是这几类 bug 能长期存活的原因。"""

    def test_bad_tool_name_rejects_whole_manifest_with_hint(self):
        md = "---\nid: ghost\nname: 幽灵\nrole: 导师\ntagline: 测试——用\ntools: [no_such_tool]\n---\n正文\n"
        with pytest.raises(ManifestError) as ei:
            parse_persona(md, source="<ghost>")
        msg = str(ei.value)
        assert "no_such_tool" in msg
        assert "KNOWN_TOOL_NAMES" in msg, "报错须指向同步位置，否则改的人不知道去哪改"
        assert "消失" in msg, "报错须点明后果（整份人格被拒），否则会被当成普通告警忽略"

    def test_list_personas_reports_broken_file_instead_of_silence(self, tmp_path):
        """坏文件必须进 errors（调用方才有机会告警），而不是无声跳过。"""
        d = tmp_path / "personas"
        d.mkdir()
        (d / "good.md").write_text(
            "---\nid: good\nname: 好\nrole: 导师\ntagline: 测试——用\n---\n正文\n", encoding="utf-8"
        )
        (d / "broken.md").write_text("没有 frontmatter\n", encoding="utf-8")
        reg, errors = list_personas(str(tmp_path), imported_dir=str(tmp_path / "empty"))
        assert set(reg) == {"good"}
        assert any("broken" in e for e in errors), errors

    def test_load_style_warns_once_when_persona_missing(self):
        """人格缺失时注入一行空壳标题，必须留下告警（此前完全静默）。

        注意**不要用 caplog**：`engine/logging_setup.py` 会把 `luna_agent` logger 的
        `propagate` 置 False，只要本套件里先有测试构造过 agent，caplog（挂在 root）
        就一条也收不到——单独跑通过、全量跑报红（本用例第一版就是这样翻车的）。
        改为直接挂 handler，与全局日志配置解耦。
        """
        from luna_agent.teaching.agent import TeachingAgent

        agent = TeachingAgent.__new__(TeachingAgent)  # 不跑 __init__：无需真 LLM/DB
        agent._persona_registry = {}
        agent._missing_persona_warned = set()
        agent._prompt_file_cache = {}
        agent.agent_root = str(REPO_ROOT)
        agent.logger = logging.getLogger("luna_agent.test.persona_fallback")

        captured: list[logging.LogRecord] = []

        class _Collect(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                captured.append(record)

        handler = _Collect()
        agent.logger.addHandler(handler)
        prev_level, prev_disable = agent.logger.level, logging.root.manager.disable
        agent.logger.setLevel(logging.WARNING)
        logging.disable(logging.NOTSET)
        try:
            block = agent._load_style("__no_such_mentor__")
            agent._load_style("__no_such_mentor__")  # 第二次不应再刷屏
        finally:
            agent.logger.removeHandler(handler)
            agent.logger.setLevel(prev_level)
            logging.disable(prev_disable)

        assert block.strip() == "# 当前人格：__no_such_mentor__"
        hits = [r for r in captured if "没有可用的人格文件" in str(r.getMessage())]
        assert len(hits) == 1, f"告警次数应为 1（去重），实际 {len(hits)}"
        assert "__no_such_mentor__" in str(hits[0].getMessage())


class TestSubjectToolsAreDeclared:
    """持有某学科工具 → 人格正文必须声明该学科（2026-09-14 新增）。

    成因：`artemis` 的 `math_*` 是修「技能文件要求调用、导师白名单却没有」那个 bug 时
    补上的（`CHANGELOG` v2.26「给阿尔忒弥斯补 math_*（科学要算数）」），**补了工具没补人格**——
    实测它的正文一条都没提数学。同类风险：`luna`（编程）持 `math_*` 靠的是正文那句
    「理科通用：代码里很多逻辑本就是数学的实现」（同一轮补上因果）。

    「有工具但模型不知道自己该用」是**静默的**：`test_tools_required_by_bound_skills_are_visible`
    只保证「技能要求的工具拿得到」，不保证「拿了工具的人知道要用」。所以这里机械钉住。
    判据刻意宽松（词根任一命中即可）——它是**底线**，不是精确断言。
    """

    DECLARATIONS = {
        "math": ("数学", "数理", "算数", "计算"),
        "chinese": ("语文", "文言", "诗", "写作"),
        "english": ("英语", "英文", "词源"),
    }

    def test_each_subject_tool_family_is_declared_in_body(self):
        reg, _ = _registry()
        offenders: dict[str, list[str]] = {}
        for pid, m in reg.items():
            families = {t.split("_")[0] for t in m.tools} & set(self.DECLARATIONS)
            for fam in sorted(families):
                if not any(w in m.body for w in self.DECLARATIONS[fam]):
                    offenders.setdefault(pid, []).append(fam)
        assert not offenders, (
            "这些导师拿到了学科工具，但人格正文没有任何该学科的声明（模型不会主动用）"
            f"——补正文，或摘掉工具：{offenders}"
        )


class TestMythologyClaims:
    """神话口径守卫（2026-09-14 新增）。

    写人设小传时最容易犯的错，是把「后世流传」甚至「现代再创作」当成古代神话直述——
    文从字顺、毫无破绽，却会让孩子在课堂上说错。这类错误**自查看不出来**，
    所以每条都必须靠外部考据（见 `docs/人物神话考据.md`）。

    下面守的是**本轮实际写错过、或明确拍板过的具体几处**，不是文风规范，
    不要照这个模式无限扩写；新增守卫前请先补进考据底账。
    """

    def _body(self, pid: str) -> str:
        reg, _ = _registry()
        return reg[pid].body

    def _tagline(self, pid: str) -> str:
        reg, _ = _registry()
        return reg[pid].tagline

    def test_tithonus_becomes_a_cicada_not_a_cricket(self):
        """提托诺斯变成的是「蝉」（希腊语 tettix），不是蟋蟀。"""
        body = self._body("aurora")
        assert "蟋蟀" not in body, "aurora: 提托诺斯写成「蟋蟀」，实为「蝉」（tettix / cicada）"
        assert "蝉" in body

    def test_aurora_marks_the_cicada_as_a_later_tradition(self):
        """变形是**后世**说法：最早完整的《荷马致阿佛洛狄忒颂歌》里没有变形，
        结局只是他被关进房间、话无尽地说下去。原典与后世传说必须分开。"""
        assert "后来的说法" in self._body("aurora")

    def test_ostara_hare_story_is_not_told_as_ancient_myth(self):
        """「救下伤鸟变成野兔」是现代民俗再创作，不得以「传说我曾…」直述。

        Ôstara 之名是 1835 年格林复原的、兔子是 1874 年 Holtzman 附会的；
        古籍只有比德 8 世纪一条，既无兔子也无彩蛋。
        """
        body = self._body("ostara")
        assert "传说我曾救下一只" not in body, "ostara: 现代再创作被当成古代传说直述"
        assert "后世" in body, "ostara: 该情节必须标注为后世流传"

    def test_ostara_etymology_is_accurate(self):
        """英语 Easter ← 古英语 Ēostre；德语 Ostern ← 古高地德语 Ôstara——同源两支。

        人设 id 是 `ostara`（古高地德语形）却讲「英语 Easter 源自我的名字」，
        不点明这一层就是把两步词源压成了一步。
        """
        body = self._body("ostara")
        for token in ("Ēostre", "Ôstara", "Easter", "Ostern"):
            assert token in body, f"ostara: 词源口径缺 {token}"

    def test_luna_endymion_keeps_one_identity(self):
        """恩底弥翁是牧羊人／猎人／伊利斯之王；「王子」与「牧羊少年」并列是自相矛盾。"""
        body = self._body("luna")
        assert "凡人王子" not in body, "luna: 恩底弥翁身份自相矛盾（同一句里两个身份）"
        assert "放牧" in body or "牧羊" in body

    def test_artemis_does_not_claim_the_moon(self):
        """阿尔忒弥斯是**后世**才与塞勒涅合流成月神的。

        一旦给她写上月亮属性，就与露娜（罗马月神）撞车——本轮明确拍板：不写。
        """
        body = self._body("artemis")
        for token in ("月亮", "月神"):
            assert token not in body, f"artemis: 出现「{token}」，与露娜（罗马月神）定位撞车"

    def test_ishtar_tagline_keeps_love(self):
        """被删掉的「爱」恰是她最独特的教育价值：不肯放弃任何一个学生。"""
        tagline = self._tagline("ishtar")
        assert "爱" in tagline and "战争" in tagline, (
            f"ishtar: tagline 退化成「战神」，与她「一手执爱、一手执战」的正文割裂 —— {tagline}"
        )

    def test_yaoji_gives_a_method_not_a_divine_book(self):
        """《墉城集仙录》作「敕侍女，授禹策召鬼神之书」并派神将助禹，不是「天书」二字了事。"""
        body = self._body("yaoji")
        assert "天书" not in body, "yaoji: 「授天书」口径偏了（原文为授「策召鬼神之书」+ 派神将）"
        assert "召鬼神" in body and "神将" in body

    def test_yaoji_marks_the_daoist_lineage_as_a_later_title(self):
        """「炎帝之女」（先秦《山海经》）与「云华夫人＝西王母第二十三女」（唐代道教）
        是两套互斥血缘，同时使用就必须点明后者是后世封号。"""
        assert "后世" in self._body("yaoji")


class TestMentorLineageEchoes:
    """导师「谱系呼应」必须**双向**（2026-09-14 新增）。

    起因：`docs/人物神话考据.md` §七 拍板「不删减任何一位的定位，改写成同源呼应」时，
    **只改了奥斯特拉一侧**——她声明「我与欧若拉同词根」，而 `aurora.md` / `luna.md`
    连交接关系都没写。单向声明的代价不是文案不美，是**孩子先问奥斯特拉再问欧若拉时，
    两位导师互相矛盾**；而这类错自查看不出来，所以靠这条断言钉住。

    名单以考据底账 §七 的谱系为准；**新增一条前请先把谱系写进底账**（§八.2）。
    """

    # (导师 A, A 须提到的名字, 导师 B, B 须提到的名字)
    LINEAGE_ECHOES = [
        ("ostara", "欧若拉", "aurora", "奥斯特拉"),
        ("aurora", "露娜", "luna", "欧若拉"),
    ]

    def _body(self, pid: str) -> str:
        reg, _ = _registry()
        return reg[pid].body

    @pytest.mark.parametrize("pid_a, name_b, pid_b, name_a", LINEAGE_ECHOES)
    def test_lineage_is_echoed_on_both_sides(self, pid_a, name_b, pid_b, name_a):
        body_a, body_b = self._body(pid_a), self._body(pid_b)
        assert name_b in body_a, (
            f"{pid_a}: 正文未提到「{name_b}」——单向声明会让两位导师互相矛盾"
            f"（考据底账 §七 的谱系呼应必须两边都有名字）"
        )
        assert name_a in body_b, (
            f"{pid_b}: 正文未提到「{name_a}」——单向声明会让两位导师互相矛盾"
            f"（考据底账 §七 的谱系呼应必须两边都有名字）"
        )
