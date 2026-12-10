import json
from datetime import datetime
from pathlib import Path
from typing import Any

import joblib
import pandas as pd
import requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
MODELS_DIR = BASE_DIR / "models"
STATIC_DIR = BASE_DIR / "static"
METRICS_PATH = MODELS_DIR / "metrics.json"

FEATURE_COLS = [
    "temperature_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "cloud_cover",
    "hour",
    "month",
]

MODEL_REGISTRY = {
    "random_forest": {
        "name": "Random Forest",
        "detail": "RandomForestClassifier (balanced)",
        "file": "random_forest.joblib",
    },
    "hist_gradient_boosting": {
        "name": "HistGradientBoosting",
        "detail": "HistGradientBoostingClassifier (balanced)",
        "file": "hist_gradient_boosting.joblib",
    },
    "decision_tree": {
        "name": "Decision Tree",
        "detail": "DecisionTreeClassifier (max_depth=12)",
        "file": "decision_tree.joblib",
    },
    "logistic_regression": {
        "name": "Logistic Regression",
        "detail": "StandardScaler + LogisticRegression (balanced)",
        "file": "logistic_regression.joblib",
    },
}

DEFAULT_MODEL_KEY = "random_forest"

LOCATIONS = [
    {"adm4": "35.73.05.1002", "name": "Lowokwaru", "district": "Kota Malang"},
    {"adm4": "35.73.02.1001", "name": "Klojen", "district": "Kota Malang"},
    {"adm4": "35.73.01.1003", "name": "Blimbing", "district": "Kota Malang"},
    {"adm4": "35.73.04.1006", "name": "Sukun", "district": "Kota Malang"},
    {"adm4": "35.73.03.1006", "name": "Sawojajar (Kedungkandang)", "district": "Kota Malang"},
    {"adm4": "35.73.05.1006", "name": "Dinoyo (Lowokwaru)", "district": "Kota Malang"},
    {"adm4": "35.07.13.1002", "name": "Kepanjen", "district": "Kab. Malang"},
]

app = FastAPI(title="Malang Weather Intelligence System", version="1.1.0")

loaded_models: dict[str, Any] = {}


def get_model(model_key: str = DEFAULT_MODEL_KEY):
    if model_key not in MODEL_REGISTRY:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown model '{model_key}'. Choose from: {', '.join(MODEL_REGISTRY.keys())}",
        )
    if model_key not in loaded_models:
        model_path = MODELS_DIR / MODEL_REGISTRY[model_key]["file"]
        if not model_path.exists():
            raise HTTPException(
                status_code=503,
                detail=f"Trained model '{model_key}' not found. Run `python train.py` first.",
            )
        loaded_models[model_key] = joblib.load(model_path)
    return loaded_models[model_key]


def run_inference(
    temp: float,
    humidity: float,
    wind_speed: float,
    cloud_cover: float,
    hour: int,
    month: int,
    model_key: str = DEFAULT_MODEL_KEY,
) -> dict[str, Any]:
    model = get_model(model_key)
    X = pd.DataFrame(
        [
            {
                "temperature_2m": float(temp),
                "relative_humidity_2m": float(humidity),
                "wind_speed_10m": float(wind_speed),
                "cloud_cover": float(cloud_cover),
                "hour": int(hour),
                "month": int(month),
            }
        ],
        columns=FEATURE_COLS,
    )
    probs = model.predict_proba(X)[0]
    classes = list(model.classes_)
    best_idx = int(probs.argmax())
    prediction = classes[best_idx]
    confidence = round(float(probs[best_idx]) * 100.0, 2)

    probabilities = {
        cls: round(float(p) * 100.0, 2)
        for cls, p in sorted(zip(classes, probs), key=lambda item: item[1], reverse=True)
    }

    return {
        "model": model_key,
        "model_name": MODEL_REGISTRY[model_key]["name"],
        "model_detail": MODEL_REGISTRY[model_key]["detail"],
        "prediction": prediction,
        "confidence": confidence,
        "probabilities": probabilities,
    }


