import argparse
import json
from datetime import date, timedelta
from pathlib import Path

import joblib
import pandas as pd
import requests
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.tree import DecisionTreeClassifier

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
MODELS_DIR = BASE_DIR / "models"
DATA_DIR.mkdir(parents=True, exist_ok=True)
MODELS_DIR.mkdir(parents=True, exist_ok=True)

CSV_PATH = DATA_DIR / "malang_historical.csv"
METRICS_PATH = MODELS_DIR / "metrics.json"

MALANG_LAT = -7.9797
MALANG_LON = 112.6304
START_DATE = "2023-01-01"
END_DATE = (date.today() - timedelta(days=2)).isoformat()

FEATURE_COLS = [
    "temperature_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "cloud_cover",
    "hour",
    "month",
]

CLASSES = ["Cerah", "Berawan", "Hujan Ringan", "Hujan Lebat"]


def map_wmo_code(code: float) -> str:
    """Map Open-Meteo WMO weather code into 4 consistent Indonesian weather categories."""
    c = int(code)
    if c in (0, 1):
        return "Cerah"
    if c in (2, 3, 45, 48):
        return "Berawan"
    if c in (51, 53, 55, 56, 57, 61, 80):
        return "Hujan Ringan"
    return "Hujan Lebat"


def fetch_historical_data(start_date: str, end_date: str) -> pd.DataFrame:
    """Fetch hourly Malang weather data from Open-Meteo Archive API."""
    url = "https://archive-api.open-meteo.com/v1/archive"
    params = {
        "latitude": MALANG_LAT,
        "longitude": MALANG_LON,
        "start_date": start_date,
        "end_date": end_date,
        "hourly": "temperature_2m,relative_humidity_2m,wind_speed_10m,cloud_cover,weather_code",
        "timezone": "Asia/Jakarta",
    }
    print(f"Fetching Open-Meteo archive data for Malang ({start_date} to {end_date})...")
    resp = requests.get(url, params=params, timeout=90)
    resp.raise_for_status()
    payload = resp.json()

    hourly = payload.get("hourly", {})
    df = pd.DataFrame(hourly)
    df.to_csv(CSV_PATH, index=False)
    print(f"Saved {len(df):,} raw hourly records to {CSV_PATH}")
    return df


def preprocess(df: pd.DataFrame) -> pd.DataFrame:
    """Clean missing values, extract time features, and map target labels."""
    df = df.copy()
    df["time"] = pd.to_datetime(df["time"])
    df = df.sort_values("time").reset_index(drop=True)

    df["hour"] = df["time"].dt.hour
    df["month"] = df["time"].dt.month

    required = [
        "temperature_2m",
        "relative_humidity_2m",
        "wind_speed_10m",
        "cloud_cover",
        "weather_code",
    ]
    df = df.dropna(subset=required).reset_index(drop=True)
    df["weather_label"] = df["weather_code"].apply(map_wmo_code)
    return df


def evaluate_model(model, X_test: pd.DataFrame, y_test: pd.Series) -> dict:
    """Compute classification metrics and confusion matrix."""
    y_pred = model.predict(X_test)
    cm = confusion_matrix(y_test, y_pred, labels=CLASSES)
    return {
        "accuracy": round(float(accuracy_score(y_test, y_pred)), 4),
        "macro_precision": round(
            float(precision_score(y_test, y_pred, average="macro", zero_division=0)), 4
        ),
        "macro_recall": round(
            float(recall_score(y_test, y_pred, average="macro", zero_division=0)), 4
        ),
        "macro_f1": round(
            float(f1_score(y_test, y_pred, average="macro", zero_division=0)), 4
        ),
        "confusion_matrix": cm.tolist(),
    }


