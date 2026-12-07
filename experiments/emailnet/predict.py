from __future__ import annotations
import argparse, json
from pathlib import Path
import torch
from emailnet import EmailNet, encode_chunks, statistical_features, load_vocab

def main():
    ap = argparse.ArgumentParser(description="Classify one complete email")
    ap.add_argument("--model", required=True)
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--text")
    group.add_argument("--text-file")
    args = ap.parse_args()
    model_path = Path(args.model)
    config_path = model_path.parent / "config.json"
    vocab_path = model_path.parent / "vocab.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    vocab = load_vocab(vocab_path)
    text = args.text if args.text is not None else Path(args.text_file).read_text(encoding="utf-8")
    chunks = encode_chunks(text, vocab, config["chunk_size"], config["overlap"])
    max_len = max(len(c) for c in chunks)
    x = torch.zeros((1, len(chunks), max_len), dtype=torch.long)
    for i, c in enumerate(chunks):
        x[0, i, :len(c)] = torch.tensor(c, dtype=torch.long)
    lengths = torch.tensor([len(chunks)], dtype=torch.long)
    features = torch.tensor(statistical_features(text), dtype=torch.float32).unsqueeze(0)
    checkpoint = torch.load(model_path, map_location="cpu", weights_only=False)
    model = EmailNet(checkpoint["vocab_size"])
    model.load_state_dict(checkpoint["model_state"])
    model.eval()
    torch.set_num_threads(max(1, min(8, torch.get_num_threads())))
    with torch.no_grad():
        probability = torch.sigmoid(model(x, lengths, features)).item()
    verdict = "AI-written" if probability >= 0.5 else "human-written"
    print(json.dumps({
        "verdict": verdict,
        "probability_ai": round(probability, 4),
        "characters": len(text),
        "chunks_processed": len(chunks),
        "note": "Probability is not proof of authorship; interpret cautiously for short emails."
    }, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
