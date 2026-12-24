"""Group orders: friends join by link, each dish is checked against the person who picked it, and
only the host can place, through the same confirmation gate as a normal order."""

from datetime import timedelta

import pytest

from app.db import session_scope
from app.genie.context import usual_order
from app.models import GroupOrder


@pytest.fixture
def group(client, make_user):
    """A veg host's open group order at a restaurant that also serves non-veg food."""

    def _make(**profile):
        host = make_user(**{"diet": "veg", "budget": 100000, **profile})
        for r in client.get("/api/restaurants", params={"limit": 20}, headers=host).json()["results"]:
            menu = client.get(f"/api/restaurants/{r['id']}/menu", headers=host).json()["dishes"]
            meat = [d for d in menu if d["veg_type"] == "nonveg"]
            veg = [d for d in menu if d["allowed_for_you"]]
            if r["is_open"] and meat and veg:
                break
        else:
            pytest.fail("no restaurant serves both")
        client.post("/api/cart/items", json={"dish_id": veg[0]["id"]}, headers=host)
        g = client.post("/api/groups", headers=host)
        assert g.status_code == 201, g.text
        return host, f"/api/groups/{g.json()['code']}", veg, meat

    return _make


def join(client, url, name, **rules):
    r = client.post(f"{url}/members", json={"name": name, **rules})
    assert r.status_code == 201, r.text
    return {"X-Group-Key": r.json()["member_key"]}


def put(client, url, dish, headers, n=1):
    return client.put(f"{url}/items/{dish['id']}", json={"quantity": n}, headers=headers)


def place(client, url, host, cid, **acks):
    return client.post(f"{url}/orders", json={"confirmation_id": cid, **acks}, headers=host)


def test_full_group_order(client, group):
    host, url, veg, meat = group()
    assert client.get("/api/cart", headers=host).json()["items"] == []  # moved into the group
    ravi = join(client, url, "Ravi", diet="nonveg")
    assert put(client, url, meat[0], ravi, 2).status_code == 200  # fine for Ravi, though the host is veg
    assert put(client, url, veg[0], ravi).status_code == 200  # same dish as the host

    p = client.post(f"{url}/preview", headers=host).json()
    lines = {i["dish_id"]: i["quantity"] for i in p["items"]}
    assert lines == {veg[0]["id"]: 2, meat[0]["id"]: 2}
    assert p["total"] == 2 * veg[0]["price"] + 2 * meat[0]["price"]

    order = place(client, url, host, p["confirmation_id"], high_value_ack=True)
    assert order.status_code == 201 and order.json()["total"] == p["total"]
    assert "Ravi" not in order.text  # guest-typed names never reach order rows
    seen = client.get(url, headers=ravi).json()
    assert seen["status"] == "placed" and seen["order_status"] == "PLACED" and seen["order_id"] is None
    assert put(client, url, veg[0], ravi).status_code == 409
    assert place(client, url, host, p["confirmation_id"], high_value_ack=True).status_code == 409


def test_each_dish_is_checked_against_the_person_who_picked_it(client, group):
    host, url, veg, meat = group()
    assert put(client, url, meat[0], host).status_code == 422
    risky = next(d for d in veg if d["allergens"])
    allergic = join(client, url, "Meera", diet="veg", allergens=risky["allergens"])
    assert put(client, url, risky, allergic).json()["error"] == "guardrail_violation"
    menu = client.get(f"{url}/menu", headers=allergic).json()
    assert menu["hidden_count"] > 0
    assert all(d["veg_type"] == "veg" and not set(d["allergens"]) & set(risky["allergens"]) for d in menu["dishes"])


def test_host_profile_change_is_caught_at_preview(client, group):
    host, url, veg, _ = group()
    risky = next(d for d in veg if d["allergens"])
    put(client, url, risky, host)
    client.put("/api/me", json={"allergens": risky["allergens"]}, headers=host)
    assert client.post(f"{url}/preview", headers=host).status_code == 422


def test_any_edit_invalidates_the_preview(client, group):
    host, url, veg, _ = group()
    ravi = join(client, url, "Ravi")
    cid = client.post(f"{url}/preview", headers=host).json()["confirmation_id"]
    put(client, url, veg[1], ravi)
    assert place(client, url, host, cid).status_code == 403
    fresh = client.post(f"{url}/preview", headers=host).json()["confirmation_id"]
    assert place(client, url, host, fresh, high_value_ack=True).status_code == 201


