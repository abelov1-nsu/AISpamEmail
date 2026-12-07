from __future__ import annotations
import argparse, json, random
from pathlib import Path
import numpy as np
import torch
from torch.utils.data import DataLoader
from sklearn.metrics import accuracy_score, precision_recall_fscore_support, roc_auc_score, confusion_matrix
from tqdm import tqdm

from emailnet import EmailNet, EmailDataset, collate_emails, build_vocab, save_vocab, FEATURE_NAMES
from data_utils import load_dataset, make_splits

def set_seed(seed):
    random.seed(seed); np.random.seed(seed); torch.manual_seed(seed)
    torch.set_num_threads(max(1, min(8, torch.get_num_threads())))

def metrics(y_true, probs):
    preds = (np.asarray(probs) >= 0.5).astype(int)
    p, r, f1, _ = precision_recall_fscore_support(y_true, preds, average="binary", zero_division=0)
    try: auc = roc_auc_score(y_true, probs)
    except ValueError: auc = float("nan")
    return {
        "accuracy": float(accuracy_score(y_true, preds)),
        "precision_ai": float(p), "recall_ai": float(r), "f1_ai": float(f1),
        "roc_auc": float(auc), "confusion_matrix": confusion_matrix(y_true, preds).tolist()
    }

def run_epoch(model, loader, optimizer, device, train):
    model.train(train)
    losses, ys, ps = [], [], []
    criterion = torch.nn.BCEWithLogitsLoss()
    context = torch.enable_grad() if train else torch.no_grad()
    with context:
        for x, lengths, features, y in tqdm(loader, leave=False):
            x, lengths = x.to(device), lengths.to(device)
            features, y = features.to(device), y.to(device)
            logits = model(x, lengths, features)
            loss = criterion(logits, y)
            if train:
                optimizer.zero_grad(set_to_none=True)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
            losses.append(loss.item())
            ys.extend(y.detach().cpu().numpy().tolist())
            ps.extend(torch.sigmoid(logits).detach().cpu().numpy().tolist())
    return float(np.mean(losses)), metrics(ys, ps)

def main():
    ap = argparse.ArgumentParser(description="Train CPU-first Russian email authorship classifier")
    ap.add_argument("--csv", required=True)
    ap.add_argument("--text-col")
    ap.add_argument("--label-col")
    ap.add_argument("--group-col", help="Column identifying source/conversation/template/generation batch")
    ap.add_argument("--ai-values", help="Comma-separated values treated as AI")
    ap.add_argument("--human-values", help="Comma-separated values treated as human")
    ap.add_argument("--output", default="runs/emailnet")
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--lr", type=float, default=0.001)
    ap.add_argument("--chunk-size", type=int, default=512)
    ap.add_argument("--overlap", type=int, default=64)
    ap.add_argument("--max-vocab", type=int, default=1200)
    ap.add_argument("--patience", type=int, default=4)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--workers", type=int, default=0)
    args = ap.parse_args()

    if args.chunk_size < 32 or args.overlap < 0 or args.overlap >= args.chunk_size:
        ap.error("Require chunk-size >= 32 and 0 <= overlap < chunk-size.")
    set_seed(args.seed)
    device = torch.device("cpu")
    texts, labels, groups, info = load_dataset(
        args.csv, args.text_col, args.label_col, args.group_col,
        args.ai_values, args.human_values
    )
    tr, va, te = make_splits(texts, labels, groups, args.seed)
    print("Dataset:", info)
    print(f"Split sizes: train={len(tr)}, validation={len(va)}, test={len(te)}")
    if min(len(tr), len(va), len(te)) == 0:
        raise ValueError("A split is empty. Add more data or remove group splitting.")
    vocab = build_vocab([texts[i] for i in tr], args.max_vocab)
    def loader(indices, shuffle):
        ds = EmailDataset([texts[i] for i in indices], [labels[i] for i in indices],
                          vocab, args.chunk_size, args.overlap)
        return DataLoader(ds, batch_size=args.batch_size, shuffle=shuffle,
                          num_workers=args.workers, collate_fn=collate_emails)
    train_loader, val_loader, test_loader = loader(tr, True), loader(va, False), loader(te, False)
    model = EmailNet(len(vocab)).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    out = Path(args.output); out.mkdir(parents=True, exist_ok=True)
    save_vocab(vocab, out / "vocab.json")
    config = {
        "chunk_size": args.chunk_size, "overlap": args.overlap, "max_vocab": args.max_vocab,
        "feature_names": FEATURE_NAMES, "seed": args.seed, "text_col": info["text_col"],
        "label_col": info["label_col"], "group_col": args.group_col
    }
    (out / "config.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    best_loss, stale = float("inf"), 0
    history = []
    for epoch in range(1, args.epochs + 1):
        train_loss, train_m = run_epoch(model, train_loader, optimizer, device, True)
        val_loss, val_m = run_epoch(model, val_loader, optimizer, device, False)
        row = {"epoch": epoch, "train_loss": train_loss, "validation_loss": val_loss,
               "train": train_m, "validation": val_m}
        history.append(row)
        print(f"Epoch {epoch:02d}: train_loss={train_loss:.4f} val_loss={val_loss:.4f} "
              f"val_acc={val_m['accuracy']:.3f} val_f1={val_m['f1_ai']:.3f} val_auc={val_m['roc_auc']:.3f}")
        if val_loss < best_loss:
            best_loss, stale = val_loss, 0
            torch.save({"model_state": model.state_dict(), "vocab_size": len(vocab)}, out / "best.pt")
        else:
            stale += 1
            if stale >= args.patience:
                print("Early stopping.")
                break
    checkpoint = torch.load(out / "best.pt", map_location="cpu", weights_only=False)
    model.load_state_dict(checkpoint["model_state"])
    test_loss, test_m = run_epoch(model, test_loader, optimizer, device, False)
    result = {"test_loss": test_loss, "test": test_m, "history": history, "dataset": info}
    (out / "metrics.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nHeld-out test metrics:")
    print(json.dumps(result["test"], ensure_ascii=False, indent=2))
    print(f"\nSaved model: {out / 'best.pt'}")

if __name__ == "__main__":
    main()
