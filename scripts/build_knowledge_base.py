"""复用组员的文档处理与 Chroma 建库实现，不清空已有集合。

python -m scripts.build_knowledge_base --source data/manuals/demo_rag_manual.md
"""

import argparse
import os
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[1]
    from dotenv import load_dotenv
    load_dotenv(root / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--embedding", default=os.getenv("EMBEDDING_MODEL_DIR", "BAAI/bge-small-zh-v1.5"))
    args = parser.parse_args()
    os.environ["EMBEDDING_MODEL_DIR"] = args.embedding
    os.environ.setdefault("HF_HOME", str(root / ".venv/cache/huggingface"))
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
    from src.sub_agents.manual_agent.knowledge_base import KnowledgeBase
    kb = KnowledgeBase()
    result = kb.build(args.source)
    print(result.model_dump_json(indent=2))
    print("collection_count:", kb.get_vector_store()._collection.count())


if __name__ == "__main__":
    main()
