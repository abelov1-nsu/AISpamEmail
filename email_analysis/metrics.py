"""Метрики качества для пакетного анализа .eml.

Два блока:

1. ROC-AUC — для score-функций письма (spam / phishing / ai_assisted)
   и для уверенности LLM-judge. Нужен каталог с разметкой ground truth.

2. IoU (Intersection over Union) — для оценки сегментации AI-текста:
   сравнивает сегменты, помеченные LLM-judge как подозрительные,
   с размеченными вручную интервалами (ground truth spans) в тексте письма.

Использование извне:
    from email_analysis.metrics import roc_auc_report, evaluate_segmentation
"""

from __future__ import annotations

from typing import Any, Optional

import numpy as np
from sklearn.metrics import roc_auc_score, roc_curve

# Метки датасета. В проекте встречаются два варианта нейминга:
#   build_dataset.py:  human_spam / ai_spam / partially_ai / legit
#   application.py:    spam / phishing / legitimate / ai_assisted
# Наборы "позитивных" меток для каждой задачи принимают оба варианта.
SPAM_LABELS = {"spam", "human_spam"}
PHISHING_LABELS = {"phishing"}
AI_LABELS = {"ai_assisted", "ai_spam", "partially_ai", "ai"}


# ============================================================
# ROC-AUC
# ============================================================

def safe_auc(y_true: list[int], y_score: list[float]) -> float:
    """roc_auc_score, который не падает, если один класс отсутствует."""
    y_true = np.asarray(y_true, dtype=int)
    if len(np.unique(y_true)) < 2:
        return float("nan")
    return float(roc_auc_score(y_true, y_score))


