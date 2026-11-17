# Vision Agent：当前接口

核实日期：2026-11-17。专项管道已经接入主图节点；本次附热像图案例已真实验证视觉 API，并保存缺陷发现及限制项。

## 调用和分层

orchestrator.vision_node 先检查已有状态和图片，再延迟调用本模块 vision_nodes.vision_node。
它是普通节点/管道，不是 LangGraph 子图，输出只允许 {"vision": VisionState}。

| 文件 | 实际职责 |
|---|---|
| vision_nodes.py | 逐图分析、单图失败隔离、缺陷映射和汇总 |
| vision_pipeline.py | analyze_one：读取 → 格式 → OCR → OCR 质量 → 缩放 → 视觉模型 |
| vision_client.py | 读取 vision_agent.yaml，构造图文消息、结构化输出与重试 |
| vision_models.py | 内部 VisionImage / Observation，含观测、限制、数值置信度 |
| vision_compose.py | 失败占位、自然描述和限制项汇总 |
| image_io.py | 本地/HTTP 图片字节、格式、缩放与 data URL |
| ocr_runner.py / ocr_quality.py | Tesseract 可选 OCR 与文字有效性判断 |

context.image_refs 是 ImageRef 列表，含 image_id、uri、source、captured_at。
模型只读取设备号、告警和图像/OCR 上下文。图片字节和 base64 不进入 State。
OCR 在原图上执行，仅可信文本送入提示词；OCR 失败仍可走视觉模型，并记录未生效原因。

## 公共 State 映射

内部 observations 中只有 polarity=abnormal 的观测升级为 VisionFinding：
image_id 来自输入引用，location 来自 target，缺陷类型、严重度和可见证据保留。
数值置信度通过 confidence_from_score 转为 HIGH（>=0.8）、MEDIUM（>=0.5）、LOW（>0）、UNKNOWN。
不能把公共 confidence 当作原始浮点数。normal/unknown 观测留在 summary，不作为缺陷。

| 情况 | vision.status |
|---|---|
| 无图片 | NO_IMAGE |
| 全部图片分析失败 | FAILED |
| 至少一张成功且有异常观测 | DEFECT_FOUND |
| 至少一张成功且无异常观测 | NO_DEFECT |

部分图失败时整体可能仍成功，失败/限制信息位于 summary；failed_images 记录失败图片，汇聚节点维护 workflow.degraded_steps。
外层主节点对非 PENDING 状态直接复用。context.analysis_mode=offline 不调用视觉模型；有图时明确记录 FAILED 和失败图片清单。

## 验证范围

python -m scripts.run_vision_samples 是本地样例批跑入口，会调用真实模型；先核对图片存在和配置。
仓库当前没有旧文档提到的 test_vision_agent.py，因此不保留该测试或固定通过数量的承诺。
门禁单元测试使用构造视觉状态；真实视觉调用记录见 docs/rag_multimodal_report.md。

## 私有输入和逐图归档

主图先构造 VisionRequest / VisionAgentState，仅传图片引用、设备和告警；图片引用深拷贝。
每图的 VisionImage（包括 normal/unknown 观测和限制）均存为业务 artifact，artifact_ids 回写公共 VisionState。
这仍是普通函数流水线，不宣称具备逐图 checkpoint 恢复；当前继承持久化的子图为 Data 和 Manual。
