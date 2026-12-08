"""Sprite Advanced Row-Level ML & Data Engine (CPU/RAM execution, 0 MB GPU VRAM).

Supports:
- Row-level CSV/JSONL query & filtering (`==`, `!=`, `>`, `<`, `contains`, `isna`)
  with `head`, `tail`, `slice` and CSV export.
- Row-level anomaly, duplicate & missing-value audit (z-score + IQR outliers).
- Feature diagnostics, distributions, class balance, correlation rankings, and
  baseline tabular ML (`scikit-learn` when allowed, pure-Python stdlib fallback
  when Windows Application Control blocks unsigned DLLs).
"""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import random
import statistics
from typing import Any


_ML_CHECK_CACHE: tuple[Any, Any, bool] | None = None


def _try_load_sklearn() -> tuple[Any, Any, bool]:
    global _ML_CHECK_CACHE
    if _ML_CHECK_CACHE is not None:
        return _ML_CHECK_CACHE
    try:
        import pandas as pd
        import numpy as np
        from sklearn.compose import ColumnTransformer  # noqa: F401
        from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor  # noqa: F401

        _ML_CHECK_CACHE = (np, pd, True)
    except Exception:
        _ML_CHECK_CACHE = (None, None, False)
    return _ML_CHECK_CACHE


