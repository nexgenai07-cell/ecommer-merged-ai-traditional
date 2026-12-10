# PATH: apps/stores/onboarding.py
#
# NEW (Dec 2026 - admin setup guide): "Get your store ready - X of 9 done".
#
# The done / pending state of every step is calculated from the LIVE database
# (nothing is stored), so a step ticks itself as soon as the admin adds a
# product / category / QR image. To add a new step, add one _step(...) line
# below.

from apps.categories.models import Category
from apps.orders.models import OrderItem
from apps.products.models import Discount, Product

GROUPS = [
    ("store_team", "Store & Team"),
    ("catalog", "Catalog"),
    ("sales", "Sales"),
]


def _step(key, group, title, description, done, target, details=None):
    return {
        "key": key,
        "group": group,
        "title": title,
        "description": description,
        "done": bool(done),
        # The frontend maps this to a route (e.g. "payment_qr" -> QR settings page)
        "target": target,
        # Short lines shown under a pending step (empty when the step is done)
        "details": [] if done else (details or []),
    }


def build_steps(store):
    products = Product.objects.filter(store=store, is_delete=False)
    categories = Category.objects.filter(store=store, is_delete=False)

    # 1) Store details
    missing = []
    if not (store.name or "").strip():
        missing.append("name")
    if not store.logo:
        missing.append("logo")
    if not (store.phone or "").strip():
        missing.append("phone")
    if not (store.address or "").strip():
        missing.append("address")

    # 5) Products with at least one image
    product_count = products.count()
    with_image = products.filter(images__isnull=False).distinct().count()
    if product_count == 0:
        product_details = ["No products yet."]
    else:
        product_details = [f"{product_count} product(s) added, but none has an image yet."]

    admin_count = store.admins.count()

    return [
        _step(
            "store_details", "store_team", "Store details",
            "Name, logo, phone and address customers will see.",
            not missing, "store_settings",
            [f"Missing: {', '.join(missing)}."],
        ),
        _step(
            "add_admin", "store_team", "Add another admin",
            "Give a teammate their own admin login.",
            admin_count >= 2, "admins",
            ["Only one admin on this store right now."],
        ),
        _step(
            "payment_qr", "store_team", "Upload payment QR",
            "Easypaisa / JazzCash QR customers scan at checkout.",
            bool(store.payment_qr_image), "payment_qr",
            ["Customers can't pay by QR until you upload one."],
        ),
        _step(
            "categories", "catalog", "Create categories",
            "Mobiles, Dresses, Shoes... the tabs customers browse.",
            categories.exists(), "categories",
            ["No categories yet."],
        ),
        _step(
            "products", "catalog", "Add a product with an image",
            "Name, price and at least one photo.",
            with_image > 0, "products",
            product_details,
        ),
        _step(
            "stock", "catalog", "Add stock",
            "A product can only be bought once it has stock.",
            products.filter(total_stock__gt=0).exists(), "inventory",
            ["No product has stock yet."],
        ),
        _step(
            "related_categories", "catalog", "Link related categories",
            "Mobile -> Covers, Dress -> Shoes: powers \"You May Also Like\".",
            categories.filter(related_categories__isnull=False).exists(),
            "categories",
            ["No category has related categories yet."],
        ),
        _step(
            "discount", "sales", "Create a discount code",
            "Percent or fixed coupon customers can apply in the cart.",
            Discount.objects.filter(
                store=store, is_delete=False, is_active=True
            ).exists(),
            "discounts",
            ["No active discount yet."],
        ),
        _step(
            "first_order", "sales", "Place a test order",
            "Run the whole flow once: cart, checkout, QR payment.",
            OrderItem.objects.filter(product__store=store).exists(),
            "orders",
            ["No orders yet."],
        ),
    ]


def build_onboarding(store):
    steps = build_steps(store)
    total = len(steps)
    completed = sum(1 for s in steps if s["done"])
    next_step = next((s["key"] for s in steps if not s["done"]), None)

    groups = []
    for key, label in GROUPS:
        groups.append({
            "key": key,
            "label": label,
            "steps": [s for s in steps if s["group"] == key],
        })

    return {
        "store_id": store.id,
        "completed": completed,
        "total": total,
        "percent": round(completed * 100 / total) if total else 0,
        "all_done": completed == total,
        "next_step": next_step,
        "groups": groups,
    }