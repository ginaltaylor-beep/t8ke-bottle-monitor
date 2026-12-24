# T8KE Bottle Monitor

A read-only monitor for the public [T8KE Purchase Releases](https://t8ke.com/private-selections/purchase-t8ke-releases/) page. It checks the actual Shopify Buy Button collection, including every page of listings, for newly purchasable products and restocks. It never purchases bottles, logs into the shop, or interacts with the cart.

## Setup (iPhone push alerts)

1. Install the free **ntfy** iPhone app and allow notifications.
2. Choose a long random topic (24–64 letters, numbers, hyphens or underscores). Do not use a guessable name.
3. In ntfy, subscribe to that exact topic on the default server (ntfy.sh).
4. In this GitHub repository, go to **Settings → Secrets and variables → Actions → New repository secret**. Name it `NTFY_TOPIC` and paste the exact same topic. Never put the topic in a file, issue, or public log.
5. Go to **Actions → T8KE Bottle Monitor → Run workflow**. Check “Send a test iPhone notification” and run it. The first successful run establishes a silent baseline of current stock and sends the requested test notification. Check that it reaches your iPhone.

The ntfy.sh free public service uses a bearer-like random topic: someone who learns the topic can read or post to it. The topic is deliberately kept out of repository files and logged output. Don't share it and don't use it for sensitive information. For stronger protection, use an access-controlled notification service in a future revision.

## Operation

- Home Assistant requests a check every five minutes; the native GitHub schedule remains enabled as a backup. Both use the same serialized workflow. GitHub may delay or drop scheduled jobs; check Actions for the actual run history. This schedule uses a standard GitHub-hosted runner in a public repository.
- No alerts for bottles already available at first setup or for price-only changes.
- One consolidated push for new additions that are available or products that return to stock. Each alert includes names, current advertised prices and a tap-through to the T8KE shop.
- A new listing that is initially unavailable is announced when it first becomes available.
- A missing, empty, malformed or incomplete catalog fails safely without modifying the last known inventory state. The first failure in an incident sends an urgent ntfy push; a successful recovery sends a recovery notification. The workflow also attempts an alert for failures outside the monitor, including failing tests and a failed state commit. If ntfy or GitHub itself is unavailable, these alerts may not reach the phone; use an independent watchdog for missing runs.
- Access rejections (HTTP 401/403/430) pause site requests for at least one hour; HTTP 429 or Storefront throttling pauses for at least 30 minutes. HTTP 503 with Retry-After pauses for at least five minutes. Longer advertised Retry-After delays are respected, including HTTP dates. Cooldowns and incident notification status persist in health.json; skipped checks during cooldown are marked failed, not falsely successful. If rejection persists, review the site’s access rules; do not bypass restrictions.
- To test failure notifications without contacting the store, manually run the workflow with “Send an urgent TEST failure alert; do not access the store” selected. The test is clearly labeled and does not change inventory or cooldown state.
- State is tracked by hashed public product IDs; no personal information is stored. A weekly heartbeat update maintains state activity. Inactive public repositories can have scheduled workflows disabled by GitHub; review the Actions tab periodically.
- If a notification is accepted but the subsequent state commit fails, the next successful run may repeat that alert.
- To pause, open Actions, select the workflow, open its menu and choose Disable workflow.
- To check connectivity without alerts or inventory changes, use the manual workflow with “Read-only catalog check; safety cooldown still applies” selected. A rate-limit response can still record a protective cooldown.
- Run tests locally with `python3 -m unittest -v`; the script uses only Python's standard library.

The monitor retrieves the currently published public Shopify configuration from the T8KE shop at run time. It does not store the email tracking link, storefront access token, phone number, personal account or notification topic in source control. If the site's integration changes, the workflow will fail rather than guess.

Reference: [Shopify Storefront API](https://shopify.dev/docs/api/storefront/latest), [ntfy](https://docs.ntfy.sh/), [GitHub Actions scheduling](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule).
