
import argparse
import csv
import os
import random
import time
from pathlib import Path

import requests


def read_csv(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows, fieldnames):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def call_api(session, base_url, model, body):
    prompt = f"""
Rewrite the following email so that it reads like a naturally written,
slightly different version of the original.

Requirements:
- Preserve the original meaning and all factual information.
- Preserve the original language.
- Keep approximately the same length.
- Preserve the email's general structure and formatting.
- Make modest changes to wording, sentence structure and punctuation.
- Do not add facts, explanations, greetings or signatures that aren't appropriate.
- Do not mention that this is a rewrite.
- Return ONLY the rewritten email.

Original email:

{body}
"""

    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "You are an email rewriting assistant."
            },
            {
                "role": "user",
                "content": prompt
            }
        ],
        "temperature": 0.8
    }

    response = session.post(
        base_url.rstrip("/") + "/chat/completions",
        json=payload,
        timeout=120
    )

    response.raise_for_status()

    result = response.json()
    content = result["choices"][0]["message"]["content"]

    if not isinstance(content, str) or not content.strip():
        raise ValueError("API returned an empty response.")

    return content.strip()


def main():
    parser = argparse.ArgumentParser(
        description="Generate AI-written email variations."
    )

    parser.add_argument("--input", default="dataset.csv")
    parser.add_argument("--output", default="generated.csv")
    parser.add_argument("--source-output", default="source_with_ids.csv")
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--variations", type=int, default=1)
    parser.add_argument("--seed", type=int, default=42)

    args = parser.parse_args()

    api_key = os.getenv("OPENAI_API_KEY")
    base_url = os.getenv("OPENAI_BASE_URL")
    model = os.getenv("OPENAI_MODEL")

    if not all([api_key, base_url, model]):
        raise SystemExit(
            "Set OPENAI_API_KEY, OPENAI_BASE_URL and OPENAI_MODEL."
        )

    if args.count < 1 or args.variations < 1:
        raise SystemExit("--count and --variations must be positive.")

    source_rows = read_csv(args.input)

    if not source_rows:
        raise SystemExit("Input CSV is empty.")

    if not {"body", "label"}.issubset(source_rows[0].keys()):
        raise SystemExit("Input CSV must contain 'body' and 'label' columns.")

    # Give every original email a stable source ID.
    source_fieldnames = list(source_rows[0].keys())

    if "source_id" not in source_fieldnames:
        source_fieldnames.append("source_id")

    for index, row in enumerate(source_rows):
        if not row.get("source_id"):
            row["source_id"] = f"source_{index:07d}"

    write_csv(args.source_output, source_rows, source_fieldnames)

    # Select source emails randomly.
    eligible = [
        row for row in source_rows
        if row.get("body", "").strip()
    ]

    random.seed(args.seed)
    selected = random.sample(
        eligible,
        min(args.count, len(eligible))
    )

    output_fields = [
        "body",
        "label",
        "source_id",
        "source_label",
        "variation"
    ]

    output_path = Path(args.output)

    # Avoid writing duplicate generated text on repeated runs.
    existing = set()

    if output_path.exists() and output_path.stat().st_size > 0:
        for row in read_csv(output_path):
            existing.add(row.get("body", "").strip())

    session = requests.Session()
    session.headers.update({
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    })

    generated = 0
    failed = 0

    for index, row in enumerate(selected, start=1):
        body = row["body"].strip()
        source_id = row["source_id"]
        source_label = row["label"]

        for variation in range(1, args.variations + 1):
            print(
                f"[{index}/{len(selected)}] "
                f"{source_id}, variation {variation}"
            )

            result = None

            for attempt in range(3):
                try:
                    result = call_api(
                        session, base_url, model, body
                    )
                    break

                except Exception as error:
                    print(f"Request failed: {error}")

                    if attempt < 2:
                        time.sleep(2 ** (attempt + 1))

            if not result:
                failed += 1
                continue

            if result.strip() in existing:
                print("Duplicate skipped.")
                continue

            # Save immediately after each successful generation.
            file_exists = (
                output_path.exists()
                and output_path.stat().st_size > 0
            )

            with output_path.open(
                "a", encoding="utf-8-sig", newline=""
            ) as f:
                writer = csv.DictWriter(
                    f, fieldnames=output_fields
                )

                if not file_exists:
                    writer.writeheader()

                writer.writerow({
                    "body": result,
                    "label": 1,
                    "source_id": source_id,
                    "source_label": source_label,
                    "variation": variation
                })

            existing.add(result.strip())
            generated += 1

            time.sleep(0.5)

    print("\nGeneration complete.")
    print("Generated:", generated)
    print("Failed:", failed)
    print("Output:", args.output)
    print("Originals with source IDs:", args.source_output)


if __name__ == "__main__":
    main()
