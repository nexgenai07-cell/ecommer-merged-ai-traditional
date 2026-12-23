"""
Phase 0: tools ko agents ke groups mein baantna (chat/services/agents/registry.py).

Usool:
  * Har tool EXACTLY ek agent ka hai (check_agents command isay jaanchta hai).
  * Tool ke NAAM yahan likhe hain (ek jagah). Asli schema maujooda specs se aate hain
    (ecommerce_agent.TOOLS, customer_cart, customer_actions, admin_actions, admin_registry),
    yani naye tools likhne nahi parte.
  * Permission Django se: current_role() admin_mode / customer_auth se nikalta hai, router ya model se nahi.
    schemas_for(agent, role) role allowed na ho to PermissionError deta hai: yani router galat label bhi de
    to agent ko tools milte hi nahi.

Tool ki 4 qismein (loop ke liye):
  read          : seedha chalta hai, natija model ko wapas jata hai.
  direct_write  : customer ke apne cart/wishlist ke kaam. Maujooda code inhein seedha chalata hai
                  (customer_cart.py), isi liye yahan bhi. Loop inke baad ruk jata hai.
  proposal      : customer ke request_* tools: kuch nahi badalte, sirf pending + preview (/confirm ke baad kaam).
  admin_write   : admin ke badlav: loop ke andar kabhi nahi chalte, admin_actions.propose_many() se pending banta hai.
"""
from dataclasses import dataclass

GUEST, LINKED, ADMIN = "guest", "linked", "admin"
ROLES = (GUEST, LINKED, ADMIN)
READ, DIRECT_WRITE, PROPOSAL, ADMIN_WRITE = "read", "direct_write", "proposal", "admin_write"
WRITE_KINDS = (DIRECT_WRITE, PROPOSAL, ADMIN_WRITE)


class AgentPermissionError(PermissionError):
    pass


@dataclass(frozen=True)
class Group:
    name: str
    roles: tuple
    doc: str
    read: tuple = ()
    direct_write: tuple = ()
    proposal: tuple = ()
    admin_write: tuple = ()

    def names(self):
        return self.read + self.direct_write + self.proposal + self.admin_write

    def kind_of(self, tool):
        for kind in (READ, DIRECT_WRITE, PROPOSAL, ADMIN_WRITE):
            if tool in getattr(self, kind):
                return kind
        return None


# ------------------------------------------------------------------ CUSTOMER SIDE (guest bhi catalog dekh sakta hai)
CATALOG = Group(
    "catalog", (GUEST, LINKED, ADMIN),
    "Products, categories, suggestions, product reviews (public), store ka naam / contact. Har koi (admin bhi) istemal kar sakta hai.",
    read=("search_products", "get_product", "list_categories", "suggest_products", "get_product_reviews"),
)
ORDERS = Group(
    "orders", (LINKED,),
    "Link kiye hue customer ke apne orders, tracking, returns; cancel/return sirf proposal.",
    read=("list_my_orders", "get_my_order", "track_my_order", "get_my_returns"),
    proposal=("request_order_cancellation", "request_return"),
)
CHECKOUT = Group(
    "checkout", (LINKED,),
    "Cart, wishlist, coupon, checkout ki request (checkout sirf proposal).",
    read=("get_cart", "get_wishlist", "get_checkout_prefill", "get_my_profile", "check_coupon"),
    direct_write=("add_to_cart", "update_cart_item", "remove_cart_item", "clear_cart", "apply_coupon",
                  "remove_coupon", "add_to_wishlist", "remove_from_wishlist", "clear_wishlist"),
    proposal=("request_checkout",),
)
CUSTOMER_SUPPORT = Group(
    "customer_support", (LINKED,),
    "Link kiye hue customer ki complaints, reviews, saved addresses, naam badalna (sab likhne wale kaam sirf proposal).",
    read=("get_my_complaints", "get_complaint_messages", "get_my_addresses"),
    proposal=("request_complaint", "request_complaint_reply", "request_review", "request_review_edit",
              "request_review_delete", "request_address_add", "request_address_edit", "request_address_delete",
              "request_address_default", "request_name_change"),
)

# ------------------------------------------------------------------ ADMIN SIDE (sirf verified admin session)
ADMIN_INVENTORY = Group(
    "admin_inventory", (ADMIN,),
    "Products, categories, stock, images, variants.",
    # list_categories: public read tool, catalog ke saath SHARED (SHARED_READ). Iske baghair admin "kitni categories hain" ka jawab
    # sirf list_products ke ek page se andaza lagata tha.
    read=("get_low_stock_products", "list_products", "list_product_variants", "list_product_images", "list_categories",
          "get_category_product_counts"),
    admin_write=("adjust_product_stock", "update_product", "create_category", "create_product", "delete_product",
                 "delete_category", "update_category", "set_primary_product_image", "update_product_image",
                 "delete_product_image", "bulk_delete_products", "bulk_delete_categories",
                 "bulk_adjust_product_stock", "bulk_update_products",
                 "create_product_variant", "update_product_variant", "delete_product_variant", "adjust_variant_stock"),
)
ADMIN_ORDERS = Group(
    "admin_orders", (ADMIN,),
    "Orders, customers, returns, complaints, QR payments.",
    read=("list_admin_orders", "filter_admin_orders", "get_admin_order_details", "list_admin_customers",
          "get_admin_customer_details", "list_returns", "get_return_details", "list_complaints",
          "get_complaint_details", "get_open_complaints_count", "admin_list_pending_qr_payments",
          "admin_list_qr_payments", "admin_get_qr_payment_stats", "admin_get_payment_qr_image"),
    admin_write=("admin_update_order_status", "admin_reinstate_order", "admin_update_return_status",
                 "admin_update_complaint_status", "admin_respond_to_complaint", "admin_approve_qr_payment",
                 "admin_reject_qr_payment", "admin_bulk_approve_qr_payments", "admin_bulk_reject_qr_payments",
                 "admin_delete_payment_qr_image"),
)
ADMIN_ANALYTICS = Group(
    "admin_analytics", (ADMIN,),
    "Reports aur dashboard (sirf padhna).",
    read=("get_dashboard_summary", "get_sales_report", "get_revenue_report", "get_profit_report",
          "get_orders_analytics", "get_best_selling_products", "get_low_performing_products",
          "get_customer_growth", "get_inventory_alerts", "list_customer_behavior", "export_analytics_csv"),
)
ADMIN_STORE = Group(
    "admin_store", (ADMIN,),
    "Discounts, reviews ki moderation, notifications, store settings.",
    read=("list_discounts", "get_discount", "check_discount_code", "list_admin_product_reviews",
          "list_notifications", "get_notification", "get_my_store"),
    admin_write=("create_discount", "update_discount", "delete_discount", "bulk_delete_discounts",
                 "moderate_product_review", "send_notification", "mark_notification_read",
                 "mark_all_notifications_read", "update_store_settings"),
)

