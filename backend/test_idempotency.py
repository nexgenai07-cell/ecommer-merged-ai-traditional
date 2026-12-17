"""Proofs 2, 3 and 4.  Usage:  python test_idempotency.py PRODUCT_ID you@example.com
Creates two QR test orders on the local server."""
import json
import random
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

URL = "http://127.0.0.1:8000/api/v1/orders/guest/checkout/"


def send(body, session, label):
    headers = {"Content-Type": "application/json", "X-Cart-Session": session}
    request = urllib.request.Request(URL, json.dumps(body).encode(), headers)
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            code, text = response.status, response.read()
    except urllib.error.HTTPError as error:
        code, text = error.code, error.read()
    try:
        data = json.loads(text)
    except ValueError:
        data = {"raw": text[:300]}
    if code == 201:  # leave the secret order token out of the output
        data = {"order_number": data.get("order_number")}
    print(f"  {label}: {code} in {time.perf_counter() - start:.2f}s {data}")


def new_order(product_id, email):
    name, domain = email.split("@")
    return {
        "idempotency_key": str(uuid.uuid4()),
        "email": f"{name}+idem{uuid.uuid4().hex[:8]}@{domain}",
        "name": "Test User",
        "email_confirmed": True,
        "phone": f"0300{random.randint(1000000, 9999999)}",
        "shipping_address": "Test Street 1",
        "city": "Gujranwala",
        "province": "Punjab",
        "shipping_method": "standard",
        "payment_method": "qr",
        "buy_now_product_id": product_id,
        "buy_now_quantity": 1,
    }


if len(sys.argv) != 3:
    sys.exit(__doc__)
product_id, email = int(sys.argv[1]), sys.argv[2]

print("Proof 2: same request twice")
session, body = str(uuid.uuid4()), new_order(product_id, email)
send(body, session, "first")
send(body, session, "second")

print("Proof 4: same key, changed body")
send({**body, "buy_now_quantity": 2}, session, "changed")

print("Proof 3: two simultaneous requests, one key")
session, body = str(uuid.uuid4()), new_order(product_id, email)
threads = [threading.Thread(target=send, args=(body, session, name)) for name in ("A", "B")]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()