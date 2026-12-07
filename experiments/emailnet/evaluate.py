from __future__ import annotations
import argparse, json
import numpy as np
import torch
from torch.utils.data import DataLoader
from sklearn.metrics import accuracy_score, precision_recall_fscore_support, roc_auc_score, confusion_matrix
from emailnet import EmailNet, EmailDataset, collate_emails, load_vocab
from data_utils import load_dataset

def main():
    ap = argparse.ArgumentParser(description="Evaluate a saved model on a separate CSV")
    ap.add_argument("--model", required=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--text-col")
    ap.add_argument("--label-col")
    ap.add_argument("--ai-values")
    ap.add_argument("--human-values")
    ap.add_argument("--batch-size", type=int, default=8)
    args = ap.parse_args()
    model_path = __import__("pathlib").Path(args.model)
    config = json.loads((model_path.parent / "config.json").read_text(encoding="utf-8"))
    vocab = load_vocab(model_path.parent / "vocab.json")
    texts, labels, _, info = load_dataset(args.csv, args.text_col or config["text_col"],
        args.label_col or config["label_col"], None, args.ai_values, args.human_values)
    ds = EmailDataset(texts, labels, vocab, config["chunk_size"], config["overlap"])
    loader = DataLoader(ds, batch_size=args.batch_size, shuffle=False, collate_fn=collate_emails)
    ckpt = torch.load(model_path, map_location="cpu", weights_only=False)
    model = EmailNet(ckpt["vocab_size"]); model.load_state_dict(ckpt["model_state"]); model.eval()
    ys, ps = [], []
    with torch.no_grad():
        for x, lengths, features, y in loader:
            probs = torch.sigmoid(model(x, lengths, features))
            ys.extend(y.numpy().tolist()); ps.extend(probs.numpy().tolist())
    pred = (np.asarray(ps) >= 0.5).astype(int)
    p, r, f1, _ = precision_recall_fscore_support(ys, pred, average="binary", zero_division=0)
    try: auc = roc_auc_score(ys, ps)
    except ValueError: auc = float("nan")
    result = {
        "dataset": info, "accuracy": float(accuracy_score(ys, pred)),
        "precision_ai": float(p), "recall_ai": float(r), "f1_ai": float(f1),
        "roc_auc": float(auc), "confusion_matrix": confusion_matrix(ys, pred).tolist(),
        "examples": len(ys)
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
