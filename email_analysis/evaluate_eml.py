"""CLI: метрики AUC-ROC и IoU для пакетного анализа .eml.

Запуск из корня репозитория (после python main.py --dataset samples --output analysis_results):

    python tools/evaluate_eml.py \
        --dataset samples \
        --results analysis_results \
        --labels labels.json \
        --output metrics.json

Формат labels.json (email_id = имя файла .eml):

    {
      "spam1.eml":      {"label": "spam"},
      "legit1.eml":     {"label": "legitimate"},
      "ai_letter.eml":  {"label": "ai_assisted",
                         "ai_spans": [[120, 540], [900, 1100]]},
      "ai_letter2.eml": {"label": "partially_ai",
                         "ai_segment_types": ["greeting", "body"]}
    }

Метка label нужна для AUC-ROC; ai_spans / ai_segment_types — для IoU.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from email_analysis.metrics import evaluate_segmentation, roc_auc_report  # noqa: E402


def load_reports(results_dir: Path) -> list[dict]:
    reports = []
    for path in sorted(results_dir.glob("*.json")):
        if path.name == "summary.json":
            continue
        try:
            reports.append(json.loads(path.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            print(f"WARN: пропускаю битый JSON {path.name}", file=sys.stderr)
    return reports


def load_texts(dataset_dir: Path) -> dict[str, str]:
    """Достаёт чистый текст каждого .eml — нужен как основа для char-масок IoU."""
    from email_analysis.application import EmailParser

    parser = EmailParser()
    texts = {}
    for path in sorted(dataset_dir.rglob("*.eml")):
        try:
            email = parser.parse_file(path)
            texts[path.name] = email.get("text", "")
        except Exception as exc:
            print(f"WARN: не смог распарсить {path.name}: {exc}", file=sys.stderr)
    return texts


def main() -> int:
    ap = argparse.ArgumentParser(description="AUC-ROC и IoU для .eml-анализа")
    ap.add_argument("--dataset", type=Path, required=True, help="Каталог с .eml")
    ap.add_argument("--results", type=Path, required=True, help="Каталог с JSON-отчётами analyze_dataset()")
    ap.add_argument("--labels", type=Path, required=True, help="labels.json с ground truth")
    ap.add_argument("--output", type=Path, default=None, help="Куда сохранить metrics.json (по умолчанию — печать)")
    args = ap.parse_args()

    labels = json.loads(args.labels.read_text(encoding="utf-8"))
    results = load_reports(args.results)
    texts = load_texts(args.dataset)

    auc = roc_auc_report(results, labels)
    seg = evaluate_segmentation(results, labels, texts)

    metrics = {"auc_roc": auc, "segmentation_iou": seg}

    print("=== ROC-AUC ===")
    for task, info in auc["tasks"].items():
        if info.get("n"):
            print(f"  {task:10s} AUC={info['auc']:.3f}  (n={info['n']}, pos={info['positives']})")
    if "best_threshold_ai" in auc:
        bt = auc["best_threshold_ai"]
        print(f"  оптимальный порог ai_assisted_score по Youden J: {bt['threshold']:.3f}")

    print("=== IoU сегментации AI-текста ===")
    if seg["n_with_spans"]:
        print(f"  писем с разметкой: {seg['n_with_spans']}")
        print(f"  mean IoU (macro): {seg['mean_iou']:.3f}")
        print(f"  micro IoU:        {seg['micro_iou']:.3f}")
    else:
        print("  нет писем с ai_spans / ai_segment_types в labels.json — IoU не посчитан")

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nСохранено: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