def test_group_and_cart_previews_are_not_interchangeable(client, group):
    host, url, veg, _ = group()
    group_cid = client.post(f"{url}/preview", headers=host).json()["confirmation_id"]
    acks = {"high_value_ack": True, "budget_ack": True}
    assert client.post("/api/orders", json={"confirmation_id": group_cid, **acks}, headers=host).status_code == 403
    client.post("/api/cart/items", json={"dish_id": veg[0]["id"]}, headers=host)
    cart_cid = client.post("/api/orders/preview", headers=host).json()["confirmation_id"]
    assert place(client, url, host, cart_cid, **acks).status_code == 403


def test_budget_and_high_value_need_the_host_to_agree(client, group):
    host, url, veg, _ = group()
    ravi = join(client, url, "Ravi")
    put(client, url, veg[0], ravi, 2001 // veg[0]["price"] + 1)
    client.put("/api/me", json={"budget": 100}, headers=host)
    p = client.post(f"{url}/preview", headers=host).json()
    assert p["requires_high_value_ack"] and p["requires_budget_ack"]
    assert place(client, url, host, p["confirmation_id"]).json()["reason"] == "high_value_ack_required"
    r = place(client, url, host, p["confirmation_id"], high_value_ack=True)
    assert r.json()["reason"] == "budget_ack_required"
    assert place(client, url, host, p["confirmation_id"], high_value_ack=True, budget_ack=True).status_code == 201


def test_only_the_host_can_preview_place_or_cancel(client, make_user, group):
    host, url, _, _ = group()
    ravi, stranger = join(client, url, "Ravi"), make_user()
    cid = client.post(f"{url}/preview", headers=host).json()["confirmation_id"]
    for who, status in ((ravi, 401), (stranger, 404)):
        assert client.post(f"{url}/preview", headers=who).status_code == status
        assert place(client, url, who, cid).status_code == status
        assert client.delete(url, headers=who).status_code == status


def test_link_holders_need_to_join_and_edit_only_their_own_picks(client, make_user, group):
    host, url, veg, _ = group(allergens=["shellfish"])
    seen = client.get(url)
    assert seen.json()["joined"] is False
    assert not any(w in seen.text for w in ("eval_", "shellfish", "address"))  # nothing private about the host
    assert client.get(f"{url}/menu").status_code == 401
    assert put(client, url, veg[0], {}).status_code == 401
    assert put(client, url, veg[0], {"X-Group-Key": "guess"}).status_code == 401
    ravi = join(client, url, "Ravi")
    assert put(client, url, veg[0], ravi, 0).status_code == 200  # not Ravi's: the host keeps it
    assert client.get(url).json()["members"][0]["items"][0]["dish_id"] == veg[0]["id"]
    assert client.post(f"{url}/members", json={"name": " ravi "}).status_code == 409
    assert client.get("/api/groups/nope").status_code == 404


def test_other_restaurants_dishes_are_refused(client, group):
    host, url, veg, _ = group()
    rid = client.get(url).json()["restaurant_id"]
    other = next(r for r in client.get("/api/restaurants", headers=host).json()["results"] if r["id"] != rid)
    assert put(client, url, other["matching_dishes"][0], host).status_code == 409


def test_one_open_group_per_host_and_cancel_closes_it(client, make_user, group):
    host, url, veg, _ = group()
    assert client.get("/api/groups/current", headers=host).json()["code"] in url
    client.post("/api/cart/items", json={"dish_id": veg[0]["id"]}, headers=host)
    assert client.post("/api/groups", headers=host).status_code == 409
    assert client.delete(url, headers=host).json()["status"] == "cancelled"
    assert client.get("/api/groups/current", headers=host).json() is None
    assert client.post(f"{url}/members", json={"name": "Late"}).status_code == 409
    assert client.post("/api/groups", headers=make_user()).status_code == 409  # empty cart


def test_expired_group_is_closed(client, group):
    host, url, veg, _ = group()
    with session_scope() as db:
        g = db.get(GroupOrder, url.rsplit("/", 1)[1])
        g.expires_at -= timedelta(days=1)
    assert client.get(url).json()["status"] == "expired"
    assert put(client, url, veg[0], host).status_code == 409


def test_group_orders_do_not_become_the_hosts_usual(client, group):
    host, url, _, _ = group()
    cid = client.post(f"{url}/preview", headers=host).json()["confirmation_id"]
    assert place(client, url, host, cid).status_code == 201
    assert usual_order(client.get("/api/me", headers=host).json()["user_id"]) is None


def test_group_page_is_served(client):
    assert "group.js" in client.get("/g/anything").text
