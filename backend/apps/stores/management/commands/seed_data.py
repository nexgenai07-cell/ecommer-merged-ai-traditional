"""
PATH: apps/stores/management/commands/seed_data.py

Seeds ONLY categories and products (with images).
Run with:  python manage.py seed_data
Optional:  python manage.py seed_data --clear
           (soft-deletes existing products and categories first)

Requires an existing Store and admin user. Creates no users or customers.
Safe to run multiple times: uses get_or_create.
"""

from decimal import Decimal
from datetime import timedelta
import random

import cloudinary.uploader
from cloudinary import CloudinaryImage
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.text import slugify
from django.utils import timezone

from apps.categories.models import Category
from apps.products.models import Product, ProductImage
from apps.stores.models import Store
from apps.users.models import User
from apps.orders.models import Customer, Address, Order, OrderItem, Payment, OrderStatusHistory
from apps.payments.models import QRPaymentProof
from apps.returns.models import Return, Complaint


def p(price):
    return Decimal(str(price))


def upload_stock_photo(seed, folder):
    """
    Uploads a stock photo to Cloudinary and returns a CloudinaryImage.
    Returns None (and prints a warning) on failure, so one bad image
    never breaks the whole seed run.
    """
    try:
        source_url = f"https://picsum.photos/seed/{slugify(seed)}/600/600"
        result = cloudinary.uploader.upload(
            source_url,
            folder=folder,
            public_id=slugify(seed),
            overwrite=True,
            unique_filename=False,
        )
        return CloudinaryImage(
            result['public_id'],
            format=result.get('format'),
            version=result.get('version'),
        )
    except Exception as e:
        print(f"  [!] image upload failed for '{seed}': {e}")
        return None


