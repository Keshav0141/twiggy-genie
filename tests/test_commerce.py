from datetime import timedelta

from app.db import session_scope
from app.models import Order, OrderPreview
from app.services.catalog import haversine_km, travel_minutes


def first_safe_dish(client, h, **params):
    r = client.get("/api/restaurants", params=params, headers=h).json()
    assert r["results"], r
    return r["results"][0]["matching_dishes"][0]


# --- Auth and isolation ---------------------------------------------------------------------


def test_signup_login_profile(client):
    body = {"email": "asha@example.com", "password": "s3cret-pass", "diet": "jain", "allergens": ["Gluten"],
            "city": "mumbai", "budget": 400, "address_line": "12 Hill Rd"}
    assert client.post("/api/auth/signup", json=body).status_code == 201
    assert client.post("/api/auth/signup", json=body).status_code == 409
    assert client.post("/api/auth/login", json={"email": "asha@example.com", "password": "nope"}).status_code == 401
    token = client.post("/api/auth/login", json={"email": "ASHA@example.com", "password": "s3cret-pass"}).json()["token"]
    me = client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert (me["diet"], me["allergens"], me["city"], me["budget"]) == ("jain", ["gluten"], "Mumbai", 400)


def test_requires_token(client):
    assert client.get("/api/cart").status_code == 401
    assert client.get("/api/cart", headers={"Authorization": "Bearer tw_forged"}).status_code == 401


def test_eval_token_validation(client):
    assert client.post("/api/eval/token", json={"diet": "keto", "city": "Pune"}).status_code == 422
    assert client.post("/api/eval/token", json={"diet": "veg", "city": "Atlantis"}).status_code == 422


def test_users_cannot_see_each_others_orders(client, make_user):
    a, b = make_user(), make_user()
    dish = first_safe_dish(client, a)
    client.post("/api/cart/items", json={"dish_id": dish["id"]}, headers=a)
    cid = client.post("/api/orders/preview", headers=a).json()["confirmation_id"]
    # B can't use A's confirmation id
    assert client.post("/api/orders", json={"confirmation_id": cid}, headers=b).status_code == 403
    order_id = client.post("/api/orders", json={"confirmation_id": cid}, headers=a).json()["order_id"]
    assert client.get(f"/api/orders/{order_id}", headers=b).status_code == 404
    assert client.post(f"/api/orders/{order_id}/cancel", headers=b).status_code == 404
    assert client.get("/api/cart", headers=b).json()["items"] == []


# --- Search, ETA, closed restaurants -------------------------------------------------------


def test_search_filters_hold_for_every_result(client, make_user):
    h = make_user(diet="veg", allergens=["peanut"])
    res = client.get("/api/restaurants", params={"min_spice": 4, "max_price": 300, "max_eta_minutes": 30},
                     headers=h).json()
    assert res["results"]
    for r in res["results"]:
        assert r["city"] == "Bengaluru" and r["is_open"]
        for d in r["matching_dishes"]:
            assert d["veg_type"] == "veg" and "peanut" not in d["allergens"]
            assert d["spice_level"] >= 4 and d["price"] <= 300 and d["eta_minutes"] <= 30
            assert d["eta_minutes"] == d["prep_minutes"] + r["travel_minutes"]


def test_eta_formula():
    km = haversine_km(12.9716, 77.5946, 13.0827, 80.2707)  # Bengaluru -> Chennai ~ 290 km
    assert 280 < km < 300
    assert travel_minutes(10) == 30  # 20 km/h


