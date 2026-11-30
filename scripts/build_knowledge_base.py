"""构建或全量重建 Chroma 向量知识库。

用法：
    .venv/Scripts/python.exe -m scripts.build_knowledge_base --source data/manuals --reset
"""

import argparse
import os
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[1]
    from dotenv import load_dotenv

    load_dotenv(root / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="手册目录或单文件路径")
    parser.add_argument("--embedding", default=os.getenv("EMBEDDING_MODEL_DIR", "BAAI/bge-small-zh-v1.5"))
    parser.add_argument("--reset", action="store_true", help="写入前清空 Chroma 集合并全量重建")
    args = parser.parse_args()

    os.environ["EMBEDDING_MODEL_DIR"] = args.embedding
    os.environ.setdefault("HF_HOME", str(root / ".venv/cache/huggingface"))
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
    if (root / ".venv/cache/huggingface/hub").exists():
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

    from src.sub_agents.manual_agent.knowledge_base import KnowledgeBase

    kb = KnowledgeBase()
    result = kb.build(args.source, reset=args.reset)
    print(result.model_dump_json(indent=2))
    print("collection_count:", kb.get_vector_store()._collection.count())


if __name__ == "__main__":
    main()