def _parse_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in ("na", "nan", "null", "none"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _load_tabular_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """Load CSV or JSONL into (columns, list_of_row_dicts)."""
    if path.suffix.lower() == ".jsonl":
        raw_rows: list[dict[str, str]] = []
        cols_seen: dict[str, None] = {}
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if isinstance(obj, dict):
                str_row = {str(k): ("" if v is None else str(v)) for k, v in obj.items()}
                for k in str_row:
                    cols_seen.setdefault(k, None)
                raw_rows.append(str_row)
        cols = list(cols_seen.keys())
        for r in raw_rows:
            for c in cols:
                r.setdefault(c, "")
        return cols, raw_rows

    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        cols = list(reader.fieldnames or [])
        rows = [{str(k): ("" if v is None else str(v)) for k, v in r.items()} for r in reader]
    return cols, rows


def _matches_condition(cell: str, op: str, value: Any) -> bool:
    op_low = op.strip().lower()
    clean_cell = (cell or "").strip()
    if op_low == "isna":
        return clean_cell == "" or clean_cell.lower() in ("na", "nan", "null", "none")

    val_str = "" if value is None else str(value).strip()
    if op_low == "contains":
        return val_str.lower() in clean_cell.lower()

    num_cell = _parse_float(clean_cell)
    num_val = _parse_float(val_str)
    if num_cell is not None and num_val is not None:
        if op_low == "==":
            return num_cell == num_val
        if op_low == "!=":
            return num_cell != num_val
        if op_low == ">":
            return num_cell > num_val
        if op_low == "<":
            return num_cell < num_val

    if op_low == "==":
        return clean_cell.lower() == val_str.lower()
    if op_low == "!=":
        return clean_cell.lower() != val_str.lower()
    if op_low == ">":
        return clean_cell > val_str
    if op_low == "<":
        return clean_cell < val_str
    raise ValueError(f"Unsupported filter operator '{op}'. Use ==, !=, >, <, contains, or isna.")


def query_csv_rows(
    file_path: str,
    column: str | None = None,
    op: str | None = None,
    value: Any = None,
    mode: str = "head",
    n: int = 10,
    start: int = 0,
    end: int = 10,
    export_path: str | None = None,
) -> dict[str, Any]:
    """Filter CSV/JSONL rows by condition, slice by index, and optionally export to CSV."""
    path = Path(file_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Dataset file not found: {path}")

    cols, rows = _load_tabular_rows(path)
    indexed_rows = [{"row_index": idx, **row} for idx, row in enumerate(rows)]

    if column and op:
        if column not in cols:
            raise ValueError(f"Column '{column}' not found in {cols}")
        filtered = [r for r in indexed_rows if _matches_condition(r.get(column, ""), op, value)]
    else:
        filtered = indexed_rows

    if export_path:
        out_p = Path(export_path).expanduser().resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with out_p.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=cols)
            writer.writeheader()
            for r in filtered:
                writer.writerow({c: r.get(c, "") for c in cols})

    m = mode.strip().lower()
    if m == "tail":
        selected = filtered[-max(1, n):]
    elif m == "slice":
        selected = filtered[max(0, start):max(0, end)]
    else:
        selected = filtered[:max(1, n)]

    return {
        "file": str(path),
        "total_rows": len(rows),
        "matched_rows": len(filtered),
        "mode": m,
        "exported_to": str(Path(export_path).expanduser().resolve()) if export_path else "",
        "rows": selected,
    }


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def audit_csv_anomalies(file_path: str, z_thresh: float = 3.0) -> dict[str, Any]:
    """Audit exact row indices for missing values, duplicate rows, and z-score/IQR outliers."""
    path = Path(file_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Dataset file not found: {path}")

    cols, rows = _load_tabular_rows(path)
    missing_rows: list[dict[str, Any]] = []
    duplicate_rows: list[dict[str, Any]] = []
    seen_tuples: dict[tuple[str, ...], int] = {}

    for idx, row in enumerate(rows):
        miss_cols = [
            c for c in cols
            if (row.get(c, "") or "").strip() == "" or (row.get(c, "") or "").strip().lower() in ("na", "nan", "null", "none")
        ]
        if miss_cols:
            missing_rows.append({"row_index": idx, "columns": miss_cols})

        sig = tuple(row.get(c, "") for c in cols)
        if sig in seen_tuples:
            duplicate_rows.append({"row_index": idx, "first_seen_index": seen_tuples[sig]})
        else:
            seen_tuples[sig] = idx

    outlier_rows: list[dict[str, Any]] = []
    for c in cols:
        col_nums = [(idx, _parse_float(row.get(c, ""))) for idx, row in enumerate(rows)]
        valid = [(idx, float(v)) for idx, v in col_nums if v is not None]
        if len(valid) < 4:
            continue
        vals = [v for _, v in valid]
        mean = statistics.fmean(vals)
        stdev = statistics.stdev(vals) if len(vals) > 1 else 0.0
        s_vals = sorted(vals)
        q1 = _quantile(s_vals, 0.25)
        q3 = _quantile(s_vals, 0.75)
        iqr = q3 - q1
        lo_iqr = q1 - 1.5 * iqr
        hi_iqr = q3 + 1.5 * iqr

        for idx, v in valid:
            z = abs((v - mean) / stdev) if stdev > 1e-12 else 0.0
            is_z = z > z_thresh
            is_iqr = iqr > 1e-12 and (v < lo_iqr or v > hi_iqr)
            if is_z or is_iqr:
                outlier_rows.append(
                    {
                        "row_index": idx,
                        "column": c,
                        "value": v,
                        "z_score": round(z, 3),
                        "iqr_flagged": is_iqr,
                    }
                )

    return {
        "file": str(path),
        "total_rows": len(rows),
        "missing_row_count": len(missing_rows),
        "missing_rows": missing_rows[:50],
        "duplicate_row_count": len(duplicate_rows),
        "duplicate_rows": duplicate_rows[:50],
        "outlier_count": len(outlier_rows),
        "outlier_rows": outlier_rows[:50],
    }


def inspect_csv(file_path: str, max_preview_rows: int = 5) -> dict[str, Any]:
    """Inspect a CSV/JSONL dataset: shape, dtypes, missing values, and numeric summary."""
    path = Path(file_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"CSV file not found: {path}")

    cols, rows = _load_tabular_rows(path)
    missing: dict[str, int] = {}
    dtypes: dict[str, str] = {}
    numeric_summary: dict[str, dict[str, float]] = {}

    for col in cols:
        vals = [r.get(col, "") for r in rows]
        non_empty = [v for v in vals if v is not None and str(v).strip() != ""]
        miss = len(vals) - len(non_empty)
        if miss > 0:
            missing[col] = miss

        nums = [_parse_float(v) for v in non_empty]
        if non_empty and all(n is not None for n in nums):
            clean_nums = [float(n) for n in nums if n is not None]
            dtypes[col] = "float64"
            numeric_summary[col] = {
                "count": float(len(clean_nums)),
                "mean": round(statistics.fmean(clean_nums), 4),
                "std": round(statistics.stdev(clean_nums), 4) if len(clean_nums) > 1 else 0.0,
                "min": round(min(clean_nums), 4),
                "max": round(max(clean_nums), 4),
            }
        else:
            dtypes[col] = "object"

    return {
        "backend": "cpu-stdlib",
        "file": str(path),
        "rows": len(rows),
        "columns": len(cols),
        "column_names": cols,
        "dtypes": dtypes,
        "missing_values": missing,
        "numeric_summary": numeric_summary,
        "preview": rows[:max_preview_rows],
    }


def feature_diagnostics(file_path: str, target_col: str = "") -> dict[str, Any]:
    """Compute column distributions, class balance, and target correlation rankings."""
    path = Path(file_path).expanduser().resolve()
    cols, rows = _load_tabular_rows(path)
    info = inspect_csv(str(path))
    diag: dict[str, Any] = {
        "file": str(path),
        "rows": info["rows"],
        "columns": info["columns"],
        "numeric_summary": info["numeric_summary"],
        "class_balance": {},
        "target_correlations": [],
    }

    if target_col and target_col in cols:
        counts: dict[str, int] = {}
        for r in rows:
            val = (r.get(target_col, "") or "").strip()
            counts[val] = counts.get(val, 0) + 1
        if len(counts) <= 20:
            diag["class_balance"] = counts

        y_nums = [_parse_float(r.get(target_col, "")) for r in rows]
        if all(y is not None for y in y_nums):
            ys = [float(y) for y in y_nums if y is not None]
            y_mean = statistics.fmean(ys)
            y_ss = sum((y - y_mean) ** 2 for y in ys)
            corrs: list[dict[str, Any]] = []
            for c in cols:
                if c == target_col:
                    continue
                x_nums = [_parse_float(r.get(c, "")) for r in rows]
                if not all(x is not None for x in x_nums):
                    continue
                xs = [float(x) for x in x_nums if x is not None]
                x_mean = statistics.fmean(xs)
                x_ss = sum((x - x_mean) ** 2 for x in xs)
                if x_ss <= 1e-12 or y_ss <= 1e-12:
                    continue
                r_val = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys)) / math.sqrt(x_ss * y_ss)
                corrs.append({"feature": c, "correlation": round(r_val, 4), "abs_correlation": round(abs(r_val), 4)})
            diag["target_correlations"] = sorted(corrs, key=lambda d: d["abs_correlation"], reverse=True)
    return diag


