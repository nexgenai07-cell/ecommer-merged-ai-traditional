"""Local checkout timing test.  Usage:  python test_checkout.py PRODUCT_ID you@example.com
Guest checkout runs for QR and Stripe. For logged-in checkout too, set TOKEN to a JWT access token."""
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000/api/v1/orders"


def send(path, body, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(BASE + path, json.dumps(body).encode(), headers)
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            code, text = response.status, response.read()
    except urllib.error.HTTPError as error:
        code, text = error.code, error.read()
    seconds = time.perf_counter() - start
    print(f"\n{path} [{body['payment_method']}] -> {code} in {seconds:.2f}s")
    # order_access_token is a secret, so only safe fields are printed
    try:
        data = json.loads(text)
    except ValueError:
        print(text[:500])
        return
    if code == 201:
        print("order_number:", data.get("order_number"))
    else:
        print(data)


if len(sys.argv) != 3:
    sys.exit(__doc__)

product_id, email = int(sys.argv[1]), sys.argv[2]
order = {
    "buy_now_product_id": product_id,
    "buy_now_quantity": 1,
    "shipping_address": "Test Street 1",
    "city": "Gujranwala",
    "province": "Punjab",
    "phone": "03001234567",
    "shipping_method": "standard",
}

for method in ("qr", "stripe"):
    # every guest order needs a new email, and phone numbers are rate limited
    name, domain = email.split("@")
    guest_email = f"{name.split('+')[0]}+{method}{int(time.time())}@{domain}"
    phone = f"0300{random.randint(1000000, 9999999)}"
    body = {**order, "payment_method": method, "phone": phone}
    send("/guest/checkout/", {**body, "email": guest_email, "name": "Test User", "email_confirmed": True})
    if os.getenv("TOKEN"):
        send("/checkout/", body, os.getenv("TOKEN"))