# Vision Agent 子模块规范

负责现场设备图片的逐图读取、可选 Tesseract OCR 体检、视觉大模型结构化缺陷识别与单图故障隔离。

## 1. 模块分层与调用链

`orchestrator.vision_node → vision_nodes.vision_node(VisionAgentState) → 逐图 analyze_one → {"vision": VisionState}`

| 文件 | 职责 |
| :--- | :--- |
| `vision_nodes.py` | 逐图调度、单图异常隔离、逐图观测归档与公共 `VisionState` 映射 |
| `vision_pipeline.py` | 单图处理流水线：字节读取 → 格式校验 → 原图 OCR 与可信度评估 → 缩放 → 视觉模型 |
| `vision_client.py` | 加载 `vision_agent.yaml` 执行多模态结构化输出与重试 |
| `vision_models.py` | 内部 `VisionImage` 与 `Observation` 数据结构 |
| `vision_compose.py` | 组装带 `[图N]` 锚点的自然语言描述与未核验限制项汇总 |
| `image_io.py` | 本地/HTTP 图像读取、尺寸约束与 Base64 Data URL 编码 |
| `ocr_runner.py` / `ocr_quality.py` | 可选 Tesseract 文字提取与铭牌/表计有效文本判别 |

## 2. 状态映射与隔离边界

- **四态输出**：无图返回 `NO_IMAGE`；全部图片解析或模型调用失败返回 `FAILED`；至少一张成功且检出异常观测返回 `DEFECT_FOUND`，否则返回 `NO_DEFECT`。
- **置信度离散化**：内部浮点分经 `confidence_from_score` 映射为 `HIGH` (`>= 0.8`)、`MEDIUM` (`>= 0.5`)、`LOW` (`> 0`)、`UNKNOWN`；仅 `polarity="abnormal"` 且具备完整三要素（类型、严重度、可见依据）的观测升格为 `VisionFinding`。
- **隐私与体积边界**：原始图像字节不进入 State 或 Checkpoint，每张图片的完整 `VisionImage` 独立存入 `diagnosis_artifacts`。

真实样例批跑入口：`.venv/Scripts/python.exe -m scripts.run_vision_samples --dir data/sample_inputs/vision`。