def _baseline_stdlib(path: Path, target_col: str) -> dict[str, Any]:
    cols, rows = _load_tabular_rows(path)
    if target_col not in cols:
        raise ValueError(f"Target column '{target_col}' not found in columns: {cols}")

    valid_rows = [r for r in rows if str(r.get(target_col, "")).strip() != ""]
    if len(valid_rows) < 10:
        raise ValueError("Need at least 10 non-null rows to fit a baseline model.")

    rng = random.Random(42)
    shuffled = list(valid_rows)
    rng.shuffle(shuffled)
    split = max(1, int(len(shuffled) * 0.8))
    train_rows = shuffled[:split]
    test_rows = shuffled[split:] or shuffled[-2:]

    feature_cols = [c for c in cols if c != target_col]
    target_nums = [_parse_float(r[target_col]) for r in valid_rows]
    unique_targets = {str(r[target_col]).strip() for r in valid_rows}
    is_classification = (not all(n is not None for n in target_nums)) or len(unique_targets) <= 12

    num_features: list[str] = []
    for c in feature_cols:
        parsed = [_parse_float(r.get(c, "")) for r in train_rows if str(r.get(c, "")).strip() != ""]
        if parsed and all(v is not None for v in parsed):
            num_features.append(c)

    if is_classification:
        means: dict[str, float] = {}
        stds: dict[str, float] = {}
        for c in num_features:
            vals = [float(_parse_float(r[c])) for r in train_rows if _parse_float(r.get(c, "")) is not None]
            means[c] = statistics.fmean(vals) if vals else 0.0
            stds[c] = (statistics.stdev(vals) if len(vals) > 1 else 1.0) or 1.0

        by_class: dict[str, list[dict[str, str]]] = {}
        for r in train_rows:
            lbl = str(r[target_col]).strip()
            by_class.setdefault(lbl, []).append(r)

        centroids: dict[str, list[float]] = {}
        for lbl, grp in by_class.items():
            vec: list[float] = []
            for c in num_features:
                vals = [float(_parse_float(r[c])) for r in grp if _parse_float(r.get(c, "")) is not None]
                avg = statistics.fmean(vals) if vals else means[c]
                vec.append((avg - means[c]) / stds[c])
            centroids[lbl] = vec

        majority_label = max(by_class, key=lambda k: len(by_class[k]))
        correct = 0
        for r in test_rows:
            true_lbl = str(r[target_col]).strip()
            if num_features:
                vec = []
                for c in num_features:
                    parsed_v = _parse_float(r.get(c, ""))
                    v_num = parsed_v if parsed_v is not None else means[c]
                    vec.append((v_num - means[c]) / stds[c])
                pred = min(
                    centroids,
                    key=lambda lbl: sum((vec[i] - centroids[lbl][i]) ** 2 for i in range(len(num_features))),
                )
            else:
                pred = majority_label
            if pred == true_lbl:
                correct += 1

        # Top predictive features ranked by inter-class centroid spread
        spreads = []
        lbls = list(centroids.keys())
        for idx, c in enumerate(num_features):
            col_vals = [centroids[l][idx] for l in lbls]
            spread = max(col_vals) - min(col_vals) if col_vals else 0.0
            spreads.append({"feature": c, "importance": round(spread, 4)})
        top_features = sorted(spreads, key=lambda d: d["importance"], reverse=True)[:5]

        acc = round(correct / float(len(test_rows)), 4)
        return {
            "backend": "stdlib-centroid",
            "file": str(path),
            "target": target_col,
            "train_rows": len(train_rows),
            "test_rows": len(test_rows),
            "task": "classification",
            "accuracy": acc,
            "top_features": top_features,
        }

    y_train = [v if (v := _parse_float(r[target_col])) is not None else 0.0 for r in train_rows]
    y_mean = statistics.fmean(y_train)
    best_col = num_features[0] if num_features else ""
    best_slope = 0.0
    best_intercept = y_mean
    best_corr = -1.0
    feature_ranks: list[dict[str, Any]] = []

    for c in num_features:
        xs = [v if (v := _parse_float(r.get(c, ""))) is not None else 0.0 for r in train_rows]
        x_mean = statistics.fmean(xs)
        denom = sum((x - x_mean) ** 2 for x in xs)
        if denom <= 1e-12:
            continue
        slope = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, y_train)) / denom
        intercept = y_mean - slope * x_mean
        y_denom = sum((y - y_mean) ** 2 for y in y_train)
        corr = abs(sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, y_train))) / math.sqrt(denom * (y_denom or 1.0))
        feature_ranks.append({"feature": c, "importance": round(corr, 4)})
        if corr > best_corr:
            best_corr = corr
            best_col = c
            best_slope = slope
            best_intercept = intercept

    y_test = [v if (v := _parse_float(r[target_col])) is not None else 0.0 for r in test_rows]
    preds = [
        (best_intercept + best_slope * (v if (v := _parse_float(r.get(best_col, ""))) is not None else 0.0)) if best_col else y_mean
        for r in test_rows
    ]
    ss_res = sum((y - p) ** 2 for y, p in zip(y_test, preds))
    yt_mean = statistics.fmean(y_test)
    ss_tot = sum((y - yt_mean) ** 2 for y in y_test)
    r2 = round(1.0 - (ss_res / ss_tot), 4) if ss_tot > 1e-12 else 0.0
    rmse = round(math.sqrt(ss_res / len(y_test)), 4)
    return {
        "backend": "stdlib-linear",
        "file": str(path),
        "target": target_col,
        "train_rows": len(train_rows),
        "test_rows": len(test_rows),
        "task": "regression",
        "r2": r2,
        "rmse": rmse,
        "top_features": sorted(feature_ranks, key=lambda d: d["importance"], reverse=True)[:5],
    }


