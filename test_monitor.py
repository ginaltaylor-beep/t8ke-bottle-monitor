from copy import deepcopy
import json
import unittest
from monitor import compare, get_catalog, storefront_config, event_message, send_push, MonitorError

DATE = "2026-12-24"
EMPTY = {"version": 1, "initialized": False, "products": {}}
CONFIG = """
<script>var client = ShopifyBuy.buildClient({
  domain: 'shared-pour.myshopify.com',
  storefrontAccessToken: 'test-public-token-0123456',
}); ui.createComponent('collection', { id: '123' });</script>
"""

def bottle(n, title, available=True, price="99.99"):
    id = f"gid://shopify/Product/{n}"
    return {"id": id, "title": title, "availableForSale": available,
            "priceRange": {"minVariantPrice": {"amount": price, "currencyCode": "USD"},
                           "maxVariantPrice": {"amount": price, "currencyCode": "USD"}}}

def cat(*items):
    return {row["id"]: row for row in items}

class MonitorTests(unittest.TestCase):
    def test_baseline_is_silent_and_repeat_unchanged(self):
        a = bottle(1, "Existing")
        baseline, events = compare(EMPTY, cat(a), DATE)
        self.assertFalse(events)
        same, events = compare(baseline, cat(a), DATE)
        self.assertEqual(same, baseline)
        self.assertFalse(events)

    def test_new_available_alerts_once(self):
        a, b = bottle(1, "Existing"), bottle(2, "New")
        baseline, _ = compare(EMPTY, cat(a), DATE)
        new, events = compare(baseline, cat(a, b), DATE)
        self.assertEqual(events, [("NEW RELEASE", b)])
        self.assertEqual(compare(new, cat(a, b), DATE)[1], [])
        self.assertIn("$99.99", event_message(events)[1])

    def test_new_sold_out_alerts_when_first_available(self):
        a, b = bottle(1, "Existing"), bottle(2, "Not released", False)
        s, _ = compare(EMPTY, cat(a), DATE)
        s, events = compare(s, cat(a, b), DATE)
        self.assertEqual(events, [])
        b["availableForSale"] = True
        self.assertEqual(compare(s, cat(a, b), DATE)[1], [("NEW RELEASE", b)])

    def test_restock_and_relisted(self):
        a, b = bottle(1, "Existing"), bottle(2, "Second")
        s, _ = compare(EMPTY, cat(a, b), DATE)
        sold_out = deepcopy(b)
        sold_out["availableForSale"] = False
        for catalog in (cat(a, sold_out), cat(a)):
            state, events = compare(s, catalog, DATE)
            self.assertEqual(events, [])
            self.assertEqual(compare(state, cat(a, b), DATE)[1], [("RESTOCK", b)])

    def test_price_change_not_alert(self):
        a = bottle(1, "Existing")
        s, _ = compare(EMPTY, cat(a), DATE)
        b = bottle(1, "Existing", price="79.99")
        self.assertEqual(compare(s, cat(b), DATE)[1], [])

    def test_heartbeat(self):
        a = bottle(1, "Existing")
        s, _ = compare(EMPTY, cat(a), DATE)
        self.assertEqual(compare(s, cat(a), "2026-12-25")[0], s)
        self.assertEqual(compare(s, cat(a), "2026-12-31")[0]["heartbeat"], "2026-12-31")

    def test_empty_or_corrupt_state_rejected(self):
        with self.assertRaises(MonitorError):
            compare(EMPTY, {}, DATE)
        with self.assertRaises(MonitorError):
            compare({}, cat(bottle(1, "Existing")), DATE)

    def test_parse_storefront_config(self):
        self.assertEqual(storefront_config(CONFIG)[2], "gid://shopify/Collection/123")
        with self.assertRaises(MonitorError):
            storefront_config(CONFIG.replace("shared-pour.myshopify.com", "other.example"))

    def test_pagination(self):
        a, b = bottle(1, "Existing"), bottle(2, "New")
        def response(url, body=None, **kwargs):
            if body is None:
                return CONFIG.encode()
            cursor = body["variables"]["after"]
            page = {"nodes": [a if cursor is None else b],
                    "pageInfo": {"hasNextPage": cursor is None, "endCursor": "continue" if cursor is None else "end"}}
            return json.dumps({"data": {"collection": {"id": "gid://shopify/Collection/123", "products": page}}}).encode()
        self.assertEqual(get_catalog(response), cat(a, b))

    def test_api_failure_rejected(self):
        def response(url, body=None, **kwargs):
            if body is None:
                return CONFIG.encode()
            return b'{"errors":[{"message":"test error"}]}'
        with self.assertRaises(MonitorError):
            get_catalog(response)

    def test_push_privacy_and_click(self):
        def response(url, *,body,**kwargs):
            self.assertEqual(url, "https://ntfy.sh/")
            self.assertTrue(body["click"].startswith("https://t8ke.com/"))
            self.assertEqual(body["topic"], "a"*32)
            self.assertEqual(kwargs["retries"], 0)
            return b'{"event":"message"}'
        send_push("a"*32,"Test","Test",response)

if __name__ == "__main__":
    unittest.main()
