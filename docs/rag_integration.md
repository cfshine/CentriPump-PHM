# 组员 RAG 已接入主图

2026-11-17 更新。本次复用原有文档处理、KnowledgeBase、检索器、重写和审阅实现，
修复包内导入后通过 run_manual_pipeline 映射到公共 ManualState；未重写成另一套检索算法。

## 实际链路

```text
manual_node
  → run_manual_pipeline
    → manual_agent.run → 私有阶段子图（继承主图持久化）
      → 在线可选 rewrite_query
      → retrieve_multi：Dense 召回 → 余弦拒答闸门 → CrossEncoder 重排 → 去重
      → 在线按需审阅，至多补查一轮
    → Document/metadata 转 ManualEvidence
    → 在线规程结构化提炼 / 离线原文要求摘录
  → manual + workflow
```

manual_backend 默认 rag；只有明确 keyword 才使用演示 JSON。检索失败不回退硬编码规程。
Dense 分数和 rerank_score 分开保存；显式 Sigmoid 修复新版 CrossEncoder 返回 raw logit 的兼容性。
重排分不用于余弦拒答阈值。现有拒答规则在“每个查询最高余弦”层面判断，保留的其他片段可低于阈值。
没有 BM25；HYBRID/BM25 仅是兼容枚举，不代表此链路使用了这些算法。

## 依赖、模型与语料

本机使用 BAAI/bge-small-zh-v1.5 作为 embedding，
cross-encoder/mmarco-mMiniLMv2-L12-H384-v1 作为重排模型。
[重排模型来源与使用方式](https://huggingface.co/cross-encoder/mmarco-mMiniLMv2-L12-H384-v1)。
均可通过 .env 替换为组员交付的本地目录；改变 embedding 后应使用独立索引或重建对应集合。
模型缓存位于现有 .venv/cache/huggingface，Chroma 沿用组员目录；全部是本地计算。

依赖已补入 pyproject.toml / requirements.txt / uv.lock。
PDF/Excel 是额外格式依赖，可选 documents extra；本次只验证自制 Markdown 语料。

```powershell
.venv/Scripts/python.exe -m scripts.build_knowledge_base --source data/manuals/demo_rag_manual.md
.venv/Scripts/python.exe scripts/run_demo.py --rag --output docs/rag_local_report.md
.venv/Scripts/python.exe scripts/run_demo.py --online --rag --output docs/rag_diagnosis_report.md
```

建库默认增量 upsert，不清空已有集合；本次一份自制手册形成 4 个片段。
此资料已随源码提供，明确不是正式厂家手册。生产语料和模型质量仍需领域人员验收。

## State 映射与降级

| 输入 | 公共 State |
|---|---|
| Document.page_content | quote（最多1200字符） |
| doc_id / chunk_id / section_path / source / page/sheet | 真实身份、section、locator；缺身份报错，不伪造页码 |
| retrieval_score / rerank_score | score（余弦）、rerank_score（Sigmoid）；channel=DENSE |
| rewrite / refused_queries / retrieval_rounds / reranked / review | 子问题、拒答、轮次、重排、审阅、degraded |
| 检索异常 / 没有相关片段 | FAILED / NO_HIT，保存 error |
| 生成结果 | mechanism、requirements、actions；引用必须对应召回片段 |
| 提炼异常 | 保留召回证据，generation_status=FAILED，动作留空，workflow 标记降级 |

offline 显式设置 use_rewrite=False/use_review=False，仍调用组员的 retrieve_multi 和重排。
只把含操作语义的完整原句转为 requirements，不生成新的维修动作；门禁仍可给出规则保护动作。
online 调 DeepSeek 完成查询重写、按需审阅和机理/规程/动作提炼。

## 已完成的验证

- 项目包路径导入成功，真实建库成功。
- 本地主图真实召回和重排成功，证据身份、定位、两类分数已进入报告。
- 接口测试覆盖无命中、检索失败、虚构引用、提炼失败、离线不调用语言模型及 Sigmoid 分数约定。
- 受控在线全主图测试通过：真实图/CSV/State，模型和检索服务使用可控结果验证连接。
- 官方接口恢复后，无图和附热像图的全在线主图均真实验收成功；报告见 docs/rag_diagnosis_report.md 和 docs/rag_multimodal_report.md。

下一步可换入组员正式语料/模型，评估检索覆盖、故障识别和拒答质量；自制演示不代替领域质量验收。

## 子图恢复与归档

执行被拆为 rewrite → retrieve → review → supplement → finalize → synthesize，所有阶段均有 checkpoint 边界。
内部只保存请求、重写/审阅结果和检索 artifact 引用；完整片段在 diagnosis_artifacts 中。
生成回调通过 Runtime context 传递，不写入 checkpoint。恢复时已完成的重写、检索和补查不重复执行，
仅未完成阶段重入；相关测试与操作见 [State 流转约定](state_flow.md)。
