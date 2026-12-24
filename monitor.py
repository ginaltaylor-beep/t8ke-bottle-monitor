"""Read the public T8KE storefront collection and notify on new availability."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PAGE_URL = "https://t8ke.com/private-selections/purchase-t8ke-releases/"
SHOP_DOMAIN = "shared-pour.myshopify.com"
API_VERSION = "2026-10"
NTFY_URL = "https://ntfy.sh/"
STATE_PATH = Path(__file__).with_name("state.json")
HEALTH_PATH = Path(__file__).with_name("health.json")
ACTIONS_URL = "https://github.com/ginaltaylor-beep/t8ke-bottle-monitor/actions"
MAX_PAGES = 50
QUERY = """
query T8keCollection($id: ID!, $after: String) {
  collection(id: $id) {
    id
    products(first: 50, after: $after) {
      nodes {
        id
        title
        availableForSale
        priceRange {
          minVariantPrice { amount currencyCode }
          maxVariantPrice { amount currencyCode }
        }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""


class MonitorError(Exception):
    pass


class SiteBackoff(MonitorError):
    """The site requested a pause or rejected automated access."""
    def __init__(self, status, retry_after=None, now=None):
        now = time.time() if now is None else now
        minimum = 1800 if status == 429 else 3600 if status in {401, 403, 430} else 300
        delay = minimum
        if retry_after:
            try:
                delay = max(delay, int(retry_after))
            except (ValueError, TypeError):
                try:
                    deadline = parsedate_to_datetime(retry_after)
                    if deadline.tzinfo is None:
                        deadline = deadline.replace(tzinfo=timezone.utc)
                    delay = max(delay, deadline.timestamp() - now)
                except (ValueError, TypeError, OverflowError):
                    pass
        self.resume_at = int(now + delay + 1)
        super().__init__(f"Site rejected or throttled access (HTTP {status}).")


class ScriptReader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_script = False
        self.parts = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.in_script = True
            self.parts = []

    def handle_data(self, data):
        if self.in_script:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.in_script:
            self.scripts.append("".join(self.parts))
            self.in_script = False


def storefront_config(html):
    """Read the public Buy Button configuration from the actual purchase page."""
    reader = ScriptReader()
    reader.feed(html)
    configs = set()
    for script in reader.scripts:
        if "ShopifyBuy.buildClient" not in script:
            continue
        domain = re.search(r'''\bdomain\s*:\s*['"]([^'"]+)['"]''', script)
        token = re.search(r'''\bstorefrontAccessToken\s*:\s*['"]([^'"]+)['"]''', script)
        collection = re.search(
            r'''createComponent\(\s*['"]collection['"]\s*,\s*\{\s*id\s*:\s*['"]([0-9]+)['"]''',
            script,
        )
        if domain and token and collection:
            configs.add((domain.group(1), token.group(1), collection.group(1)))
    if len(configs) != 1:
        raise MonitorError("Could not identify one T8KE collection; catalog unchanged.")
    domain, token, collection_id = configs.pop()
    if domain != SHOP_DOMAIN or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", token):
        raise MonitorError("Storefront configuration changed; review required.")
    return domain, token, "gid://shopify/Collection/" + collection_id


def request_bytes(url, *, body=None, headers=None, retries=1):
    request_headers = {
        "User-Agent": "T8KE-availability-monitor/1.0 (read-only product availability)",
        "Accept": "application/json, text/html",
    }
    request_headers.update(headers or {})
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    req = Request(url, data=None if body is None else json.dumps(body).encode(),
                  headers=request_headers)
    for attempt in range(retries + 1):
        try:
            with urlopen(req, timeout=20) as response:
                data = response.read(8_000_001)
            if len(data) > 8_000_000:
                raise MonitorError("Unexpectedly large response.")
            return data
        except HTTPError as exc:
            is_catalog = url == PAGE_URL or url.startswith(f"https://{SHOP_DOMAIN}/")
            retry_after = (exc.headers or {}).get("Retry-After")
            if is_catalog and (exc.code in {401, 403, 429, 430}
                               or (exc.code == 503 and retry_after)):
                # Do not retry a rejection in this run. Preserve the cooldown across runs.
                raise SiteBackoff(exc.code, retry_after) from None
            if attempt < retries and exc.code in {429, 500, 502, 503, 504}:
                try:
                    delay = float(retry_after or "3")
                except (TypeError, ValueError):
                    delay = 3
                if delay > 30:
                    raise MonitorError(f"Remote service requested a longer pause (HTTP {exc.code}).") from None
                time.sleep(max(3, delay))
            else:
                raise MonitorError(f"Remote service returned HTTP {exc.code}.") from None
        except (URLError, TimeoutError, OSError):
            if attempt < retries:
                time.sleep(3)
            else:
                raise MonitorError("Remote service could not be reached.") from None
    raise MonitorError("Remote request failed.")


def get_catalog(request=request_bytes):
    html = request(PAGE_URL).decode("utf-8", errors="replace")
    domain, token, collection_id = storefront_config(html)
    endpoint = f"https://{domain}/api/{API_VERSION}/graphql.json"
    products = {}
    cursor = None
    seen_cursors = set()
    for _ in range(MAX_PAGES):
        raw = request(
            endpoint,
            body={"query": QUERY, "variables": {"id": collection_id, "after": cursor}},
            headers={"X-Shopify-Storefront-Access-Token": token},
        )
        try:
            result = json.loads(raw)
            if result.get("errors"):
                if any(isinstance(err, dict) and
                       str((err.get("extensions") or {}).get("code", "")).upper()
                       in {"THROTTLED", "RATE_LIMITED"}
                       for err in result["errors"]):
                    raise SiteBackoff(429)
                raise MonitorError("Storefront API reported an error; retaining prior state.")
            collection = result["data"]["collection"]
            if not collection or collection["id"] != collection_id:
                raise MonitorError("T8KE collection not found; retaining prior state.")
            page = collection["products"]
            for node in page["nodes"]:
                product_id = node["id"]
                if (not isinstance(product_id, str)
                        or not product_id.startswith("gid://shopify/Product/")
                        or not isinstance(node["title"], str)
                        or not node["title"].strip()
                        or type(node["availableForSale"]) is not bool
                        or product_id in products):
                    raise MonitorError("Unexpected or duplicated product data; retaining prior state.")
                products[product_id] = node
            has_next = page["pageInfo"]["hasNextPage"]
            if type(has_next) is not bool:
                raise MonitorError("Invalid pagination data.")
            if not has_next:
                if not products:
                    raise MonitorError("Collection is empty; retaining prior state for safety.")
                return products
            cursor = page["pageInfo"]["endCursor"]
            if not cursor or cursor in seen_cursors:
                raise MonitorError("Storefront pagination did not advance.")
            seen_cursors.add(cursor)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise MonitorError("Unexpected storefront response; retaining prior state.") from None
    raise MonitorError("Collection exceeded pagination limit; retaining prior state.")


def key_for(product_id):
    return sha256(product_id.encode("utf-8")).hexdigest()


def validate_state(state):
    if (not isinstance(state, dict) or state.get("version") != 1
            or type(state.get("initialized")) is not bool
            or not isinstance(state.get("products"), dict)):
        raise MonitorError("State file is missing fields or has an unsupported version.")
    for key, row in state["products"].items():
        if (not re.fullmatch(r"[0-9a-f]{64}", key)
                or not isinstance(row, dict)
                or any(type(row.get(k)) is not bool for k in ("present", "available", "ever_available"))):
            raise MonitorError("State file is invalid; refusing to replace it.")
    return state


def read_state(path=STATE_PATH):
    try:
        return validate_state(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        raise MonitorError("State file could not be read; refusing to recreate it automatically.") from None


def compare(state, catalog, today=None):
    """Return a new state and events. First successful check is a silent baseline."""
    validate_state(state)
    if not catalog:
        raise MonitorError("Empty catalog, retaining prior state.")
    today = today or datetime.now(timezone.utc).date().isoformat()
    previous = state["products"]
    updated = {
        key: {**row, "present": False, "available": False}
        for key, row in previous.items()
    }
    events = []
    for product_id, row in catalog.items():
        key = key_for(product_id)
        old = previous.get(key)
        available = row["availableForSale"]
        already_available = bool(old and old["present"] and old["available"])
        if state["initialized"] and available and not already_available:
            event_type = "RESTOCK" if old and old["ever_available"] else "NEW RELEASE"
            events.append((event_type, row))
        updated[key] = {
            "present": True,
            "available": available,
            "ever_available": bool(available or (old and old["ever_available"])),
        }
    result = {"version": 1, "initialized": True, "products": updated}
    heartbeat = state.get("heartbeat")
    try:
        due = not heartbeat or (date.fromisoformat(today) - date.fromisoformat(heartbeat)).days >= 7
    except (ValueError, TypeError):
        due = True
    result["heartbeat"] = today if due else heartbeat
    return result, events


def display_price(product):
    try:
        prices = product["priceRange"]
        low, high = prices["minVariantPrice"], prices["maxVariantPrice"]
        currency = low["currencyCode"]
        prefix = "$" if currency == "USD" else currency + " "
        if low["amount"] == high["amount"] and currency == high["currencyCode"]:
            return prefix + f"{float(low['amount']):,.2f}"
        return prefix + f"{float(low['amount']):,.2f}" + " and up"
    except (KeyError, ValueError, TypeError, OverflowError):
        return "Price not provided"


def event_message(events):
    title = "T8KE: " + (events[0][0].lower().title() if len(events) == 1 else f"{len(events)} bottles available")
    rows = [f"{kind}: {row['title']} — {display_price(row)}" for kind, row in events]
    # Stay under ntfy's message-size limit, with no broken UTF-8.
    result = []
    for row in rows:
        candidate = "\n\n".join(result + [row])
        if len(candidate.encode("utf-8")) > 3500:
            break
        result.append(row)
    if len(result) < len(rows):
        result.append(f"Plus {len(rows) - len(result)} more. Open T8KE to see the full collection.")
    return title, "\n\n".join(result)


def send_push(topic, title, message, request=request_bytes, *, priority=4, click=PAGE_URL):
    if not re.fullmatch(r"[A-Za-z0-9_-]{24,64}", topic):
        raise MonitorError("NTFY_TOPIC must be an unguessable topic of 24–64 valid characters.")
    # POST JSON to the server root so the secret topic is never part of the URL.
    # Do not automatically retry publication: a timeout may occur after delivery.
    raw = request(
        NTFY_URL,
        body={"topic": topic, "title": title, "message": message,
              "click": click, "priority": priority},
        retries=0,
    )
    try:
        result = json.loads(raw)
        if result.get("event") != "message":
            raise MonitorError("Push service did not confirm publication.")
    except (ValueError, AttributeError):
        raise MonitorError("Push service returned an unexpected response.") from None


def write_state(state, path=STATE_PATH):
    data = json.dumps(state, sort_keys=True, indent=2) + "\n"
    if path.read_text(encoding="utf-8") != data:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(path)


def run(check_only=False, send_test=False):
    topic = os.environ.get("NTFY_TOPIC", "")
    if not check_only and not topic:
        raise MonitorError("Monitor is not activated. Set NTFY_TOPIC in GitHub Actions secrets.")
    state = read_state()
    catalog = get_catalog()
    new_state, events = compare(state, catalog)
    available = sum(row["availableForSale"] for row in catalog.values())
    print(f"Catalog checked successfully: {len(catalog)} listings, {available} available.")
    if check_only:
        print(f"Dry run only: {len(events)} new availability event(s); no state written.")
        return
    if send_test:
        send_push(topic, "T8KE Monitor: test successful",
                  f"Catalog read successfully. {len(catalog)} listings; {available} available. "
                  "Tap to open the T8KE purchase page.")
        print("Test push accepted.")
    if events:
        title, message = event_message(events)
        send_push(topic, title, message)
        print(f"Push accepted for {len(events)} newly available listing(s).")
    elif not state["initialized"]:
        print("First-run baseline saved without sending an alert for existing stock.")
    else:
        print("No new availability.")
    # Only record newly available bottles after a successful push.
    write_state(new_state)


def read_health(path=HEALTH_PATH):
    try:
        health = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(health, dict)
                or type(health.get("failed", False)) is not bool
                or type(health.get("alert_sent", False)) is not bool
                or type(health.get("resume_at", 0)) is not int
                or health.get("resume_at", 0) < 0
                or not isinstance(health.get("reason", ""), str)):
            raise ValueError("invalid health state")
        return health
    except (OSError, ValueError):
        raise MonitorError("Health state could not be read; catalog checks paused for safety.") from None


def write_health(health, path=HEALTH_PATH):
    data = json.dumps(health, sort_keys=True, indent=2) + "\n"
    if path.read_text(encoding="utf-8") != data:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(path)


def pause_text(resume_at):
    try:
        return datetime.fromtimestamp(resume_at, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, OverflowError, OSError):
        return "the remote service’s requested deadline (manual review needed)"


def push_failure(topic, health, path):
    if health.get("alert_sent"):
        return
    message = health["reason"] + " The last known bottle state is preserved."
    if health.get("resume_at", 0) > time.time():
        message += f" Website requests paused until at least {pause_text(health['resume_at'])}."
    message += " Tap to review Actions; check the site manually if needed."
    try:
        send_push(topic, "T8KE Monitor: CHECK FAILED", message,
                  priority=5, click=ACTIONS_URL)
    except Exception:
        # The independent watchdog can still detect a failed workflow if ntfy is unavailable.
        print("Failure push could not be confirmed.", file=sys.stderr)
    else:
        health["alert_sent"] = True
        write_health(health, path)
        print("Failure push accepted.")


def mark_handled():
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write("handled=true\n")


def monitored_run(check_only=False, send_test=False, path=HEALTH_PATH):
    topic = os.environ.get("NTFY_TOPIC", "")
    health = read_health(path)
    now = int(time.time())
    if health.get("resume_at", 0) > now:
        print(f"Catalog check skipped: site cooldown until {pause_text(health['resume_at'])}.",
              file=sys.stderr)
        if not check_only:
            push_failure(topic, health, path)
        mark_handled()
        return 1
    try:
        run(check_only, send_test)
    except Exception as exc:
        # Only known safe messages or exception class names are logged/sent.
        reason = str(exc) if isinstance(exc, MonitorError) else f"Unexpected monitor failure ({type(exc).__name__})."
        print(f"Monitor error: {reason}", file=sys.stderr)
        if not check_only or isinstance(exc, SiteBackoff):
            # Keep the last good inventory state. A dry run can still leave a protective cooldown.
            if not health.get("failed") or isinstance(exc, SiteBackoff):
                health["alert_sent"] = False
            health.update(failed=True, reason=reason)
            if isinstance(exc, SiteBackoff):
                health["resume_at"] = max(health.get("resume_at", 0), exc.resume_at)
            write_health(health, path)
            if not check_only:
                push_failure(topic, health, path)
        mark_handled()
        return 1
    if not check_only and health.get("failed"):
        if health.get("alert_sent"):
            try:
                send_push(topic, "T8KE Monitor: recovered",
                          "A live catalog check completed successfully. Normal five-minute monitoring has resumed.",
                          priority=3, click=ACTIONS_URL)
            except Exception:
                print("Recovery push could not be confirmed.", file=sys.stderr)
                mark_handled()
                return 1
        write_health({}, path)
        print("Health state reset after successful catalog check.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true",
                        help="Fetch and compare without alerts or inventory changes; safety cooldown still applies.")
    parser.add_argument("--send-test", action="store_true",
                        help="Send a setup-test push in addition to normal monitoring.")
    parser.add_argument("--test-failure-alert", action="store_true",
                        help="Send a clearly labeled failure-alert test without accessing the store.")
    args = parser.parse_args()
    try:
        if args.test_failure_alert:
            send_push(os.environ.get("NTFY_TOPIC", ""), "T8KE Monitor: TEST failure alert",
                      "This is only a test of the urgent monitor-failure notification. No site request was made.",
                      priority=5, click=ACTIONS_URL)
            print("Failure-alert test push accepted.")
            return 0
        return monitored_run(args.check_only, args.send_test)
    except MonitorError as exc:
        print(f"Monitor error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