class PredictRequest(BaseModel):
    temp: float = Field(..., ge=-10, le=55, description="Temperature in °C")
    humidity: float = Field(..., ge=0, le=100, description="Relative humidity in %")
    wind_speed: float = Field(..., ge=0, le=200, description="Wind speed in km/h")
    cloud_cover: float = Field(..., ge=0, le=100, description="Cloud cover in %")
    hour: int = Field(..., ge=0, le=23, description="Hour of day (0-23)")
    month: int = Field(..., ge=1, le=12, description="Month (1-12)")
    model: str = Field(default=DEFAULT_MODEL_KEY, description="Model key from registry")


@app.get("/")
def serve_index():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend not found.")
    return FileResponse(index_path)


@app.get("/api/locations")
def get_locations():
    return {"locations": LOCATIONS}


@app.get("/api/live/{adm4}")
def get_live_forecast(adm4: str, model: str = DEFAULT_MODEL_KEY):
    url = "https://api.bmkg.go.id/publik/prakiraan-cuaca"
    try:
        resp = requests.get(
            url,
            params={"adm4": adm4},
            timeout=12,
            headers={"User-Agent": "MalangWeatherAI/1.1"},
        )
        resp.raise_for_status()
        payload = resp.json()
    except requests.Timeout:
        return {
            "status": "error",
            "message": "BMKG API request timed out. Please try again shortly.",
        }
    except requests.RequestException as exc:
        return {
            "status": "error",
            "message": f"BMKG API unavailable: {exc}",
        }
    except ValueError:
        return {
            "status": "error",
            "message": "BMKG API returned an invalid JSON response.",
        }

    try:
        data_list = payload.get("data", [])
        if not data_list:
            return {"status": "error", "message": "No forecast data returned by BMKG for this area."}

        entry = data_list[0]
        lokasi = entry.get("lokasi", {})
        cuaca_groups = entry.get("cuaca", [])

        slots = []
        for group in cuaca_groups:
            if isinstance(group, list):
                slots.extend(group)
            elif isinstance(group, dict):
                slots.append(group)

        if not slots:
            return {"status": "error", "message": "BMKG forecast slots are empty."}

        current = slots[0]
        temp = float(current.get("t", 25.0))
        humidity = float(current.get("hu", 75.0))
        wind_speed = float(current.get("ws", 5.0))
        cloud_cover = float(current.get("tcc", 50.0))
        local_dt_str = str(current.get("local_datetime", ""))
        weather_desc = str(current.get("weather_desc", "Tidak diketahui"))
        weather_desc_en = str(current.get("weather_desc_en", ""))

        try:
            dt = datetime.strptime(local_dt_str, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            dt = datetime.now()

        ai_result = run_inference(
            temp=temp,
            humidity=humidity,
            wind_speed=wind_speed,
            cloud_cover=cloud_cover,
            hour=dt.hour,
            month=dt.month,
            model_key=model,
        )

        return {
            "status": "ok",
            "location": {
                "adm4": adm4,
                "desa": lokasi.get("desa", ""),
                "kecamatan": lokasi.get("kecamatan", ""),
                "kotkab": lokasi.get("kotkab", "Malang"),
                "provinsi": lokasi.get("provinsi", "Jawa Timur"),
            },
            "parameters": {
                "temp": temp,
                "humidity": humidity,
                "wind_speed": wind_speed,
                "cloud_cover": cloud_cover,
                "hour": dt.hour,
                "month": dt.month,
                "local_datetime": local_dt_str,
            },
            "bmkg": {
                "weather_desc": weather_desc,
                "weather_desc_en": weather_desc_en,
            },
            "ai": ai_result,
        }
    except Exception as exc:
        return {
            "status": "error",
            "message": f"Failed to parse BMKG response: {exc}",
        }


@app.post("/api/predict")
def predict_manual(req: PredictRequest):
    result = run_inference(
        temp=req.temp,
        humidity=req.humidity,
        wind_speed=req.wind_speed,
        cloud_cover=req.cloud_cover,
        hour=req.hour,
        month=req.month,
        model_key=req.model,
    )
    return {
        "status": "ok",
        "input": req.model_dump(),
        "result": result,
    }


@app.get("/api/metrics")
def get_metrics():
    if not METRICS_PATH.exists():
        raise HTTPException(
            status_code=503,
            detail="Metrics file not found. Run `python train.py` first.",
        )
    with open(METRICS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
