import requests
from urllib.parse import urlsplit
from .config import MODEL_URL


def check_model_connection(timeout=3):
    parsed = urlsplit(MODEL_URL)
    base = f"{parsed.scheme}://{parsed.netloc}"
    for endpoint in ("/health", "/v1/models"):
        try:
            response = requests.get(base + endpoint, timeout=timeout)
            if response.ok:
                return True
        except requests.RequestException:
            continue
    return False