def roc_auc_report(
    results: list[dict[str, Any]],
    labels: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Считает ROC-AUC по списку отчётов analyze_dataset().

    results — список dict (asdict(AnalysisResult)) из analysis_results/*.json
    labels  — {email_id: {"label": "human_spam"|"ai_spam"|"partially_ai"|"legit"
                          или "spam"|"phishing"|"legitimate"|"ai_assisted", ...}}

    Возвращает dict вида:
        {
          "samples": N,
          "tasks": {
            "spam":      {"auc": 0.92, "positives": 10, "negatives": 40},
            "phishing":  {...},
            "ai":        {...},
            "ai_judge":  {...}   # по ai_judge.confidence, если LLM-слой был включён
          }
        }
    """
    # (имя задачи, score-функция, множество меток ground truth = "позитив")
    tasks = {
        "spam": ("spam_score", SPAM_LABELS),
        "phishing": ("phishing_score", PHISHING_LABELS),
        "ai": ("ai_assisted_score", AI_LABELS),
    }

    report: dict[str, Any] = {"samples": 0, "tasks": {}}

    for task_name, (score_key, positive_labels) in tasks.items():
        y_true, y_score = [], []
        for r in results:
            truth = labels.get(r.get("email_id"))
            if not truth:
                continue
            y_true.append(int(truth["label"] in positive_labels))
            y_score.append(float(r.get(score_key, 0.0)))

        if not y_true:
            report["tasks"][task_name] = {"auc": float("nan"), "n": 0}
            continue

        report["samples"] = max(report["samples"], len(y_true))
        report["tasks"][task_name] = {
            "auc": safe_auc(y_true, y_score),
            "n": len(y_true),
            "positives": int(sum(y_true)),
            "negatives": len(y_true) - int(sum(y_true)),
        }

    # Отдельно — AUC по уверенности LLM-judge (если use_ai=True был включён)
    y_true, y_score = [], []
    for r in results:
        truth = labels.get(r.get("email_id"))
        judge = r.get("ai_judge") or {}
        if not truth or "confidence" not in judge:
            continue
        y_true.append(int(truth["label"] in AI_LABELS))
        y_score.append(float(judge["confidence"]))

    if y_true:
        report["tasks"]["ai_judge"] = {
            "auc": safe_auc(y_true, y_score),
            "n": len(y_true),
            "positives": int(sum(y_true)),
            "negatives": len(y_true) - int(sum(y_true)),
        }

    # Оптимальный порог по Youden's J для задачи ai (для подбора порога вместо 0.5)
    y_true, y_score = [], []
    for r in results:
        truth = labels.get(r.get("email_id"))
        if not truth:
            continue
        y_true.append(int(truth["label"] in AI_LABELS))
        y_score.append(float(r.get("ai_assisted_score", 0.0)))
    if y_true and len(np.unique(y_true)) == 2:
        fpr, tpr, thr = roc_curve(y_true, y_score)
        j = tpr - fpr
        best = int(np.argmax(j))
        report["best_threshold_ai"] = {
            "threshold": float(thr[best]),
            "youden_j": float(j[best]),
        }

    return report


# ============================================================
# IoU для сегментации AI-текста
# ============================================================

def spans_to_mask(length: int, spans: list[list[int]]) -> np.ndarray:
    """Превращает список интервалов [start, end) в булеву маску по символам."""
    mask = np.zeros(length, dtype=bool)
    for start, end in spans or []:
        s, e = max(0, int(start)), min(length, int(end))
        if e > s:
            mask[s:e] = True
    return mask


def mask_iou(pred_mask: np.ndarray, true_mask: np.ndarray) -> float:
    """IoU двух булевых масок. Оба пустые -> 1.0 (полное согласие)."""
    union = np.logical_or(pred_mask, true_mask).sum()
    if union == 0:
        return 1.0
    inter = np.logical_and(pred_mask, true_mask).sum()
    return float(inter / union)


def segments_to_spans(
    segments: list[dict[str, Any]],
    text: str,
    suspicious_types: set[str],
) -> list[tuple[int, int]]:
    """Находит подозрительные сегменты в тексте письма и возвращает их char-интервалы.

    Сегменты идут в порядке pos, поэтому поиск ведём от конца предыдущего
    совпадения — так одинаковые абзацы не склеиваются.
    """
    spans: list[tuple[int, int]] = []
    cursor = 0
    for seg in sorted(segments or [], key=lambda s: s.get("pos", 0)):
        content = (seg.get("content") or "").strip()
        if not content or seg.get("type") not in suspicious_types:
            continue
        idx = text.find(content, cursor)
        if idx == -1:
            idx = text.find(content)  # фолбэк, если порядок съехал
        if idx == -1:
            continue
        spans.append((idx, idx + len(content)))
        cursor = idx + len(content)
    return spans


def evaluate_segmentation(
    results: list[dict[str, Any]],
    labels: dict[str, dict[str, Any]],
    texts: dict[str, str],
) -> dict[str, Any]:
    """Считает IoU сегментации по корпусу.

    Ground truth на письмо (в labels.json):
        "ai_spans": [[start, end], ...]           — char-интервалы AI-текста
      или
        "ai_segment_types": ["greeting", "body"]  — типы сегментов, которые AI

    Возвращает {"per_email": {id: iou}, "mean_iou", "micro_iou", "n_with_spans"}.
    """
    per_email: dict[str, float] = {}
    pred_all: list[np.ndarray] = []
    true_all: list[np.ndarray] = []

    for r in results:
        email_id = r.get("email_id")
        truth = labels.get(email_id) or {}
        text = texts.get(email_id, "")
        segments = r.get("segments") or []
        judge = r.get("ai_judge") or {}
        if not text or not segments:
            continue

        # какие сегменты считаем "предсказанными как AI": либо из judge,
        # либо из явного списка типов в разметке
        suspicious = set(judge.get("suspicious_parts") or []) or set(
            truth.get("ai_segment_types") or []
        )
        if not suspicious and not truth.get("ai_spans"):
            continue  # нет ни предсказаний, ни разметки — пропускаем

        pred_spans = segments_to_spans(segments, text, suspicious)
        pred_mask = spans_to_mask(len(text), pred_spans)

        if truth.get("ai_spans"):
            true_mask = spans_to_mask(len(text), truth["ai_spans"])
        elif truth.get("ai_segment_types"):
            true_spans = segments_to_spans(segments, text, set(truth["ai_segment_types"]))
            true_mask = spans_to_mask(len(text), true_spans)
        else:
            continue

        iou = mask_iou(pred_mask, true_mask)
        per_email[email_id] = round(iou, 4)
        pred_all.append(pred_mask)
        true_all.append(true_mask)

    macro = float(np.mean(list(per_email.values()))) if per_email else float("nan")
    micro = (
        mask_iou(np.concatenate(pred_all), np.concatenate(true_all))
        if pred_all else float("nan")
    )
    return {
        "per_email": per_email,
        "mean_iou": macro,
        "micro_iou": micro,
        "n_with_spans": len(per_email),
    }
