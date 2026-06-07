"""
Minimal sanity check for the LM Studio backend.

Tests, in order of increasing complexity:
    1. LM Studio server reachable?
    2. Loaded model identifier correct?
    3. Plain text inference works?
    4. Vision input works?
    5. JSON schema mode works?

Run this first. If this passes, the full pipeline should too.

    python3 -m extraction.check_lmstudio

    # With custom URL or model
    python3 -m extraction.check_lmstudio --model gemma-4-26b-a4b-it \\
        --url http://localhost:1234/v1
"""

from __future__ import annotations

import argparse
import base64
import io
import sys


def check_server(base_url: str) -> bool:
    import requests
    url = base_url.rstrip("/") + "/models"
    try:
        r = requests.get(url, timeout=5)
        if r.status_code == 200:
            data = r.json()
            models = [m.get("id") for m in data.get("data", [])]
            print(f"  ✓ Server reachable. Loaded models: {models}")
            return True
        print(f"  ✗ Server returned {r.status_code}: {r.text[:200]}")
    except Exception as e:
        print(f"  ✗ Server unreachable: {e}")
    return False


def check_text_inference(client, model_id: str) -> bool:
    try:
        r = client.chat.completions.create(
            model=model_id,
            messages=[{"role": "user", "content": "Reply with exactly the word: OK"}],
            temperature=0.0,
            max_tokens=10,
        )
        content = r.choices[0].message.content or ""
        print(f"  ✓ Text inference works. Got: {content.strip()!r}")
        return True
    except Exception as e:
        print(f"  ✗ Text inference failed: {e}")
        return False


def check_vision_inference(client, model_id: str) -> bool:
    # Generate a tiny test image (1x1 white pixel JPEG)
    try:
        from PIL import Image
    except ImportError:
        print("  ✗ PIL not installed — cannot test vision")
        return False

    img = Image.new("RGB", (64, 64), color="white")
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    try:
        r = client.chat.completions.create(
            model=model_id,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": "What color is this image? Reply in one word."},
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}},
                ],
            }],
            temperature=0.0,
            max_tokens=20,
        )
        content = r.choices[0].message.content or ""
        print(f"  ✓ Vision inference works. Got: {content.strip()!r}")
        return True
    except Exception as e:
        print(f"  ✗ Vision inference failed: {e}")
        return False


def check_json_schema(client, model_id: str) -> bool:
    schema = {
        "type": "object",
        "properties": {
            "color": {"type": "string"},
            "confidence": {"type": "number"},
        },
        "required": ["color", "confidence"],
        "additionalProperties": False,
    }

    try:
        r = client.chat.completions.create(
            model=model_id,
            messages=[{
                "role": "user",
                "content": ("What color is the sky? Return JSON with fields "
                            "'color' (string) and 'confidence' (0-1)."),
            }],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "color_response",
                    "strict": True,
                    "schema": schema,
                },
            },
            temperature=0.0,
            max_tokens=100,
        )
        content = r.choices[0].message.content or ""
        print(f"  ✓ JSON schema mode works. Got: {content.strip()}")
        # Try to parse it
        import json
        parsed = json.loads(content)
        if "color" in parsed and "confidence" in parsed:
            print(f"    Parsed successfully: color={parsed['color']!r}, "
                  f"confidence={parsed['confidence']}")
        return True
    except Exception as e:
        print(f"  ✗ JSON schema mode failed: {e}")
        return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:1234/v1")
    parser.add_argument("--model", default="gemma-4-26b-a4b-it")
    args = parser.parse_args()

    print(f"Testing LM Studio at {args.url} with model {args.model}")
    print()

    print("1. Server reachability")
    if not check_server(args.url):
        print("\nFix: Start LM Studio, load a model, and start the local server.")
        return 1

    try:
        from openai import OpenAI
    except ImportError:
        print("openai package not installed. Run: pip install openai")
        return 1

    client = OpenAI(base_url=args.url, api_key="lm-studio", timeout=120.0)

    print("\n2. Text inference")
    if not check_text_inference(client, args.model):
        print("\nFix: Verify the model name matches what LM Studio shows as "
              "loaded, and that it's actually running (not just available).")
        return 1

    print("\n3. Vision inference")
    vision_ok = check_vision_inference(client, args.model)
    if not vision_ok:
        print("\nFix: Your loaded model may not support vision. Load a "
              "multimodal variant like Gemma 4 26B A4B (not a text-only model).")
        return 1

    print("\n4. JSON schema mode")
    schema_ok = check_json_schema(client, args.model)
    if not schema_ok:
        print("\nFallback: The pipeline will automatically use text mode "
              "with defensive JSON parsing when schema mode fails. This is "
              "slightly less reliable but still works.")

    print("\n=== Summary ===")
    if vision_ok and schema_ok:
        print("All green. Run the extraction pipeline now:")
        print(f"  python3 -m extraction.pipeline --lake-ids <id> "
              f"--primary-backend lmstudio")
    elif vision_ok and not schema_ok:
        print("Vision works but schema mode doesn't. The pipeline will still "
              "function via the text-mode fallback, just with slightly more "
              "parsing risk.")
    else:
        print("Vision does not work with this model. Switch to a multimodal "
              "model or use --primary-backend anthropic.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
