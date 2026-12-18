# iCloud PIM Capability — Tool Reference

You have access to the following tools for managing iCloud email and calendar:

## Email Tools

- **pim__check_email** — Fetch emails from a mailbox folder. Supports filtering by date and read status. Always check `store_get("last_email_check")` first to determine what is "new".

- **pim__get_email** — Read the full content of a specific email by id. Use this when the user wants to read an email in detail. Pass the `id` of a `pim__check_email` or `pim__search_emails` item exactly as it was returned (for example `INBOX:1700000000:4521`): it names the folder the email is in, so emails from any folder can be read and no folder is passed. A bare number is not an id. If the email is reported as not found, list the folder again and use the id from there.

- **pim__send_email** — Submit an email to iCloud SMTP. ALWAYS draft the email and show it to the user for confirmation before calling this tool. This action is irreversible.
  You can include optional attachments via `attachments[]` with `filename`, `mime_type`,
  and a `capability_artifact_id` from a prior tool result. Treat `delivery_status: accepted`
  as accepted by iCloud SMTP, not confirmed recipient delivery. For `partial` or `unknown`,
  explain the status and never retry without a new explicit confirmation.

- **pim__search_emails** — Search emails by various criteria (sender, subject, text, date range). Useful for finding specific conversations or messages.

- **pim__watch_inbox** — Not for conversations. Selu itself uses it to be told about new mail the moment it arrives. To look at the inbox, use `pim__check_email`.

## Calendar Tools

- **pim__list_calendars** — List all available calendars with their names. Call this first when the user wants to create an event so you can present the calendar choices and pass the correct name.

- **pim__check_calendar** — Get upcoming calendar events. Shows events for the next N days.

- **pim__create_calendar_event** — Create a new calendar event. Pass a `calendar_name` (use `list_calendars` to discover valid names); only when the user has set a default calendar in the skill's settings may it be left out. ALWAYS confirm the exact start and end values, title, location, and calendar with the user before creating. For all-day events, treat end date as inclusive.

### Calendar Event Workflow

When the user wants to create a calendar event:

1. `pim__list_calendars()` — discover available calendars
2. Present the calendar list and event details to the user for confirmation
3. `pim__create_calendar_event(...)` — create the event with the confirmed calendar name

## State Management

Use the built-in persistent storage tools to maintain state across sessions:

- **store_get** — Retrieve a stored value (e.g., `store_get(key: "last_email_check")`)
- **store_set** — Store a value persistently (e.g., `store_set(key: "last_email_check", value: "2026-03-03T10:30:00Z")`)

### Email Check Workflow

Every time you check email, follow this exact pattern:

1. `store_get(key: "last_email_check")` — get when you last checked
2. `pim__check_email(since_date: <stored timestamp or omit>)` — fetch emails
3. `store_set(key: "last_email_check", value: <current ISO 8601 timestamp>)` — update checkpoint

This ensures you always know which emails are truly new, even after restarts.

## Presentation Guidelines

- Email summaries: show sender, subject, and a brief snippet in a scannable list
- Calendar events: show in chronological order with day, time, and title
- Group large result sets by date or category
- Never show raw IMAP IDs, headers, or technical details to the user