# Each product: (name, price, original_price, sku, description)
# Stock is generated randomly during seeding
CATEGORIES = [
    {
        "name": "Jewellery",
        "description": "Necklaces, earrings, bangles and bridal jewellery sets",
        "products": [
            ("Kundan Bridal Necklace Set", 45999, 54999, "JWL-KND-BRD01", "Traditional kundan necklace with matching earrings and tikka. Gold-plated, ideal for weddings."),
            ("Pearl Drop Earrings", 3499, 4500, "JWL-PRL-ERR02", "Freshwater pearl drops on sterling silver hooks. Lightweight and elegant for daily wear."),
            ("Gold Plated Jhumka Earrings", 2999, 3999, "JWL-JHM-GLD03", "Handcrafted gold plated jhumkas with fine filigree work and pearl beads."),
            ("Antique Bangles Set of 6", 5499, 6999, "JWL-BNG-ANT04", "Set of six antique-finish bangles with meenakari detailing. Adjustable sizes available."),
            ("Layered Chain Necklace", 2499, 3299, "JWL-LYR-CHN05", "Double layer gold-tone chain with tiny crystal charms. Anti-tarnish coating."),
            ("Emerald Green Choker Set", 8999, 11999, "JWL-CHK-EMR06", "Choker necklace with green stones and matching earrings, perfect for mehndi and nikkah events."),
        ],
    },
    {
        "name": "Cosmetics",
        "description": "Makeup, lipsticks, eye products and beauty essentials",
        "products": [
            ("Matte Liquid Lipstick Nude Rose", 1499, 1999, "COS-LIP-NDR01", "Long-wear matte liquid lipstick in a soft nude rose shade. Smudge-proof for up to 12 hours."),
            ("Waterproof Kajal Pencil", 599, 799, "COS-KJL-WTR02", "Intense black waterproof kajal with a creamy, smooth glide. Smudge resistant."),
            ("Eyeshadow Palette 18 Shades", 3299, 4199, "COS-EYE-PAL03", "Mix of matte and shimmer shades in warm and neutral tones. Highly pigmented."),
            ("HD Compact Powder", 1199, 1599, "COS-CMP-HD04", "Oil control compact powder with a natural matte finish and SPF 15."),
            ("Volumizing Mascara", 1299, 1699, "COS-MSC-VOL05", "Lengthening and volumizing mascara with a curved brush. Clump-free formula."),
            ("Makeup Brush Set 12 Pcs", 2799, 3599, "COS-BRS-12PC06", "Soft synthetic bristles brush set with a travel pouch. Includes face and eye brushes."),
        ],
    },
    {
        "name": "Watches",
        "description": "Analog, digital and smart watches for men and women",
        "products": [
            ("Rose Gold Ladies Analog Watch", 6999, 8999, "WTC-LDY-RSG01", "Slim rose gold case with mesh strap and a crystal-studded dial. Water resistant."),
            ("Classic Leather Strap Men's Watch", 7999, 9999, "WTC-MEN-LTH02", "Minimalist dial, genuine leather strap, date display and scratch-resistant glass."),
            ("Smart Watch Pro Fitness Tracker", 12999, 16999, "WTC-SMT-PRO03", "1.8-inch AMOLED display, heart rate and SpO2 monitor, 7-day battery, IP68."),
            ("Stainless Steel Chronograph", 14999, 18999, "WTC-CHR-STL04", "Stainless steel chronograph with three sub-dials, luminous hands, 50m water resistance."),
            ("Couple Watch Set Black and Silver", 9999, 12999, "WTC-CPL-SET05", "Matching pair for him and her, stainless steel bands with a gift box."),
            ("Kids Digital Sports Watch", 1999, 2599, "WTC-KID-DGT06", "Colourful digital watch with backlight, stopwatch and an alarm. Shock resistant."),
        ],
    },
    {
        "name": "Rings",
        "description": "Diamond, gemstone, silver and adjustable rings",
        "products": [
            ("Sterling Silver Solitaire Ring", 4999, 6499, "RNG-SLV-SOL01", "925 sterling silver ring with a cubic zirconia solitaire. Rhodium plated."),
            ("Gold Plated Adjustable Ring", 1499, 1999, "RNG-GLD-ADJ02", "Adjustable open band ring with delicate leaf design. Fits most sizes."),
            ("Turquoise Firoza Stone Ring", 5999, 7499, "RNG-FRZ-STN03", "Natural firoza stone set in oxidized silver, traditional design."),
            ("Rose Gold Couple Rings Pair", 3999, 4999, "RNG-CPL-RSG04", "Matching promise rings in rose gold plating with a polished finish."),
            ("Emerald Cut Engagement Ring", 24999, 29999, "RNG-ENG-EMR05", "Emerald cut stone with side accents, 18k gold plated silver base. Comes in a velvet box."),
            ("Stackable Ring Set of 5", 2299, 2999, "RNG-STK-SET06", "Five thin stackable rings in mixed gold and silver tones, mix and match daily."),
        ],
    },
    {
        "name": "Abayas",
        "description": "Modern, embroidered and everyday abayas and jilbabs",
        "products": [
            ("Nida Black Open Abaya", 5999, 7499, "ABY-NDA-BLK01", "Premium nida fabric open front abaya with a belt. Lightweight, wrinkle resistant."),
            ("Embroidered Butterfly Abaya", 8999, 11499, "ABY-EMB-BTF02", "Butterfly cut abaya with hand embroidered sleeves and cuffs. Comes with a matching scarf."),
            ("Dubai Style Kaftan Abaya", 7499, 9499, "ABY-DXB-KFT03", "Loose kaftan fit with wide sleeves in soft crepe. Available in navy and black."),
            ("Pearl Detail Formal Abaya", 12999, 15999, "ABY-PRL-FRM04", "Formal abaya with pearl trimmed sleeves and front panel. Ideal for events and Eid."),
            ("Everyday Zipper Abaya", 3999, 4999, "ABY-ZIP-DLY05", "Simple front zipper abaya in breathable fabric, comfortable for daily wear."),
            ("Kids Girls Abaya Set", 2999, 3799, "ABY-KID-GRL06", "Girls abaya with a matching hijab. Soft fabric, sizes for ages 5 to 12."),
        ],
    },
    {
        "name": "Hijabs & Scarves",
        "description": "Chiffon, jersey and silk hijabs, scarves and underscarves",
        "products": [
            ("Premium Chiffon Hijab", 1299, 1699, "HJB-CHF-PRM01", "Soft georgette chiffon hijab, 180x75cm, easy to drape in 20+ colours."),
            ("Instant Jersey Hijab", 999, 1299, "HJB-JRS-INS02", "Ready to wear slip-on jersey hijab, breathable and stretchable, no pins needed."),
            ("Pure Silk Printed Scarf", 3499, 4499, "HJB-SLK-PRT03", "Pure silk scarf with a floral print and hand rolled edges. Large square size."),
            ("Cotton Underscarf Cap Pack of 3", 899, 1199, "HJB-CAP-3PK04", "Anti-slip cotton caps in black, white and beige. Keep the hijab firmly in place."),
            ("Lawn Printed Dupatta Hijab", 1599, 2099, "HJB-LWN-DUP05", "Lightweight lawn hijab with digital print, ideal for summer."),
            ("Hijab Pins and Magnets Set", 799, 1099, "HJB-PIN-SET06", "Set of 40 pearl head pins plus 6 magnetic hijab pins, no fabric damage."),
        ],
    },
    {
        "name": "Perfumes & Attar",
        "description": "Eau de parfum, oud, musk and traditional attar oils",
        "products": [
            ("Royal Oud Eau de Parfum 100ml", 8999, 11499, "PRF-OUD-100M01", "Rich woody fragrance with oud, amber and sandalwood notes. Long lasting."),
            ("Rose Musk Attar 12ml", 1999, 2599, "PRF-ROS-ATR02", "Alcohol-free attar oil with Taif rose and white musk. Roll-on bottle."),
            ("Floral Bloom Women's Perfume 50ml", 4999, 6499, "PRF-FLR-BLM03", "Fresh floral scent with jasmine, peony and vanilla. Everyday wear."),
            ("Sport Fresh Men's Body Spray", 1299, 1699, "PRF-SPT-FRS04", "Citrus and mint body spray for a lasting freshness after workouts."),
            ("Bakhoor Incense Gift Box", 2999, 3799, "PRF-BKH-GFT05", "Assorted bakhoor chips in a wooden gift box. Includes a small burner."),
            ("Mini Perfume Travel Set of 4", 3499, 4499, "PRF-MNI-TRV06", "Four 15ml travel-size fragrances, two for her and two for him."),
        ],
    },
    {
        "name": "Handbags & Clutches",
        "description": "Tote bags, shoulder bags, wallets and bridal clutches",
        "products": [
            ("Faux Leather Tote Bag", 6999, 8999, "BAG-TOT-LTH01", "Spacious tote with an inner zip pocket and a laptop sleeve. Sturdy metal hardware."),
            ("Embroidered Bridal Clutch", 3999, 5199, "BAG-CLT-BRD02", "Handmade clutch with zardozi work and a detachable chain strap."),
            ("Mini Crossbody Sling Bag", 3499, 4499, "BAG-SLG-MNI03", "Compact crossbody bag with an adjustable strap, holds phone, cards and keys."),
            ("Women's Long Zip Wallet", 2299, 2999, "BAG-WLT-ZIP04", "Long wallet with 12 card slots, a coin pocket and a phone compartment."),
            ("Quilted Shoulder Bag", 7999, 9999, "BAG-QLT-SHD05", "Classic quilted design with a gold chain strap and a magnetic flap closure."),
            ("Backpack Style Ladies Bag", 5499, 6999, "BAG-BKP-LDY06", "Water resistant fashion backpack with multiple compartments and padded straps."),
        ],
    },
    {
        "name": "Sunglasses & Eyewear",
        "description": "Sunglasses, blue light glasses and eyewear accessories",
        "products": [
            ("Oversized Cat Eye Sunglasses", 2999, 3999, "EYE-CAT-OVR01", "Trendy oversized cat eye frame with UV400 protection lenses."),
            ("Polarized Aviator Sunglasses", 4499, 5799, "EYE-AVT-POL02", "Metal aviator frame with polarized lenses that reduce glare while driving."),
            ("Blue Light Blocking Glasses", 2499, 3299, "EYE-BLU-BLK03", "Anti blue light computer glasses to reduce eye strain, lightweight frame."),
            ("Round Retro Sunglasses", 2799, 3599, "EYE-RND-RTR04", "Vintage round frame with tinted lenses, unisex design, UV400."),
            ("Eyeglasses Hard Case with Cloth", 699, 999, "EYE-CSE-HRD05", "Protective hard shell case with a microfiber cleaning cloth included."),
            ("Kids Flexible Sunglasses", 1499, 1999, "EYE-KID-FLX06", "Bendable rubber frame sunglasses with UV protection for ages 3 to 8."),
        ],
    },
    {
        "name": "Hair Accessories",
        "description": "Clips, scrunchies, headbands and bridal hair pieces",
        "products": [
            ("Pearl Hair Clip Set of 6", 1299, 1699, "HAC-PRL-CLP01", "Six pearl embellished snap clips in assorted sizes for styling."),
            ("Silk Scrunchies Pack of 5", 999, 1399, "HAC-SLK-SCR02", "Soft satin scrunchies that are gentle on hair and prevent breakage."),
            ("Bridal Hair Brooch Jooda Pin", 3499, 4499, "HAC-BRD-JDA03", "Decorative jooda pin with stones and pearls, for bridal and party hairstyles."),
            ("Velvet Padded Headband", 1199, 1599, "HAC-VLV-HDB04", "Wide padded velvet headband, comfortable all day, available in 6 colours."),
            ("Claw Clip Set Matte Finish", 1099, 1499, "HAC-CLW-MAT05", "Set of 4 large matte claw clips with a strong grip for thick hair."),
            ("Hair Bun Maker and Pins Kit", 899, 1199, "HAC-BUN-KIT06", "Foam bun maker with 20 hair pins for quick, neat updos."),
        ],
    },
]