def quick_baseline_model(file_path: str, target_col: str) -> dict[str, Any]:
    """Train a fast 80/20 baseline model on CPU/RAM and return metrics + top predictive features."""
    path = Path(file_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"CSV file not found: {path}")

    np_mod, pd_mod, has_ml = _try_load_sklearn()
    if not has_ml or np_mod is None or pd_mod is None:
        return _baseline_stdlib(path, target_col)

    from sklearn.compose import ColumnTransformer
    from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
    from sklearn.impute import SimpleImputer
    from sklearn.metrics import accuracy_score, f1_score, r2_score, root_mean_squared_error
    from sklearn.model_selection import train_test_split
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import OneHotEncoder

    df = pd_mod.read_csv(path)
    if target_col not in df.columns:
        raise ValueError(f"Target column '{target_col}' not found in columns: {list(df.columns)}")
    df = df.dropna(subset=[target_col])
    if len(df) < 10:
        raise ValueError("Need at least 10 non-null rows to fit a baseline model.")

    y = df[target_col]
    X = df.drop(columns=[target_col])
    num_cols = X.select_dtypes(include=[np_mod.number]).columns.tolist()
    cat_cols = [c for c in X.columns if c not in num_cols]

    preprocessor = ColumnTransformer(
        transformers=[
            ("num", SimpleImputer(strategy="median"), num_cols),
            (
                "cat",
                Pipeline([("imp", SimpleImputer(strategy="most_frequent")), ("ohe", OneHotEncoder(handle_unknown="ignore"))]),
                cat_cols,
            ),
        ]
    )

    is_classification = (not pd_mod.api.types.is_numeric_dtype(y)) or y.nunique() <= 12
    stratify = y if (is_classification and y.value_counts().min() >= 2) else None
    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42, stratify=stratify)

    if is_classification:
        rf = RandomForestClassifier(n_estimators=80, random_state=42, n_jobs=-1)
        pipe = Pipeline([("prep", preprocessor), ("model", rf)])
        pipe.fit(X_train, y_train)
        preds = pipe.predict(X_test)
        metrics: dict[str, Any] = {
            "task": "classification",
            "accuracy": round(float(accuracy_score(y_test, preds)), 4),
            "f1_weighted": round(float(f1_score(y_test, preds, average="weighted", zero_division=0)), 4),
        }
    else:
        rf = RandomForestRegressor(n_estimators=80, random_state=42, n_jobs=-1)
        pipe = Pipeline([("prep", preprocessor), ("model", rf)])
        pipe.fit(X_train, y_train)
        preds = pipe.predict(X_test)
        metrics = {
            "task": "regression",
            "r2": round(float(r2_score(y_test, preds)), 4),
            "rmse": round(float(root_mean_squared_error(y_test, preds)), 4),
        }

    names = list(pipe.named_steps["prep"].get_feature_names_out())
    imps = list(pipe.named_steps["model"].feature_importances_)
    top_features = sorted(
        [{"feature": n, "importance": round(float(v), 4)} for n, v in zip(names, imps)],
        key=lambda d: d["importance"],
        reverse=True,
    )[:5]

    return {
        "backend": "scikit-learn",
        "file": str(path),
        "target": target_col,
        "train_rows": int(len(X_train)),
        "test_rows": int(len(X_test)),
        **metrics,
        "top_features": top_features,
    }


def analyze_log_file(file_path: str, tail_errors: int = 8) -> dict[str, Any]:
    path = Path(file_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Log file not found: {path}")
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    errors = [ln for ln in lines if any(k in ln.lower() for k in ("error", "exception", "traceback", "failed"))]
    warnings = [ln for ln in lines if "warn" in ln.lower()]
    return {
        "file": str(path),
        "total_lines": len(lines),
        "error_lines": len(errors),
        "warning_lines": len(warnings),
        "recent_errors": errors[-tail_errors:],
    }


def summarize_csv_for_speech(file_path: str, target_col: str = "") -> str:
    info = inspect_csv(file_path)
    msg = (
        f"Dataset has {info['rows']} rows and {info['columns']} columns: "
        f"{', '.join(info['column_names'][:6])}."
    )
    if target_col.strip():
        ml = quick_baseline_model(file_path, target_col.strip())
        if ml["task"] == "classification":
            msg += f" Baseline classifier on {target_col} hit {ml['accuracy'] * 100:.1f} percent accuracy."
        else:
            msg += f" Baseline regressor on {target_col} achieved R2 {ml['r2']}."
    return msg
