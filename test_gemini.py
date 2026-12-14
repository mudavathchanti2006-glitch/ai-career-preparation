import os
import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv(override=True)
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip().strip('"').strip("'")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"


def test_model(model_name):
    try:
        http_client = httpx.Client(
            transport=httpx.HTTPTransport(local_address="0.0.0.0"),
            timeout=httpx.Timeout(15.0, connect=5.0),
        )
        client = genai.Client(
            api_key=GEMINI_API_KEY,
            http_options=types.HttpOptions(httpx_client=http_client),
        )
        response = client.models.generate_content(
            model=model_name,
            contents="Hello",
        )
        print(f"Success with {model_name}: {response.text}")
    except Exception as e:
        print(f"Error with {model_name}: {e}")


for candidate in dict.fromkeys([GEMINI_MODEL, "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]):
    test_model(candidate)