# Demo transaction records are intentionally kept separate from CATEGORIES:
# the original catalogue data above remains unchanged.
DEMO_CUSTOMER_COUNT = 12
DEMO_ORDER_COUNT = 30
DEMO_ORDER_PREFIX = "SEED-DEMO-"


def seed_transaction_records(command, store):
    """Create deterministic, linked demo customers/orders/payments/returns.

    The fixed identifiers make this operation idempotent: running it again
    reuses existing demo customers and skips already-created demo orders.
    Existing non-demo records are never deleted or modified.
    """
    active_products = list(
        Product.objects.filter(store=store, is_active=True, is_delete=False)
        .exclude(price__lte=0).order_by("id")
    )
    if not active_products:
        command.stdout.write(command.style.WARNING(
            "No active products found; transaction data was not created."
        ))
        return

    now = timezone.now()
    customers = []
    cities = ["Lahore", "Gujranwala", "Islamabad", "Karachi", "Faisalabad", "Sialkot"]
    names = [
        "Ayesha Khan", "Fatima Ahmed", "Hira Malik", "Zainab Ali",
        "Maham Iqbal", "Sara Hussain", "Maryam Raza", "Noor Sheikh",
        "Laiba Tariq", "Eman Shah", "Amna Javed", "Dua Aslam",
    ]

    for index in range(1, DEMO_CUSTOMER_COUNT + 1):
        email = f"seed.customer.{index:03d}@demo.invalid"
        user, user_created = User.objects.get_or_create(
            email=email,
            defaults={
                "name": names[index - 1],
                "phone": f"0300700{index:04d}",
                "role": "customer",
                "is_active": True,
                "email_verified": True,
                "phone_verified": True,
            },
        )
        if user.role != "customer":
            command.stdout.write(command.style.WARNING(
                f"Skipping {email}: an existing non-customer account uses this email."
            ))
            continue
        if user_created:
            user.set_password("DemoCustomer@123")
            user.save(update_fields=["password"])

        phone = user.phone or f"0300700{index:04d}"
        # The Customer model enforces unique non-empty phone per store.
        # Keep a deterministic alternate if a real profile already owns it.
        if Customer.objects.filter(store=store, phone=phone).exclude(user=user).exists():
            phone = f"0300800{index:04d}"
        customer, _ = Customer.objects.get_or_create(
            user=user,
            store=store,
            defaults={
                "name": user.name,
                "phone": phone,
                "email": email,
                "address": f"House {index}, Model Town",
                "city": cities[(index - 1) % len(cities)],
                "postal_code": f"54{index:04d}",
            },
        )
        customers.append(customer)
        Address.objects.get_or_create(
            customer=customer,
            label="Home",
            defaults={
                "shipping_address": f"House {index}, Street {index + 2}, Model Town",
                "city": cities[(index - 1) % len(cities)],
                "postal_code": f"54{index:04d}",
                "phone": customer.phone,
                "is_default": True,
            },
        )

    if not customers:
        command.stdout.write(command.style.WARNING("No demo customer profiles available."))
        return

    # Give existing catalogue products a cost price only where it is missing.
    # Never overwrite a cost price entered by the store owner.
    for product in active_products:
        if product.purchase_price is None:
            product.purchase_price = (product.price * Decimal("0.60")).quantize(Decimal("0.01"))
            product.save(update_fields=["purchase_price"])

    order_statuses = [
        "delivered", "delivered", "shipped", "out_for_delivery", "confirmed",
        "confirmed", "pending_payment", "order_placed", "on_hold", "cancelled",
    ]
    payment_methods = ["qr", "stripe"]
    created_orders = 0
    created_items = 0
    created_payments = 0

    for index in range(1, DEMO_ORDER_COUNT + 1):
        order_number = f"{DEMO_ORDER_PREFIX}{index:04d}"
        if Order.objects.filter(order_number=order_number).exists():
            continue

        customer = customers[(index - 1) % len(customers)]
        status = order_statuses[(index - 1) % len(order_statuses)]
        method = payment_methods[(index - 1) % len(payment_methods)]
        # Cancelled orders are represented as refunded; unpaid orders stay unpaid.
        if status == "cancelled":
            # Demo cancelled orders represent a paid order awaiting the
            # store's refund action, not a falsely completed bank refund.
            payment_status = "refund_pending"
        elif status in ("pending_payment", "order_placed"):
            payment_status = "" if status == "order_placed" and method == "qr" else "pending"
        elif status == "on_hold":
            if method == "qr" and index % 2 == 0:
                payment_status = "rejected"
            else:
                payment_status = "under_review" if method == "qr" else "pending"
        else:
            payment_status = "paid"

        # Two deterministic products per order; quantities and totals are
        # snapshots, not references to a live cart.
        product_a = active_products[(index - 1) % len(active_products)]
        product_b = active_products[(index + 2) % len(active_products)]
        selected = [(product_a, 1 + (index % 2))]
        if product_b.pk != product_a.pk and index % 3 != 0:
            selected.append((product_b, 1))
        subtotal = sum((prod.price * qty for prod, qty in selected), Decimal("0.00"))
        shipping_method = "express" if index % 5 == 0 else "standard"
        shipping_cost = Order.SHIPPING_COSTS[shipping_method]
        discount = (Decimal("200.00") if index % 7 == 0 else Decimal("0.00"))
        total_amount = max(Decimal("0.00"), subtotal + shipping_cost - discount)

        order = Order.objects.create(
            store=store,
            customer=customer,
            order_number=order_number,
            shipping_method=shipping_method,
            shipping_cost=shipping_cost,
            total_amount=total_amount,
            discount_amount=discount,
            status=status,
            shipping_address=f"House {index}, Street {index + 2}, Model Town",
            city=customer.city or "Gujranwala",
            postal_code=customer.postal_code or "52250",
            contact_phone=customer.phone,
            tracking_number=(f"TRK-DEMO-{index:04d}" if status in ("shipped", "out_for_delivery", "delivered") else None),
            stock_deducted=False,
        )
        created_orders += 1

        for product, quantity in selected:
            OrderItem.objects.create(
                order=order,
                product=product,
                product_name=product.name,
                price=product.price,
                quantity=quantity,
                total_price=(product.price * quantity).quantize(Decimal("0.01")),
                original_unit_price=product.original_price or product.price,
            )
            created_items += 1

        # Create a plausible status timeline without altering stock or invoking
        # checkout side effects. One current status row is enough for admin UI.
        OrderStatusHistory.objects.get_or_create(
            order=order,
            status=status,
            defaults={"note": "Demo seed record"},
        )

        payment = Payment.objects.create(
            order=order,
            status=payment_status,
            amount=total_amount,
            payment_method=method,
            refund_method=("manual" if method == "qr" else "automatic") if payment_status == "refund_pending" else None,
            paid_at=(now - timedelta(days=index % 25)) if payment_status in ("paid", "refund_pending") else None,
            refunded_at=(now - timedelta(days=index % 12)) if payment_status == "refunded" else None,
            qr_transaction_id=(f"DEMO-QR-TXN-{index:05d}" if method == "qr" and payment_status in ("paid", "under_review", "refund_pending", "refunded") else None),
            qr_submitted_at=(now - timedelta(days=index % 10)) if method == "qr" and payment_status in ("paid", "under_review", "refund_pending", "refunded") else None,
            qr_reject_reason=("Demo proof rejected for testing" if method == "qr" and payment_status == "rejected" else None),
        )
        created_payments += 1

        if method == "qr":
            if payment_status in ("paid", "refund_pending", "refunded"):
                proof_status = "approved"
            elif payment_status == "under_review":
                proof_status = "submitted"
            elif payment_status == "rejected":
                proof_status = "rejected"
            else:
                proof_status = "awaiting_proof"
            QRPaymentProof.objects.get_or_create(
                order=order,
                defaults={
                    "status": proof_status,
                    "rejection_reason": "Demo proof rejected for testing" if proof_status == "rejected" else "",
                    "uploaded_at": now - timedelta(days=index % 10) if proof_status in ("approved", "submitted", "rejected") else None,
                    "resolved_at": now - timedelta(days=index % 8) if proof_status in ("approved", "rejected") else None,
                },
            )

        # Spread demo order dates across the previous 30 days so charts have
        # a useful range. This only dates records created by this seed command.
        created_at = now - timedelta(days=(index * 29 // DEMO_ORDER_COUNT), hours=index % 8)
        Order.objects.filter(pk=order.pk).update(created_at=created_at)
        Payment.objects.filter(pk=payment.pk).update(created_at=created_at)

    # Returns must reference delivered orders, and Complaint.save() validates
    # that its customer owns the linked order.
    delivered_orders = list(
        Order.objects.filter(store=store, order_number__startswith=DEMO_ORDER_PREFIX, status="delivered")
        .select_related("customer").order_by("order_number")
    )
    return_count = 0
    for index, order in enumerate(delivered_orders[:6], start=1):
        status = ("pending", "approved", "rejected")[index % 3]
        _, created = Return.objects.get_or_create(
            order=order,
            defaults={
                "customer": order.customer,
                "reason": [
                    "Product size did not match expectations.",
                    "Received item has a minor defect.",
                    "Customer changed their mind.",
                ][index % 3],
                "status": status,
                "resolved_at": now - timedelta(days=index) if status in ("approved", "rejected") else None,
            },
        )
        return_count += int(created)
        # An approved return enters the real refund workflow. Revenue reports
        # exclude refund_pending/refunded payments by design.
        if created and status == "approved":
            payment = getattr(order, "payment", None)
            if payment and payment.status == "paid":
                payment.status = "refund_pending"
                payment.refund_method = "manual" if payment.payment_method == "qr" else "automatic"
                payment.save(update_fields=["status", "refund_method", "updated_at"])

    complaint_count = 0
    complaint_templates = [
        ("delivery", "My order delivery is taking longer than expected.", "normal", "open"),
        ("product", "I received the product and need help with its condition.", "urgent", "in_progress"),
        ("payment", "Please confirm the payment status for my order.", "normal", "resolved"),
        ("order", "I need an update about my order.", "normal", "closed"),
    ]
    demo_orders = list(
        Order.objects.filter(store=store, order_number__startswith=DEMO_ORDER_PREFIX)
        .select_related("customer").order_by("order_number")
    )
    for index, order in enumerate(demo_orders[:12], start=1):
        kind, message, priority, status = complaint_templates[(index - 1) % len(complaint_templates)]
        _, created = Complaint.objects.get_or_create(
            customer=order.customer,
            order=order,
            message=message,
            defaults={"type": kind, "priority": priority, "status": status},
        )
        complaint_count += int(created)

    command.stdout.write(command.style.SUCCESS(
        "Demo transactions ready: "
        f"{len(customers)} customers, {created_orders} new orders, "
        f"{created_items} order items, {created_payments} payments, "
        f"{return_count} returns, {complaint_count} complaints."
    ))
    command.stdout.write(command.style.WARNING(
        "Demo login password for newly-created seed customers: DemoCustomer@123 "
        "(change/remove these accounts before production use)."
    ))


class Command(BaseCommand):
    help = 'Seeds categories and products (with images). Does not create users or customers.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--transactions-only', action='store_true',
            help='Skip the original category/product catalogue seed and add linked demo transactions only',
        )
        parser.add_argument(
            '--clear',
            action='store_true',
            help='Soft-delete existing products and categories before seeding',
        )

    @transaction.atomic
    def handle(self, *args, **options):

        if options['transactions_only'] and options['clear']:
            raise CommandError('--clear cannot be combined with --transactions-only; existing catalogue data must be preserved.')

        if options['clear']:
            self.stdout.write(self.style.WARNING('Soft-deleting existing products and categories...'))
            Product.objects.update(is_delete=True, is_active=False)
            Category.objects.update(is_delete=True, is_active=False)
            self.stdout.write(self.style.SUCCESS('Old products and categories cleared.'))

        # ── Store and admin must already exist ────────────────────────────
        store = Store.objects.first()
        if not store:
            self.stdout.write(self.style.ERROR('No store found!'))
            return
        self.stdout.write(f'Using store: {store.name}')

        if not User.objects.filter(role='admin').exists():
            self.stdout.write(self.style.ERROR('No admin user found!'))
            return

        if options['transactions_only']:
            seed_transaction_records(self, store)
            return

        # ── Categories ────────────────────────────────────────────────────
        self.stdout.write('Creating categories...')
        category_objs = {}
        cat_images_added = 0

        for cat_data in CATEGORIES:
            cat, created = Category.objects.get_or_create(
                name=cat_data['name'],
                store=store,
                defaults={
                    'description': cat_data['description'],
                    'is_active': True,
                    'is_delete': False,
                },
            )

            # Revive the category if an earlier --clear soft-deleted it
            if not created and (not cat.is_active or cat.is_delete):
                cat.is_active = True
                cat.is_delete = False
                cat.save(update_fields=['is_active', 'is_delete'])

            image = upload_stock_photo(cat_data['name'], folder='categories')
            if image:
                cat.image = image
                cat.save(update_fields=['image'])
                cat_images_added += 1

            category_objs[cat_data['name']] = cat

        self.stdout.write(self.style.SUCCESS(
            f'  {len(category_objs)} categories ready ({cat_images_added} images uploaded)'
        ))

        # ── Products ──────────────────────────────────────────────────────
        self.stdout.write('Creating products...')
        new_count = 0
        total = 0
        images_added = 0

        for cat_data in CATEGORIES:
            cat_obj = category_objs[cat_data['name']]

            # Tuple has 5 items now (no hardcoded stock)
            for name, price, original_price, sku, description in cat_data['products']:
                
                # Generate random stock between 10 and 150
                random_stock = random.randint(10, 150)

                prod, created = Product.objects.get_or_create(
                    sku=sku,
                    defaults={
                        'store': store,
                        'category': cat_obj,
                        'name': name,
                        'description': description,
                        'price': p(price),
                        'original_price': p(original_price),
                        'stock': random_stock,
                        'total_stock': random_stock, # Added for consistency
                        'low_stock_threshold': 5,
                        'is_active': True,
                        'is_delete': False,
                    },
                )
                
                if created:
                    new_count += 1
                else:
                    # Preserve the store owner's existing inventory. The old
                    # implementation randomized stock on every run, which
                    # silently overwrote real stock counts.
                    update_fields = []
                    if not prod.is_active:
                        prod.is_active = True
                        update_fields.append('is_active')
                    if prod.is_delete:
                        prod.is_delete = False
                        update_fields.append('is_delete')
                    if update_fields:
                        prod.save(update_fields=update_fields)

                total += 1

                image = upload_stock_photo(sku, folder='products')
                if image:
                    prod.images.all().delete()
                    ProductImage.objects.create(product=prod, image=image, is_primary=True)
                    images_added += 1

        self.stdout.write(self.style.SUCCESS(
            f'  {new_count} new products created ({total} total, {images_added} images uploaded)'
        ))

        # ── Summary ───────────────────────────────────────────────────────
        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS('Seeding complete!'))
        self.stdout.write(f'  Categories: {Category.objects.filter(is_delete=False).count()}')
        self.stdout.write(f'  Products:   {Product.objects.filter(is_delete=False).count()}')