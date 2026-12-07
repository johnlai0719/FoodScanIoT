import os
import sys
from pathlib import Path

ROOT = Path(os.getenv("FOODSCAN_RAG_DATA_DIR") or Path(__file__).resolve().parent).resolve()
if (ROOT / ".deps").exists():
    sys.path.insert(0, str(ROOT / ".deps"))

from fastembed import TextEmbedding
from fastembed.common.model_description import ModelSource, PoolingType

MODEL = "intfloat/multilingual-e5-small"

def load_embedding(offline=True):
    if MODEL not in {row["model"] for row in TextEmbedding.list_supported_models()}:
        TextEmbedding.add_custom_model(
            model=MODEL, pooling=PoolingType.MEAN, normalization=True,
            sources=ModelSource(hf=MODEL), dim=384, model_file="onnx/model.onnx",
        )
    return TextEmbedding(model_name=MODEL, cache_dir=str(ROOT / "model_cache"),
                         threads=6, local_files_only=offline)
