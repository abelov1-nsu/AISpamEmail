
import pandas as pd
from sklearn.model_selection import train_test_split


def load_dataset(
    csv_path,
    text_col="body",
    label_col="label",
    group_col=None
):
    df = pd.read_csv(csv_path)

    required = [text_col, label_col]
    for col in required:
        if col not in df.columns:
            raise ValueError(
                f"Column '{col}' not found. Available: {list(df.columns)}"
            )

    df = df.dropna(subset=[text_col, label_col]).copy()

    # Accept numeric labels and common text labels
    def normalize_label(value):
        if value in (0, 0.0, "0", "human", "human_only"):
            return 0
        if value in (1, 1.0, "1", "ai", "ai_only"):
            return 1
        raise ValueError(f"Unknown label: {value!r}")

    df[label_col] = df[label_col].apply(normalize_label)
    df[text_col] = df[text_col].astype(str)

    df = df[df[text_col].str.strip() != ""]

    texts = df[text_col].tolist()
    labels = df[label_col].astype(int).tolist()

    groups = None
    if group_col is not None:
        if group_col not in df.columns:
            raise ValueError(f"Group column '{group_col}' not found.")
        groups = df[group_col].tolist()

    info = {
        "rows": len(df),
        "human": labels.count(0),
        "ai": labels.count(1),
        "columns": list(df.columns)
    }

    return texts, labels, groups, info


def make_splits(texts, labels, groups=None, seed=42):
    indices = list(range(len(texts)))

    if groups is not None:
        from sklearn.model_selection import GroupShuffleSplit

        splitter = GroupShuffleSplit(
            n_splits=1,
            test_size=0.15,
            random_state=seed
        )

        train_val, test = next(
            splitter.split(indices, labels, groups)
        )

        splitter2 = GroupShuffleSplit(
            n_splits=1,
            test_size=0.1765,
            random_state=seed
        )

        train_rel, val_rel = next(
            splitter2.split(
                train_val,
                [labels[i] for i in train_val],
                [groups[i] for i in train_val]
            )
        )

        train = [train_val[i] for i in train_rel]
        val = [train_val[i] for i in val_rel]

    else:
        train_val, test = train_test_split(
            indices,
            test_size=0.15,
            random_state=seed,
            stratify=labels
        )

        train, val = train_test_split(
            train_val,
            test_size=0.1765,
            random_state=seed,
            stratify=[labels[i] for i in train_val]
        )

    return list(train), list(val), list(test)
