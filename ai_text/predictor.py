from __future__ import annotations
import json
from pathlib import Path
from typing import Any

import torch
from .emailnet import EmailNet, encode_chunks, statistical_features, load_vocab


class EmailNetPredictor:
    """Локальный классификатор AI/human для полного текста письма."""

    def __init__(self, model_dir: str | Path, device: str = "cpu"):
        model_dir = Path(model_dir)
        self.config = json.loads((model_dir / "config.json").read_text(encoding="utf-8"))
        self.vocab = load_vocab(model_dir / "vocab.json")
        ckpt = torch.load(model_dir / "best.pt", map_location=device, weights_only==False)
        self.model = EmailNet(ckpt["vocab_size"])
        self.model.load_state_dict(ckpt["model_state"])
        self.model.to(device)
        self.model.eval()
        self.device = device
        self.chunk_size = int(self.config["chunk_size"])
        self.overlap = int(self.config["overlap"])

    @torch.no_grad()
    def predict(self, text: str) -> dict[str, Any]:
        text = str(text or "")
        chunks = encode_chunks(text, self.vocab, self.chunk_size, self.overlap)
        max_len = max((len(c) for c in chunks), default=1)
        x = torch.zeros((1, len(chunks), max_len), dtype=torch.long, device=self.device)
        for i, c in enumerate(chunks):
            x[0, i, :len(c)] = torch.tensor(c, dtype=torch.long, device=self.device)
        lengths = torch.tensor([len(chunks)], dtype=torch.long, device=self.device)
        features = torch.tensor(
            statistical_features(text), dtype=torch.float32, device=self.device
        ).unsqueeze(0)
        prob = float(torch.sigmoid(self.model(x, lengths, features)).item())
        return {
            "probability_ai": prob,
            "label": "ai" if prob >= 0.5 else "human",
            "chunks": len(chunks),
            "characters": len(text),
        }