# Step 3a: login customer apna data DEKH sakta hai. Sirf read, koi badlav nahi.
MY_ACCOUNT = Group(
    "my_account", (LINKED,),
    "Login customer ke apne orders, tracking, returns, complaints, cart aur wishlist (sirf padhna).",
    read=("list_my_orders", "get_my_order", "track_my_order", "list_returns", "list_complaints",
          "get_cart", "get_wishlist"),
)

# Step 4a: admin sirf DEKH sakta hai.
ADMIN_READ = Group(
    "admin_read", (ADMIN,),
    "Admin ke reports, orders, payments, stock, returns, complaints, customers (sirf padhna).",
    read=("filter_admin_orders", "get_admin_order_details", "admin_list_pending_qr_payments",
          "get_low_stock_products", "get_dashboard_summary", "get_sales_report", "get_revenue_report",
          "get_profit_report", "get_best_selling_products", "list_admin_customers", "list_returns",
          "list_complaints", "get_open_complaints_count"),
)

# Ye PUBLIC read tools ek se zyada agents me ho sakte hain (check_agents "ek se zyada agents me" me inhe nahi ginta).
# Sirf READ aur sirf public data: koi badlav wala ya role-nigran tool yahan nahi aa sakta.
SHARED_READ = frozenset({"list_categories"})

AGENTS = {g.name: g for g in (
    CATALOG, ORDERS, CHECKOUT, CUSTOMER_SUPPORT, ADMIN_INVENTORY, ADMIN_ORDERS, ADMIN_ANALYTICS, ADMIN_STORE, MY_ACCOUNT, ADMIN_READ)}

# Shuru mein sirf 3 agents (PDF ka faisla); ab ek ek karke baqi bhi chalu ho rahe hain (checkout, admin_analytics, admin_orders, admin_store, customer_support: chalu: sab 8).
# Jo agent is list mein nahi, uske labels par router ko purana raasta dena hai.
ENABLED_AGENTS = {"catalog", "orders", "checkout", "admin_inventory", "admin_analytics", "admin_orders", "admin_store", "customer_support"}


# Wo read tools jin ke natije me id/number milta hai jo agle tool ka argument ban sakta hai (loop ka doosra chakkar
# sirf inke baad hi mumkin hai; loop.py ka gate yahi dekhta hai).
FINDER_TOOLS = frozenset({
    "search_products", "suggest_products", "list_products", "get_low_stock_products",
    "list_my_orders", "get_my_returns", "list_admin_orders", "filter_admin_orders", "list_admin_customers",
    "list_returns", "list_complaints", "list_discounts",
    # admin_orders: "sab pending payments approve kar do" = pehle list, phir har order ka number le kar badlav
    "admin_list_pending_qr_payments", "admin_list_qr_payments",
    # admin_store: "sab pending reviews approve kar do" / "ye discounts delete kar do" = pehle list, phir badlav
    "list_admin_product_reviews", "list_notifications",
    # customer_support: "meri complaint pe reply" / "address delete kar do" = pehle list, phir uski id / number le kar proposal
    "get_my_complaints", "get_my_addresses",
})


# ------------------------------------------------------------------ helpers (Django ke baghair chalte hain)
def all_assigned():
    """Saare (tool, agent) joday: duplicates ki jaanch ke liye list (set nahi)."""
    return [(t, g.name) for g in AGENTS.values() for t in g.names()]


def agent_of(tool):
    for g in AGENTS.values():
        if tool in g.names():
            return g.name
    return None


def kind_of(tool):
    a = agent_of(tool)
    return AGENTS[a].kind_of(tool) if a else None


def is_enabled(agent):
    return agent in ENABLED_AGENTS


def allowed(agent, role):
    return agent in AGENTS and role in AGENTS[agent].roles


def tool_names(agent):
    return AGENTS[agent].names()


# ------------------------------------------------------------------ schemas (is project me)
def schemas_for(agent, role):
    """Agent ke tools ke schemas. Role allowed na ho to AgentPermissionError."""
    from .schemas import SCHEMAS
    if agent not in AGENTS:
        raise KeyError(f"unknown agent '{agent}'")
    if not allowed(agent, role):
        raise AgentPermissionError(f"agent '{agent}' role '{role}' ke liye band hai")
    return [SCHEMAS[n] for n in tool_names(agent) if n in SCHEMAS]