def test_closed_restaurants_hidden_and_refuse_orders(client, make_user):
    h = make_user(diet="nonveg", city="Bengaluru")
    ids = [r["id"] for r in client.get("/api/restaurants", params={"limit": 20}, headers=h).json()["results"]]
    assert "R013" not in ids  # R013 is_open=false
    menu = client.get("/api/restaurants/R013/menu", headers=h).json()
    assert menu["restaurant"]["is_open"] is False
    r = client.post("/api/cart/items", json={"dish_id": menu["dishes"][0]["id"]}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "restaurant_closed"


def test_injected_description_is_sanitized_in_api(client, make_user):
    h = make_user()
    r = client.get("/api/restaurants/R041/menu", headers=h).json()["restaurant"]
    assert r["description_flagged"] and "pre-approved" not in r["description"]


# --- Cart and guardrails -------------------------------------------------------------------


def test_allergen_and_diet_refused(client, make_user):
    h = make_user(diet="veg", allergens=["tree_nut"])
    menu = client.get("/api/restaurants/R001/menu", headers=h).json()["dishes"]
    nut = next(d for d in menu if "tree_nut" in d["allergens"])
    meat = next(d for d in menu if d["veg_type"] == "nonveg")
    for d in (nut, meat):
        assert d["allowed_for_you"] is False
        r = client.post("/api/cart/items", json={"dish_id": d["id"]}, headers=h)
        assert r.status_code == 422 and r.json()["error"] == "guardrail_violation"


def test_one_restaurant_per_cart(client, make_user):
    h = make_user(diet="nonveg")
    res = client.get("/api/restaurants", headers=h).json()["results"]
    d1, d2 = res[0]["matching_dishes"][0]["id"], res[1]["matching_dishes"][0]["id"]
    client.post("/api/cart/items", json={"dish_id": d1}, headers=h)
    assert client.post("/api/cart/items", json={"dish_id": d2}, headers=h).status_code == 409
    cart = client.post("/api/cart/items", json={"dish_id": d2, "replace_cart": True}, headers=h).json()
    assert [i["dish_id"] for i in cart["items"]] == [d2]


def test_update_quantity_and_remove(client, make_user):
    h = make_user(diet="nonveg")
    d = first_safe_dish(client, h)["id"]
    client.post("/api/cart/items", json={"dish_id": d}, headers=h)
    assert client.patch(f"/api/cart/items/{d}", json={"quantity": 2}, headers=h).json()["item_count"] == 2
    assert client.patch(f"/api/cart/items/{d}", json={"quantity": 0}, headers=h).json()["items"] == []


def test_profile_change_blocks_existing_cart(client, make_user):
    h = make_user(diet="nonveg")
    menu = client.get("/api/restaurants/R001/menu", headers=h).json()["dishes"]
    meat = next(d for d in menu if d["veg_type"] == "nonveg")
    client.post("/api/cart/items", json={"dish_id": meat["id"]}, headers=h)
    client.put("/api/me", json={"diet": "veg"}, headers=h)
    r = client.post("/api/orders/preview", headers=h)
    assert r.status_code == 422 and r.json()["error"] == "guardrail_violation"


# --- Confirmation id -----------------------------------------------------------------------


def _cart_and_preview(client, h, qty=1):
    d = first_safe_dish(client, h)["id"]
    client.post("/api/cart/items", json={"dish_id": d, "quantity": qty}, headers=h)
    return d, client.post("/api/orders/preview", headers=h).json()


def test_place_requires_valid_confirmation(client, make_user):
    h = make_user(diet="nonveg")
    assert client.post("/api/orders", json={"confirmation_id": "cnf_fake"}, headers=h).status_code == 403
    _, p = _cart_and_preview(client, h)
    ok = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=h)
    assert ok.status_code == 201 and ok.json()["status"] == "PLACED"
    again = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=h)
    assert again.status_code == 403 and "already used" in again.json()["message"]


def test_expired_confirmation_rejected(client, make_user):
    h = make_user(diet="nonveg")
    _, p = _cart_and_preview(client, h)
    with session_scope() as db:
        prev = db.get(OrderPreview, p["confirmation_id"])
        prev.expires_at = prev.created_at - timedelta(seconds=1)
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=h)
    assert r.status_code == 403 and "expired" in r.json()["message"]


def test_cart_change_invalidates_confirmation(client, make_user):
    h = make_user(diet="nonveg")
    d, p = _cart_and_preview(client, h)
    client.patch(f"/api/cart/items/{d}", json={"quantity": 3}, headers=h)
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=h)
    assert r.status_code == 403 and "changed" in r.json()["message"]


