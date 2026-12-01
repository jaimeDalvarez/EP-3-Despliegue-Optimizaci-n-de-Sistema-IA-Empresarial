import json
import os
import joblib
import pandas as pd
from tensorflow.keras.models import load_model


def model_fn(model_dir):
    """Carga el modelo de Keras y el preprocesador desde model_dir."""
    model_path = os.path.join(model_dir, "modelo_shopfast.keras")
    preprocessor_path = os.path.join(model_dir, "preprocessor.joblib")

    model = load_model(model_path)
    preprocessor = (
        joblib.load(preprocessor_path) if os.path.exists(preprocessor_path) else None
    )
    return {"model": model, "preprocessor": preprocessor}


def input_fn(request_body, request_content_type="application/json"):
    """Convierte el cuerpo de la petición entrante en un DataFrame."""
    content_type = (request_content_type or "application/json").split(";")[0].strip()
    if content_type == "application/json":
        if isinstance(request_body, (bytes, bytearray)):
            request_body = request_body.decode("utf-8")
        payload = json.loads(request_body)

        records = (
            payload["instances"]
            if isinstance(payload, dict) and "instances" in payload
            else payload
        )
        if isinstance(records, dict):
            records = [records]

        return pd.DataFrame(records)
    raise ValueError(f"Content-Type no soportado: {request_content_type}")


def predict_fn(input_data, model_dict):
    """Aplica el preprocesamiento y ejecuta la predicción."""
    model = model_dict["model"]
    preprocessor = model_dict["preprocessor"]

    X = (
        preprocessor.transform(input_data)
        if preprocessor is not None
        else input_data.to_numpy()
    )
    return model.predict(X, verbose=0)


def output_fn(prediction, accept="application/json"):
    """Formatea la salida de predicción en JSON."""
    accepted = (accept or "application/json").split(";")[0].strip()
    if accepted in ("application/json", "*/*"):
        probs = (
            prediction.tolist()
            if hasattr(prediction, "tolist")
            else list(prediction)
        )
        return json.dumps({"predictions": probs}), "application/json"
    raise ValueError(f"Accept no soportado: {accept}")