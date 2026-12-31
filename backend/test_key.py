from openai import OpenAI

from apps.ai.multi_agent import ai_client

model = "claude-haiku-5-5"
keys = ai_client.api_keys("nexgen")
if not keys:
    print("Koi key nahi mili, .env check karein")

for key in keys:
    try:
        sdk = OpenAI(api_key=key, base_url=ai_client.base_url("nexgen"), timeout=30, max_retries=0)
        reply = sdk.chat.completions.create(
            model=model, max_tokens=20,
            messages=[{"role": "user", "content": "Say OK"}],
        )
        print(f"...{key[-4:]} CHAL RAHI HAI:", reply.choices[0].message.content)
    except Exception as exc:
        print(f"...{key[-4:]} FAIL:", getattr(exc, "status_code", ""), exc)