# 手册检索与规程提炼（Manual Agent）

说明 `src/sub_agents/manual_agent/` 的文档切片入库规范、六阶段智能检索子图与引文防伪契约。

## 1. 六阶段检索与提炼链路

```text
rewrite（大模型查询拆解） → retrieve（Dense 召回 + 余弦拒答 + CrossEncoder 重排）
→ review（充分性审阅） → supplement（按需二次补查，上限 2 轮）
→ finalize（上下文组装） → synthesize（大模型结构化提炼与引文校验）
```

- **余弦拒答与重排解耦**：
  - 向量召回采用 L2 归一化 `BAAI/bge-small-zh-v1.5`，由平方欧氏距离精确换算余弦相似度（`cos = 1 - d / 2`），单查询最高余弦 `< 0.5` 触发低置信拒答并记入 `refused_queries`。
  - 重排采用 `CrossEncoder` 显式叠加 `Sigmoid` 归一化至 `[0, 1]`，仅负责候选排序与截断，不混用 `0.5` 余弦阈值。
- **引文归属校验**：`synthesize` 阶段由 `manual.yaml` 生成故障机理、规程要求与建议动作，每条要求与动作必须绑定本次真实召回的 `doc_id#chunk_id`，越界引用立即标记 `generation_status="FAILED"` 与 `degraded=True`。

## 2. 文档解析与入库契约

`doc_process.py` 按「加载 → 清洗 → 标题栈结构化 → 块类型分治切片」产出确定性 `doc_id` 与 `chunk_id`：

- **前置页过滤**：含显式标题的文档会自动丢弃首个标题之前无章节归属（`section_path=[]`）的前置噪声块，知识库 Markdown 首行须直接为 `#` 一级标题。
- **结构保护**：Markdown 管道表格（首行表头 + 次行 `| :--- |` 分隔）在 `1000` 字符内整表保留，超长分块自动重复表头；列表仅在列表项边界切分。

## 3. 构建与验证命令

```powershell
# 全量清空并重建 Chroma 集合（扫描 data/manuals 下全部文档，当前共 493 条片段）
.venv/Scripts/python.exe -m scripts.build_knowledge_base --source data/manuals --reset

# 验证检索与提炼契约
.venv/Scripts/python.exe -m pytest tests/test_rag_pipeline.py -q
```
