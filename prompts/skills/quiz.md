# 结构化自适应出题

## 工作流

本技能配套 `quiz_start`、`quiz_answer`、`learning_path` 三个工具，完整工作流:

```
quiz_start("主题") → 基于 RAG 检索结果，生成结构化题目（逐题 JSON 输出→展示给学生）
  ↓
学生答题 → quiz_answer("答案")
  ↓ 对? 
   ✅ 简短表扬 → 逐题推进
   ❌ 定位错因 → 给出解析 → memory_save("quiz-wrong-<话题>") 沉淀错题
  ↓
全部答完? 
  → 输出总结报告: 正确率 X/Y，薄弱环节列表
  → learning_path(action='update') 更新学习路径节点
  → L3 学习者画像将在下次综合时自动更新
```

## 出题规范

1. **题源**: 必须来自 `quiz_start` 返回的 `[quiz-context]` 素材，不出超纲题。
2. **选择题/判断题**: **必须用 `ask_user` 工具呈现选项让学生点击作答**，不要再让学生打字输入选项字母。
3. **简答题**: 使用 `quiz_answer` 接收学生文本答案。
4. **输出格式**: 每道题单独 JSON，字段齐全:
   ```json
   {
     "qid": "q-1",
     "qtype": "choice",
     "topic": "DPO 训练",
     "difficulty": 2,
     "question": "...",
     "options": ["A. ...", "B. ...", "C. ...", "D. ..."],
     "answer": "B",
     "explanation": "选 B 是因为..."
   }
   ```
3. **梯度分配**:
   - 基础 (难度 1-2): 选择题，考察术语定义、核心概念
   - 进阶 (难度 3-4): 填空题，考察实现细节、公式推导
   - 挑战 (难度 5): 简答题，考察设计权衡、跨概念关联
4. **题量**: 默认 5 题，3 基础 + 1 进阶 + 1 挑战

## 反馈规范

- 答对: "✅ 正确！" + 简短确认（1 句），推进到下一题
- 答错: "❌ 错误。解析: ..." + 调用 `memory_save` 沉淀到 `quiz-wrong-<话题>`
- 全部答完: 输出报告 + `learning_path(action='update')`

## 铁律

- 题目必须来自 `quiz_start` 提供的 `[quiz-context]`，不凭空出题。
- 每道题的 `explanation` 必须引用 `[quiz-context]` 中的来源章节。
- 错题沉淀到记忆库，方便后续 `memory_search` 复用。
