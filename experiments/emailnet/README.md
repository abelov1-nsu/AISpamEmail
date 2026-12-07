# EmailNet — Russian-first AI-authorship classifier

A small, CPU-first character-level CNN–GRU for classifying complete emails as **AI-written** or **human-written**. It processes every chunk of a message and aggregates chunk representations into one document representation; it does not silently truncate long emails.

## Requirements

- Python 3.10 or 3.11 recommended
- CPU-only PyTorch
- CSV dataset with one text column and one label/provenance column

Install on Windows PowerShell:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt
```

## Dataset format

The loader supports common text columns (`body`, `text`, `email`, `content`, `message`) and labels such as:

- `ai_origin`: `ai_only`, `human_only`, `partially_ai`, `unknown`
- `label`: `ai` / `human`, `AI-written` / `human-written`
- numeric labels: `1` = AI, `0` = human

`partially_ai` and `unknown` rows are excluded by default. This is intentional: do not quietly label ambiguous provenance as human.

Example:

```csv
body,ai_origin,source_id
"Здравствуйте...","human_only","mail_001"
"Добрый день...","ai_only","mail_002"
```

## Train

Basic:

```powershell
python train.py --csv data/emails.csv --text-col body --label-col ai_origin
```

Recommended when multiple emails come from the same source, conversation, template, or generation batch:

```powershell
python train.py --csv data/emails.csv --text-col body --label-col ai_origin --group-col source_id
```

Grouping prevents related examples from leaking across train/validation/test splits. If you have a useful grouping column, use it.

The default split is 70% train, 15% validation, 15% test. A fixed seed makes it reproducible. The test set is evaluated once at the end and is not used for early stopping.

Useful options:

```powershell
python train.py --csv data/emails.csv --text-col body --label-col ai_origin `
  --group-col source_id --epochs 20 --batch-size 8 --chunk-size 512 --overlap 64
```

If auto-detection selects the wrong columns, pass `--text-col` and `--label-col` explicitly. For a `label` column with custom values, use `--ai-values` and `--human-values`, comma-separated.

## Predict

```powershell
python predict.py --model runs/emailnet/best.pt --text-file sample_email.txt
```

Or pass text directly:

```powershell
python predict.py --model runs/emailnet/best.pt --text "Текст письма..."
```

## Evaluate a saved model

```powershell
python evaluate.py --model runs/emailnet/best.pt --csv data/held_out.csv --text-col body --label-col ai_origin
```

Only use a genuinely held-out dataset for this. Do not evaluate on the training data and interpret that score as generalization.

## What the model does

1. Preserves Unicode characters, including Russian Cyrillic, punctuation and whitespace.
2. Splits each email into overlapping character chunks.
3. Encodes each chunk using a character embedding, 1D convolution and GRU.
4. Aggregates all chunk vectors with a document-level GRU.
5. Combines the document representation with whole-email statistical style features.
6. Outputs a probability that the email is AI-written.

There is no maximum number of chunks in the dataset pipeline. Very large emails therefore use more memory and inference time, but are not truncated.

## Important limitations

- 0.70 accuracy is a target, not a guarantee. Performance depends mainly on the size, balance, diversity and correctness of the dataset.
- A random split can produce misleadingly high scores if near-duplicates, templates, the same source, or the same generation batch occur in multiple splits. Use `--group-col` where possible.
- Keep a final external test set that is never used for training or model selection.
- Short emails may not contain enough stylistic evidence. Treat probabilities as uncertain, especially for very short messages.
- This is a statistical classifier, not proof of authorship. Human-edited AI text and AI-edited human text are difficult edge cases.
- Retrain periodically on validated examples, then compare the candidate model against the previous model on the same untouched test set before replacing it.
