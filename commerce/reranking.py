"""Optional offline cross-encoder, with bounded inputs and fail-open retrieval."""

from pathlib import Path
from threading import Lock


class CrossEncoder:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.lock = Lock()
        self.session = None

    def rank(self, question, articles):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        with self.lock:
            if self.session is None:
                settings = ort.SessionOptions()
                settings.intra_op_num_threads = 2
                settings.inter_op_num_threads = 1
                tokenizer = Tokenizer.from_file(str(self.directory / "tokenizer.json"))
                tokenizer.enable_truncation(max_length=512)
                tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
                session = ort.InferenceSession(str(self.directory / "onnx/model_quantized.onnx"),
                                              sess_options=settings, providers=["CPUExecutionProvider"])
                self.tokenizer, self.session = tokenizer, session
            encoded = self.tokenizer.encode_batch([(question[:400], item.passage[:2400]) for item in articles])
            values = {"input_ids": [item.ids for item in encoded],
                      "attention_mask": [item.attention_mask for item in encoded],
                      "token_type_ids": [item.type_ids for item in encoded]}
            inputs = {item.name: np.asarray(values[item.name], dtype=np.int64)
                      for item in self.session.get_inputs()}
            scores = self.session.run(None, inputs)[0].reshape(-1)
            if len(scores) != len(articles) or not np.isfinite(scores).all():
                raise ValueError("精排模型输出无效")
            return sorted(zip(articles, map(float, scores)), key=lambda item: item[1], reverse=True)
