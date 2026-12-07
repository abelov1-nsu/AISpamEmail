from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Iterable

import numpy as np
import torch
from torch import nn
from torch.utils.data import Dataset

PAD = 0
UNK = 1

def build_vocab(texts: Iterable[str], max_vocab: int = 1200) -> dict[str, int]:
    counts = Counter()
    for text in texts:
        counts.update(str(text))
    # Deterministic ordering: frequency first, then codepoint.
    chars = sorted(counts.items(), key=lambda item: (-item[1], ord(item[0])))
    chars = [ch for ch, _ in chars[:max(0, max_vocab - 2)]]
    return {"<PAD>": PAD, "<UNK>": UNK, **{ch: i + 2 for i, ch in enumerate(chars)}}

def encode_chunks(text: str, vocab: dict[str, int], chunk_size: int, overlap: int) -> list[list[int]]:
    text = str(text)
    if not text:
        return [[UNK]]
    step = max(1, chunk_size - overlap)
    chunks = []
    for start in range(0, len(text), step):
        piece = text[start:start + chunk_size]
        if not piece:
            break
        chunks.append([vocab.get(ch, UNK) for ch in piece])
        if start + chunk_size >= len(text):
            break
    return chunks or [[UNK]]

FEATURE_NAMES = [
    "log_chars", "log_words", "log_sentences", "log_paragraphs",
    "mean_word_len", "std_word_len", "mean_sentence_chars", "std_sentence_chars",
    "mean_sentence_words", "std_sentence_words", "punctuation_per_char",
    "comma_per_char", "period_per_char", "question_per_char", "exclamation_per_char",
    "colon_semicolon_per_char", "digit_per_char", "uppercase_per_char",
    "whitespace_per_char", "newline_per_char", "double_space_per_char",
    "space_after_punctuation_ratio", "cyrillic_per_letter", "latin_per_letter",
    "parentheses_per_char", "dash_per_char",
]

def statistical_features(text: str) -> np.ndarray:
    s = str(text)
    n = max(1, len(s))
    words = re.findall(r"\b[\w'-]+\b", s, flags=re.UNICODE)
    word_lens = np.asarray([len(w) for w in words], dtype=np.float32)
    # Split on sentence-ending punctuation; retain a useful fallback for fragments.
    sentence_parts = [p.strip() for p in re.split(r"[.!?…]+", s) if p.strip()]
    if not sentence_parts and s.strip():
        sentence_parts = [s.strip()]
    sent_chars = np.asarray([len(p) for p in sentence_parts], dtype=np.float32)
    sent_words = np.asarray([len(re.findall(r"\b[\w'-]+\b", p, flags=re.UNICODE)) for p in sentence_parts], dtype=np.float32)
    letters = [c for c in s if c.isalpha()]
    letter_n = max(1, len(letters))
    punct = sum(unicodedata.category(c).startswith("P") for c in s)
    after_punct = sum(1 for i, c in enumerate(s[:-1]) if c in ".,;:!?" and s[i+1].isspace())
    punct_with_next = sum(1 for i, c in enumerate(s[:-1]) if c in ".,;:!?" )
    vals = [
        math.log1p(len(s)), math.log1p(len(words)), math.log1p(len(sentence_parts)),
        math.log1p(len([p for p in s.splitlines() if p.strip()])),
        float(word_lens.mean()) if len(word_lens) else 0.0,
        float(word_lens.std()) if len(word_lens) else 0.0,
        float(sent_chars.mean()) if len(sent_chars) else 0.0,
        float(sent_chars.std()) if len(sent_chars) else 0.0,
        float(sent_words.mean()) if len(sent_words) else 0.0,
        float(sent_words.std()) if len(sent_words) else 0.0,
        punct / n, s.count(",") / n, s.count(".") / n, s.count("?") / n, s.count("!") / n,
        (s.count(":") + s.count(";")) / n, sum(c.isdigit() for c in s) / n,
        sum(c.isupper() for c in s) / n, sum(c.isspace() for c in s) / n,
        s.count("\n") / n, s.count("  ") / n,
        after_punct / max(1, punct_with_next),
        sum("CYRILLIC" in unicodedata.name(c, "") for c in letters) / letter_n,
        sum("LATIN" in unicodedata.name(c, "") for c in letters) / letter_n,
        (s.count("(") + s.count(")")) / n,
        (s.count("—") + s.count("–") + s.count("-")) / n,
    ]
    return np.asarray(vals, dtype=np.float32)

