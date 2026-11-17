# 组员 RAG：已有实现、运行前提和主图接入缺口

核实日期：2026-11-17。Git 记录中 `7f93f33` 添加查询重写与检索 Agent，PR #8 已合入。
代码已存在，但当前主图未调用；本机尚未验证完整检索运行。

## 1. 已有实现

| 文件 | 入口 / 契约 | 实际职责 |
|---|---|---|
| doc_process.py | load_documents / clean_documents / structure_documents / split_documents | 文档加载、清洗、结构化和切片；DocRecord → Chunk；部分格式依赖额外 loader |
| knowledge_base.py | KnowledgeBase.build / vectorize_documents / retrieve / rerank | HuggingFace embedding、Chroma 存储、按 chunk_id upsert、余弦分换算、CrossEncoder 重排 |
| query_rewrite.py | rewrite_query → QueryRewriteResult | LLM 重写为子问题，失败保留原问题并标记 degraded；默认最多 4 条子问题 |
| retriever.py | retrieve_multi → MultiRetrievalResult | 每问题向量召回与可选重排、低置信拒答、跨问题去重和出处格式化 |
| manual_review.py | assess_retrieval / review_retrieval | 规则初筛，必要时请求 LLM 判断覆盖是否充分、建议新查询 |
| manual_agent.py | run(query, history=None, max_sub_questions=4, top_k=3, use_review=True) → AgentResult | 至多两轮检索的确定性编排，不负责生成维修答案 |
| manual_llm.py | get_llm / get_rewriter / get_reviewer | 模型客户端、Prompt 和结构化输出契约 |
| __init__.py | retrieve_local_manual(state) → ManualState | 后加的演示 JSON 关键词通道，与组员上述向量链独立 |

现有组员实现是 Dense 向量召回 + 可选 CrossEncoder 重排。未找到 BM25 或稀疏召回实现。
State 枚举允许 BM25/HYBRID，不等于这些算法已经实现。

`KnowledgeBase.build(path, reset=False)` 串起加载到向量化；默认分块大小 500、重叠 80。
reset=True 清空 collection 再写入，是重建操作，不应作为日常增量接入默认值。
向量库不存在时 get_vector_store 会创建空集合，不自动读取手册建库。

## 2. 调用与返回值

```text
run(query)
  → rewrite_query
  → retrieve_multi(子问题)
      → 每问题 Dense 召回 → 余弦分拒答闸门 → 可选重排 → 去重
  → assess_retrieval
      → 必要时 review_retrieval
          → 不足且有新查询，至多补查一轮并合并
  → AgentResult
```

- 重写失败会退回原问题，不等于检索整体失败。
- 默认低置信阈值 0.5；重排分不与余弦阈值混用。
- 重排不可用时警告并退回向量序；不是关键词检索。
- 空结果、全部/多数查询被拒答、余弦灰区可触发检索审阅。
- 检索异常被 run 转为 AgentResult.error 和可读 context；补查失败保留第一轮。
- “不抛异常”的承诺适用于函数处理到的调用异常，不覆盖模块导入阶段错误。

`AgentResult` 包含 query、rewrite、retrieval、review、retrieval_rounds、context、error、elapsed_ms。
`documents` 是 retrieval.documents 的便利属性；degraded 表示重写降级，不覆盖全部降级场景。
`MultiRetrievalResult` 保存 queries、documents、reports、refused_queries、hit_by、reranked、
rerank_reports、elapsed_ms。每条 Document 使用 page_content 和 metadata 保存正文与出处。
常见 metadata 包括 source、doc_id、chunk_id、section_path、page/sheet 等 locator，
以及 retrieval_score、retrieval_rank、可选 rerank_score。不能假设每个格式都有页码。

## 3. 本机验证到的阻塞

| 检查 | 当前结果 |
|---|---|
| 从项目根 import src.sub_agents.manual_agent.manual_agent | ModuleNotFoundError: manual_llm |
| 原因 | 包内仍使用 from manual_llm / retriever / knowledge_base 等顶层导入，按脚本目录运行与按项目包导入的语义不同 |
| langchain_chroma | 当前解释器未安装 |
| langchain_huggingface / sentence_transformers / torch | 当前解释器可发现；不代表模型已下载或可以推理 |
| EMBEDDING_MODEL_DIR / RERANKER_MODEL_DIR | 未配置 |
| manual_agent/chroma_db | 不存在 |
| pypdf / openpyxl | 当前解释器未发现；PDF/Excel 的 loader 依赖仍需逐格式核验 |
| DeepSeek | 时序描述在线调用已成功；没有据此验证 RAG 的重写/审阅调用 |

requirements.txt 主要覆盖数据/视觉链，没有完整声明组员 RAG 的额外依赖。
配置 DeepSeek 密钥只解决语言模型凭据，不会生成 embedding 模型、重排模型或已入库的手册。

## 4. 接入主图前需明确的映射

当前 `manual_node`：manual_uri 非空调用关键词检索；否则走硬编码规程。
从未调用组员的 run。要接入，需要决定以下契约，不应只替换一行函数调用：

| RAG 返回 | ManualState / 下游需求 | 待完成适配 |
|---|---|---|
| Document.page_content | evidences[].quote | 限定摘录长度并保留真实原文 |
| doc_id / chunk_id / section_path / locator | ManualEvidence 的身份和定位 | 统一不同格式 locator；缺页码不能伪造来源 |
| retrieval_score / rerank_score | score / channel | channel 使用真实 Dense 来源；明确 score 的量纲，必要时扩展字段 |
| error / refused_queries / 空 documents | FAILED / NO_HIT 与原因 | 当前 ManualState 缺错误原因及拒答字段；需要显式设计 |
| rewrite.degraded / reranked / review / retrieval_rounds | workflow 和报告 | 当前 State 没有这些专用字段或更新权限 |
| 检索片段 | mechanism / requirements / actions | 组员 Agent 不生成这些内容，需新增有出处约束的生成/提炼步骤 |

reasoner 和 safety_guard 也需读取适配后的充分性、失败和降级信息。
没有命中或检索失败时，不能自动转回硬编码规程并标记“RAG 成功”。
当前 reporter 构造页码文字和有限证据类别，正式接入时也需支持真实 locator。

## 5. 建议讨论的实施顺序

1. 修正包导入，补齐 RAG 依赖声明和配置说明，用小型正式/演示资料独立建库并验证召回。
2. 与组员确认 embedding、reranker、手册和测试资源的交付方式，复用已有模型和索引。
3. 确定上述 State 映射、失败/拒答语义和生成步骤，再接入 manual_node。
4. 验收真实语义召回、来源、重排/审阅状态，以及空库、无命中、故障三条错误路径。
5. 在 SQLite + DeepSeek 主流程重跑同一案例，报告明确记录使用向量 RAG 还是演示通道。

本次仅完成核实和文档，没有下载模型、重建知识库或改动组员算法，也没有宣称 RAG 已在线验收。
