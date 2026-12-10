# Malang Weather AI

Aplikasi web untuk prediksi kondisi cuaca wilayah Malang menggunakan FastAPI dan model machine learning (scikit-learn).

## Model yang Digunakan
- Random Forest (`models/random_forest.joblib`)
- HistGradientBoosting (`models/hist_gradient_boosting.joblib`)
- Decision Tree (`models/decision_tree.joblib`)
- Logistic Regression (`models/logistic_regression.joblib`)

## Cara Menjalankan

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```

2. (Opsional) Latih ulang model dari data historis:
   ```bash
   python train.py
   ```

3. Jalankan server:
   ```bash
   uvicorn main:app --reload
   ```

4. Buka di browser: `http://127.0.0.1:8000`
