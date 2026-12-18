"""Optional CPU cross-encoder for the desktop evidence reader."""
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer


class CrossEncoder:
    def __init__(self, directory):
        directory = Path(directory)
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        pad = self.tokenizer.token_to_id("<pad>")
        if pad is None:
            pad = self.tokenizer.token_to_id("[PAD]")
        if pad is None:
            raise ValueError("本机精排词表缺少填充标记")
        self.tokenizer.enable_padding(pad_id=pad)
        self.tokenizer.enable_truncation(max_length=512)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        self.model = ort.InferenceSession(str(directory / "model.onnx"), options, providers=["CPUExecutionProvider"])
        self.inputs = [value.name for value in self.model.get_inputs()]

    def __call__(self, question, passages):
        scores = []
        for start in range(0, len(passages), 8):
            encoded = self.tokenizer.encode_batch([(question, text) for text in passages[start:start + 8]])
            arrays = {"input_ids": [row.ids for row in encoded], "attention_mask": [row.attention_mask for row in encoded],
                      "token_type_ids": [row.type_ids for row in encoded]}
            values, = self.model.run(None, {name: np.asarray(arrays[name], dtype=np.int64) for name in self.inputs})
            batch = values.reshape(-1)
            if len(batch) != len(encoded) or not np.isfinite(batch).all():
                raise ValueError("本机精排结果无效")
            scores.extend(batch.tolist())
        return scores