class EmailDataset(Dataset):
    def __init__(self, texts, labels, vocab, chunk_size=512, overlap=64):
        self.texts = [str(x) for x in texts]
        self.labels = np.asarray(labels, dtype=np.float32)
        self.vocab = vocab
        self.chunk_size = int(chunk_size)
        self.overlap = int(overlap)

    def __len__(self):
        return len(self.texts)

    def __getitem__(self, idx):
        text = self.texts[idx]
        return {
            "chunks": encode_chunks(text, self.vocab, self.chunk_size, self.overlap),
            "features": statistical_features(text),
            "label": float(self.labels[idx]),
        }

def collate_emails(batch):
    batch_size = len(batch)
    max_chunks = max(len(item["chunks"]) for item in batch)
    chunk_len = max(len(chunk) for item in batch for chunk in item["chunks"])
    x = torch.full((batch_size, max_chunks, chunk_len), PAD, dtype=torch.long)
    lengths = torch.zeros(batch_size, dtype=torch.long)
    feats = torch.zeros((batch_size, len(FEATURE_NAMES)), dtype=torch.float32)
    labels = torch.zeros(batch_size, dtype=torch.float32)
    for i, item in enumerate(batch):
        lengths[i] = len(item["chunks"])
        feats[i] = torch.from_numpy(item["features"])
        labels[i] = item["label"]
        for j, chunk in enumerate(item["chunks"]):
            x[i, j, :len(chunk)] = torch.tensor(chunk, dtype=torch.long)
    return x, lengths, feats, labels

class EmailNet(nn.Module):
    def __init__(self, vocab_size: int, feature_count=len(FEATURE_NAMES),
                 embedding_dim=32, chunk_hidden=48, doc_hidden=64, dropout=0.25):
        super().__init__()
        self.embedding = nn.Embedding(vocab_size, embedding_dim, padding_idx=PAD)
        self.conv = nn.Conv1d(embedding_dim, 64, kernel_size=5, padding=2)
        self.chunk_gru = nn.GRU(64, chunk_hidden, batch_first=True, bidirectional=True)
        self.chunk_projection = nn.Sequential(
            nn.Linear(chunk_hidden * 2, 96), nn.ReLU(), nn.Dropout(dropout)
        )
        self.doc_gru = nn.GRU(96, doc_hidden, batch_first=True)
        self.feature_net = nn.Sequential(
            nn.Linear(feature_count, 48), nn.ReLU(), nn.Dropout(dropout),
            nn.Linear(48, 32), nn.ReLU()
        )
        self.classifier = nn.Sequential(
            nn.Linear(doc_hidden + 32, 64), nn.ReLU(),
            nn.Dropout(dropout), nn.Linear(64, 1)
        )

    def forward(self, x, chunk_lengths, features):
        # x: [batch, max_chunks, chars]. All real chunks are encoded; padding chunks are skipped.
        bsz, max_chunks, char_len = x.shape
        valid = torch.arange(max_chunks, device=x.device)[None, :] < chunk_lengths[:, None]
        flat = x[valid]  # [number_of_real_chunks, chars]
        emb = self.embedding(flat).transpose(1, 2)
        conv = torch.relu(self.conv(emb)).transpose(1, 2)
        _, hidden = self.chunk_gru(conv)
        chunk_vec = torch.cat([hidden[-2], hidden[-1]], dim=1)
        chunk_vec = self.chunk_projection(chunk_vec)

        doc_chunks = x.new_zeros((bsz, max_chunks, 96), dtype=torch.float32)
        doc_chunks[valid] = chunk_vec
        packed = nn.utils.rnn.pack_padded_sequence(
            doc_chunks, chunk_lengths.cpu(), batch_first=True, enforce_sorted=False
        )
        _, doc_hidden = self.doc_gru(packed)
        doc_vec = doc_hidden[-1]
        feat_vec = self.feature_net(features)
        return self.classifier(torch.cat([doc_vec, feat_vec], dim=1)).squeeze(1)

def save_vocab(vocab, path):
    Path(path).write_text(json.dumps(vocab, ensure_ascii=False), encoding="utf-8")

def load_vocab(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))
