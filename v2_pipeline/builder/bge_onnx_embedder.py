from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from .hash_utils import sha256_file

MAX_LENGTH = 512
VECTOR_DIM = 512
BATCH_SIZE = 4


def document_embedding_text(doc_title: str, article_label: str, article_text: str) -> str:
    return doc_title + "\n" + article_label + "\n" + article_text


class BgeOnnxEmbedder:
    def __init__(self, model_dir: Path, max_length: int = MAX_LENGTH, batch_size: int = BATCH_SIZE):
        self.model_dir = Path(model_dir)
        self.max_length = max_length
        self.batch_size = batch_size
        self.tokenizer = Tokenizer.from_file(str(self.model_dir / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=max_length)
        options = ort.SessionOptions()
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(
            str(self.model_dir / "onnx" / "model.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        self.onnx_sha256 = sha256_file(self.model_dir / "onnx" / "model.onnx")
        self.tokenizer_sha256 = sha256_file(self.model_dir / "tokenizer.json")

    def encode_documents(self, texts: list[str]) -> np.ndarray:
        encodings = self.tokenizer.encode_batch(texts)
        vectors = []
        for start in range(0, len(encodings), self.batch_size):
            batch = encodings[start:start + self.batch_size]
            width = max(len(item.ids) for item in batch)
            input_ids = np.zeros((len(batch), width), dtype=np.int64)
            attention = np.zeros((len(batch), width), dtype=np.int64)
            type_ids = np.zeros((len(batch), width), dtype=np.int64)
            for index, encoding in enumerate(batch):
                length = len(encoding.ids)
                input_ids[index, :length] = encoding.ids
                attention[index, :length] = encoding.attention_mask
                type_ids[index, :length] = encoding.type_ids
            hidden = self.session.run(None, {
                "input_ids": input_ids,
                "attention_mask": attention,
                "token_type_ids": type_ids,
            })[0]
            cls = hidden[:, 0, :].astype(np.float32)
            norms = np.linalg.norm(cls, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            vectors.append(cls / norms)
        return np.vstack(vectors).astype("<f4")

    def token_lengths(self, texts: list[str]) -> list[int]:
        return [len(item.ids) for item in self.tokenizer.encode_batch(texts)]


class DeterministicFixtureEmbedder:
    def __init__(self, dim: int = VECTOR_DIM):
        self.dim = dim

    def encode_documents(self, texts: list[str]) -> np.ndarray:
        rows = []
        for text in texts:
            seed = sum(ord(char) for char in text) % 1000003
            values = np.arange(1, self.dim + 1, dtype=np.float64)
            row = np.sin(values * (seed + 1) / 1000003.0)
            row = row / np.linalg.norm(row)
            rows.append(row.astype("<f4"))
        if not rows:
            return np.zeros((0, self.dim), dtype="<f4")
        return np.vstack(rows)