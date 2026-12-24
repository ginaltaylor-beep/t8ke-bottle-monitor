# Home Assistant scheduler

Home Assistant starts the existing GitHub workflow every five minutes via GitHub's official workflow-dispatch endpoint. GitHub still reads the T8KE catalog, compares the saved baseline, and sends ntfy notifications. Home Assistant does not need the ntfy topic or a copy of the bottle state.

GitHub's runner startup may still be delayed; the advantage here is that each five-minute **request** originates in your Home Assistant automation, with its own trace. If exact local execution is needed, the monitor can instead be hosted locally.

## 1. Create a narrowly scoped GitHub credential

Open https://github.com/settings/personal-access-tokens/new in your signed-in browser.

- Name: `T8KE Home Assistant Scheduler`
- Resource owner: `ginaltaylor-beep`
- Repository access: **Only select repositories** → `t8ke-bottle-monitor`
- Repository permissions: **Actions: Read and write** (Metadata read-only is automatically required.)
- Set an expiration appropriate for your security preferences, and renew before expiry.

Generate and copy the token **directly into Home Assistant**. Do not post it in a chat, GitHub issue, or repository. The token can trigger/manage Actions only in the selected repository; revoke it if exposed.

## 2. Configure the secure REST command

Make a Home Assistant backup first. In the File editor (or Studio Code Server), add a line to your existing `secrets.yaml`, substituting your actual token:

```yaml
t8ke_github_authorization: "Bearer YOUR_TOKEN_HERE"
```

Then add the following to `configuration.yaml`. If there is already a top-level `rest_command:` section, add only the indented `t8ke_bottle_monitor:` entry under that existing section; do not create a duplicate top-level key.

```yaml
rest_command:
  t8ke_bottle_monitor:
    url: "https://api.github.com/repos/ginaltaylor-beep/t8ke-bottle-monitor/actions/workflows/monitor.yml/dispatches"
    method: POST
    headers:
      Authorization: !secret t8ke_github_authorization
      Accept: "application/vnd.github+json"
      X-GitHub-Api-Version: "2026-03-10"
    content_type: "application/json"
    payload: '{"ref":"main","inputs":{"trigger_source":"home-assistant"}}'
    timeout: 20
```

Use Home Assistant's configuration check before restarting. Restart Home Assistant to load the new REST command (or reload RESTful commands if the integration is already loaded).

## 3. Test before enabling the timer

In Home Assistant **Developer tools → Actions**, run the action `rest_command.t8ke_bottle_monitor`. A response status of 200 or 204 means GitHub accepted the request, not that the monitor has completed. Confirm that an Actions run labelled **Home Assistant** succeeds at https://github.com/ginaltaylor-beep/t8ke-bottle-monitor/actions.

No test notification is sent by this automatic check unless there is new availability. This preserves the existing baseline.

## 4. Create the five-minute automation

In Home Assistant **Settings → Automations & scenes → Create automation → Create new automation**, open the menu and choose **Edit in YAML**. Replace the new automation's contents with the following:

```yaml
alias: T8KE Bottle Monitor
description: Request the GitHub bottle monitor every five minutes
triggers:
  - trigger: time_pattern
    minutes: "/5"
conditions: []
actions:
  - action: rest_command.t8ke_bottle_monitor
    response_variable: dispatch_response
    continue_on_error: true
  - if:
      - condition: template
        value_template: "{{ (dispatch_response | default({})).get('status', 0) in [200, 204] }}"
    then:
      - action: persistent_notification.dismiss
        data:
          notification_id: t8ke_dispatch_error
    else:
      - action: persistent_notification.create
        data:
          notification_id: t8ke_dispatch_error
          title: T8KE monitor scheduling problem
          message: >-
            GitHub did not accept the scheduled request.
            HTTP status: {{ (dispatch_response | default({})).get('status', 'no response') }}.
            Check the token expiry, Home Assistant trace, and GitHub Actions history.
mode: single
```

Save and enable. Observe two consecutive automatic Home Assistant traces and corresponding successful GitHub runs. Check the iPhone alert channel only when a genuinely new or restocked bottle is detected, unless you explicitly request a manual notification test.

**After verification:** remove the GitHub workflow's `schedule:` entry, not the workflow itself; keep `workflow_dispatch:`. That prevents two schedulers from running simultaneously. Only do this after the Home Assistant automation is verified. To pause, disable the Home Assistant automation.

References: [Home Assistant REST command](https://www.home-assistant.io/integrations/rest_command/), [time pattern trigger](https://www.home-assistant.io/docs/automation/trigger/#time-pattern-trigger), [GitHub workflow dispatch](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event).
