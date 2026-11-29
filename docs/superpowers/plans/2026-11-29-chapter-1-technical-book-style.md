# 第一章技术书籍版式修订实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 将第一章升级为带有三张原创技术图和分级提示框的技术书籍章节，同时保持实现与测试事实不变。

**Architecture:** 书籍仍由 Zensical 从 `book/` 构建。三张 SVG 作为本地静态资源存放在第一章专属目录，Markdown 只负责引用；正文采用 Material admonition 承载补充信息，不改变 Python 包或测试。

**Tech Stack:** Markdown、SVG、Zensical 0.1.4、uv、pytest。

## Global Constraints

- 保留 16 项离线测试基线和“真实模型未验证”的说明。
- 不修改 `src/` 或 `tests/`，不添加依赖，不执行 Git 写操作。
- 图片只表达当前实现，不使用外部图片服务或易过期的产品截图。
- 保持“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”的结构。
- 不开始第二章，不引入后续里程碑能力。

---

### Task 1: 制作第一章原创技术图

**Files:**
- Create: `book/assets/images/chapter-01/model-boundary.svg`
- Create: `book/assets/images/chapter-01/error-retry-flow.svg`
- Create: `book/assets/images/chapter-01/test-doubles.svg`

**Interfaces:**
- Consumes: `src/coding_agent/model.py` 中 `Model.complete(request)`、重试状态和错误分类。
- Produces: 第一章可通过 `../assets/images/chapter-01/<name>.svg` 引用的三张静态图。

- [x] **Step 1: 绘制模型边界图**

使用 1280×720 视图框，绘制 `Agent（后续章节） → Model Protocol → OpenAICompatibleModel → OpenAI-compatible API` 的主路径；在适配器边界两侧分别标注 `ModelRequest / ModelResponse` 和 `HTTP + JSON`，在测试一侧标注 `Fake Model` 实现同一 Protocol。统一使用中文无衬线字体、深蓝标题、青色模型边界、圆角卡片及带箭头连线。

- [x] **Step 2: 绘制错误分类与重试图**

使用 1280×860 视图框，以“请求完成或抛出 TransportError”为入口，分成网络错误、HTTP 200、429／指定 5xx、401／403／其他 4xx、其他状态五条路径；HTTP 200 再区分有效响应、空响应和格式错误。所有允许重试的路径汇入“预算未耗尽？”，是则进入“退避后重试”，否则进入对应的公开异常。标注 `_EmptyResponseError` 仅为内部控制流。

- [x] **Step 3: 绘制测试替身分工图**

使用 1280×720 视图框，左侧绘制“适配器测试 → OpenAICompatibleModel → MockTransport”，右侧绘制“Agent 测试（后续章节） → Fake Model”；明确 MockTransport 验证 HTTP／JSON／重试，Fake Model 编排 `ModelResponse | Exception`，二者之间不互相依赖。

- [x] **Step 4: 检查 SVG 资源**

Run: 检查三个文件均包含 `<svg`、`viewBox`、`<title>` 和 `<desc>`，且不包含脚本、外部 URL 或栅格图片引用。
Expected: 三张图均为独立、可离线显示的 SVG。

### Task 2: 将正文修订为技术书籍版式

**Files:**
- Modify: `book/foundations/01-first-model-call.md`
- Reference: `docs/superpowers/specs/2026-11-29-chapter-1-technical-book-style-design.md`

**Interfaces:**
- Consumes: Task 1 的三个相对图片路径。
- Produces: 含章首导览、三张图及图注、NOTE／TIP／WARNING／工程视角提示框的完整第一章。

- [x] **Step 1: 增加章首导览**

在标题后加入一段本章定位、一个“本章地图”NOTE 和一张阅读路线说明。地图列出“统一消息 → 模型接口 → HTTP 适配器 → 错误与重试 → 离线测试”，明确读者先建立边界再进入 Agent 循环。

- [x] **Step 2: 插入图片与图注**

在“供应商字典不是内部消息”后引用模型边界图；在“重试必须有预算”后引用错误重试图；在“MockTransport 与 Fake Model 的分工”后引用测试替身图。每图使用描述性中文替代文本，图下以斜体标注“图 1-1”至“图 1-3”及一句读图提示。

- [x] **Step 3: 增加分级提示框**

在 uv 依赖说明后加入 TIP，解释锁文件和离线开发；在真实模型实践前加入 WARNING，禁止提交密钥；在异常分类后加入工程视角，说明异常按调用者行动分类；在不可变消息后加入 NOTE，区分不可变对象与不可变历史；在 Fake Model 后加入 TIP，建议让脚本耗尽时立即失败。

- [x] **Step 4: 调整阅读节奏**

保留所有必要导入、代码和命令；把连续解释拆为短段落，使用加粗突出“稳定边界”“有限预算”“测试层级”等核心术语，不为追求版式删除失败路径或实验。

### Task 3: 验证书籍与代码基线

**Files:**
- Verify: `book/foundations/01-first-model-call.md`
- Verify: `site/assets/images/chapter-01/model-boundary.svg`
- Verify: `site/assets/images/chapter-01/error-retry-flow.svg`
- Verify: `site/assets/images/chapter-01/test-doubles.svg`

**Interfaces:**
- Consumes: Task 1 和 Task 2 的全部输出。
- Produces: 可构建的本地书籍及实际验证记录。

- [x] **Step 1: 运行第一章离线测试**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_smoke.py tests/unit/test_messages.py tests/unit/test_model.py -q`
Expected: `16 passed`。

- [x] **Step 2: 构建静态书籍**

Run: `uv run --no-sync zensical build`
Expected: `No issues found` 和 `Build finished`，退出码为 0。

- [x] **Step 3: 检查图片交付与文档完整性**

确认三个 SVG 已复制到 `site/assets/images/chapter-01/`，Markdown 引用路径与构建输出一致，代码块和 admonition 均闭合。真实模型 API 未执行，交付说明必须写“真实模型未验证”。