def main():
    parser = argparse.ArgumentParser(description="Fetch Malang weather data and train ML models.")
    parser.add_argument(
        "--use-cache",
        action="store_true",
        help="Reuse existing local CSV instead of downloading the latest Open-Meteo archive.",
    )
    args = parser.parse_args()

    if args.use_cache and CSV_PATH.exists():
        print(f"Loading cached dataset from {CSV_PATH}...")
        raw_df = pd.read_csv(CSV_PATH)
    else:
        raw_df = fetch_historical_data(START_DATE, END_DATE)

    df = preprocess(raw_df)
    actual_start = df["time"].min().strftime("%Y-%m-%d")
    actual_end = df["time"].max().strftime("%Y-%m-%d")

    print(f"Clean dataset size: {len(df):,} rows ({actual_start} to {actual_end})")
    print("Class distribution:")
    print(df["weather_label"].value_counts())

    # Chronological 80/20 split to prevent temporal data leakage
    split_idx = int(len(df) * 0.8)
    train_df = df.iloc[:split_idx]
    test_df = df.iloc[split_idx:]

    X_train, y_train = train_df[FEATURE_COLS], train_df["weather_label"]
    X_test, y_test = test_df[FEATURE_COLS], test_df["weather_label"]

    model_specs = [
        (
            "logistic_regression",
            "Logistic Regression",
            "Linear baseline",
            Pipeline(
                [
                    ("scaler", StandardScaler()),
                    (
                        "clf",
                        LogisticRegression(
                            class_weight="balanced", max_iter=1000, random_state=42
                        ),
                    ),
                ]
            ),
        ),
        (
            "decision_tree",
            "Decision Tree",
            "Tree baseline",
            DecisionTreeClassifier(max_depth=12, random_state=42),
        ),
        (
            "random_forest",
            "Random Forest",
            "Bagging ensemble",
            RandomForestClassifier(
                n_estimators=150,
                max_depth=16,
                class_weight="balanced",
                random_state=42,
                n_jobs=-1,
            ),
        ),
        (
            "hist_gradient_boosting",
            "HistGradientBoosting",
            "Boosting ensemble",
            HistGradientBoostingClassifier(
                max_iter=200,
                max_depth=10,
                learning_rate=0.06,
                class_weight="balanced",
                random_state=42,
            ),
        ),
    ]

    trained_models = {}
    all_metrics = {}
    model_catalog = []

    for key, name, role, estimator in model_specs:
        print(f"\nTraining {name} ({role}) on {len(train_df):,} rows...")
        estimator.fit(X_train, y_train)
        metrics = evaluate_model(estimator, X_test, y_test)
        model_path = MODELS_DIR / f"{key}.joblib"
        joblib.dump(estimator, model_path)
        trained_models[key] = estimator
        all_metrics[key] = metrics
        model_catalog.append(
            {
                "key": key,
                "name": name,
                "role": role,
                "file": model_path.name,
                **metrics,
            }
        )

    best_entry = max(model_catalog, key=lambda m: (m["macro_f1"], m["accuracy"]))
    rf_model = trained_models["random_forest"]
    feature_importances = {
        col: round(float(imp), 4)
        for col, imp in zip(FEATURE_COLS, rf_model.feature_importances_)
    }

    metrics_payload = {
        "labels": CLASSES,
        "features": FEATURE_COLS,
        "best_model": best_entry["key"],
        "best_model_name": best_entry["name"],
        "dataset": {
            "source": "Open-Meteo Historical Weather API (Malang)",
            "coordinates": {"lat": MALANG_LAT, "lon": MALANG_LON},
            "date_range": f"{actual_start} to {actual_end}",
            "total_rows": int(len(df)),
            "train_rows": int(len(train_df)),
            "test_rows": int(len(test_df)),
            "split_strategy": "Chronological 80/20 (no temporal leakage)",
            "class_distribution": {
                cls: int((df["weather_label"] == cls).sum()) for cls in CLASSES
            },
        },
        "models": model_catalog,
        # Top-level keys retained for direct lookup & backwards compatibility
        "logistic_regression": all_metrics["logistic_regression"],
        "decision_tree": all_metrics["decision_tree"],
        "random_forest": all_metrics["random_forest"],
        "hist_gradient_boosting": all_metrics["hist_gradient_boosting"],
        "feature_importances": feature_importances,
    }

    with open(METRICS_PATH, "w", encoding="utf-8") as f:
        json.dump(metrics_payload, f, indent=2)

    print("\n--- Evaluation Summary (Chronological 80/20) ---")
    for entry in model_catalog:
        star = " [BEST]" if entry["key"] == best_entry["key"] else ""
        print(
            f"{entry['name']:<22} -> Acc: {entry['accuracy']:.4f}, "
            f"Macro-P: {entry['macro_precision']:.4f}, "
            f"Macro-R: {entry['macro_recall']:.4f}, "
            f"Macro-F1: {entry['macro_f1']:.4f}{star}"
        )
    print(f"Saved {len(model_catalog)} models and metrics to {MODELS_DIR}")


if __name__ == "__main__":
    main()