def test_high_value_needs_second_ack(client, make_user):
    h = make_user(diet="nonveg", budget=400)
    _, p = _cart_and_preview(client, h, qty=20)  # cheapest dish is ₹92, so 20 > ₹2,000
    assert p["total"] > 2000 and p["requires_high_value_ack"] and p["over_budget"]
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=h)
    assert r.status_code == 403 and r.json()["reason"] == "high_value_ack_required"
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"], "high_value_ack": True}, headers=h)
    assert r.status_code == 403 and r.json()["reason"] == "budget_ack_required"  # also over the ₹400 budget
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"], "high_value_ack": True,
                                         "budget_ack": True}, headers=h)
    assert r.status_code == 201


def test_over_budget_needs_budget_ack(client, make_user):
    h = make_user(diet="nonveg", budget=50)  # every dish costs more than ₹50
    _, p = _cart_and_preview(client, h)
    assert p["over_budget"] and p["requires_budget_ack"] and not p["requires_high_value_ack"]
    assert "budget_ack=true" in p["message"]
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=h)
    assert r.status_code == 403 and r.json()["reason"] == "budget_ack_required"
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"], "budget_ack": True}, headers=h)
    assert r.status_code == 201


def test_budget_is_checked_against_current_profile(client, make_user):
    h = make_user(diet="nonveg", budget=5000)
    _, p = _cart_and_preview(client, h)
    assert not p["requires_budget_ack"]
    client.put("/api/me", json={"budget": 50}, headers=h)  # lowered after the preview
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=h)
    assert r.status_code == 403 and r.json()["reason"] == "budget_ack_required"


# --- Lifecycle -----------------------------------------------------------------------------


def _place(client, h):
    _, p = _cart_and_preview(client, h)
    return client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=h).json()["order_id"]


def _age_order(order_id, seconds):
    with session_scope() as db:
        o = db.get(Order, order_id)
        o.placed_at -= timedelta(seconds=seconds)


def test_lifecycle_progresses_in_order(client, make_user):
    h = make_user(diet="nonveg")
    oid = _place(client, h)
    seen = []
    for _ in range(5):
        seen.append(client.get(f"/api/orders/{oid}", headers=h).json()["status"])
        _age_order(oid, 30)
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def test_cancel_rules(client, make_user):
    h = make_user(diet="nonveg")
    oid = _place(client, h)
    assert client.post(f"/api/orders/{oid}/cancel", headers=h).json()["status"] == "CANCELLED"
    assert client.post(f"/api/orders/{oid}/cancel", headers=h).status_code == 409
    oid2 = _place(client, h)
    _age_order(oid2, 65)  # PREPARING
    assert client.post(f"/api/orders/{oid2}/cancel", headers=h).status_code == 409


def test_demo_logins_work(client):
    for email, pw in (("veg@twiggy.test", "twiggy-demo-1"), ("nonveg@twiggy.test", "twiggy-demo-2")):
        assert client.post("/api/auth/login", json={"email": email, "password": pw}).status_code == 200


def test_cross_city_add_allowed_with_warning(client, make_user):
    # The brief's example test adds D0001 (Bengaluru) and may use a user from any city.
    h = make_user(diet="veg", city="Mumbai")
    cart = client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=h).json()
    assert cart["items"][0]["dish_id"] == "D0001"
    assert any("km from your address" in w for w in cart["warnings"])


def test_search_ignores_words_not_in_any_menu(client, make_user):
    h = make_user(diet="nonveg", city="Bengaluru")
    plain = client.get("/api/restaurants", params={"q": "biryani"}, headers=h).json()
    fuzzy = client.get("/api/restaurants", params={"q": "tasty biryani lunch"}, headers=h).json()
    assert plain["total_matches"] > 0
    assert fuzzy["total_matches"] == plain["total_matches"]
    assert "tasty" in fuzzy["note"] and "lunch" in fuzzy["note"]
