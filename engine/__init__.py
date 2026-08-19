"""露娜引擎（Luna Engine）——领域无关的智能体核心。

边界纪律（2026-08-19，Phase B）：
- 零领域词汇：本包代码不得出现任何领域专属词汇（词表由 tests/test_engine_boundary.py
  强制执行）。
- 单向依赖：engine 不得 import 应用层（teaching/）或 core 中的领域模块。
- 应用层通过插件接口（工具注册表、prompt 文本、hook、模板数据）使用引擎。
"""
