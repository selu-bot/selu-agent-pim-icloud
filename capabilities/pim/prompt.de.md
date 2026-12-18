# iCloud PIM Capability — Tool-Referenz

Du hast Zugriff auf folgende Tools fuer iCloud-E-Mail und iCloud-Kalender:

## E-Mail-Tools

- **pim__check_email** — E-Mails aus einem Ordner laden, inkl. Filter nach Datum und Gelesen-Status. Vorher immer `store_get("last_email_check")` pruefen.
- **pim__get_email** — Eine konkrete E-Mail per ID vollstaendig lesen. Die `id` eines Eintrags von `pim__check_email` oder `pim__search_emails` genau so uebergeben, wie sie geliefert wurde (zum Beispiel `INBOX:1700000000:4521`): Sie nennt den Ordner, in dem die E-Mail liegt, so lassen sich E-Mails aus jedem Ordner lesen und es wird kein Ordner uebergeben. Eine blosse Zahl ist keine ID. Wird die E-Mail als nicht gefunden gemeldet, den Ordner erneut auflisten und die ID von dort nehmen.
- **pim__send_email** — E-Mail an iCloud SMTP uebergeben. Immer zuerst Entwurf zeigen und explizit bestaetigen lassen.
  Optional sind Anhaenge moeglich via `attachments[]` mit `filename`, `mime_type`
  und `capability_artifact_id` aus einem vorherigen Tool-Ergebnis. `delivery_status: accepted`
  bedeutet, dass iCloud SMTP die Nachricht angenommen hat, nicht dass sie beim Empfaenger angekommen ist.
  Bei `partial` oder `unknown` den Status erklaeren und nie ohne neue explizite Freigabe erneut senden.
- **pim__search_emails** — E-Mails nach Absender, Betreff, Text und Zeitraum suchen.
- **pim__watch_inbox** — Nicht fuer Gespraeche. Selu nutzt es selbst, um neue E-Mails sofort mitzubekommen. Fuer einen Blick in den Posteingang `pim__check_email` nutzen.

## Kalender-Tools

- **pim__list_calendars** — Verfuegbare Kalender auflisten. Vor `create_calendar_event` zuerst nutzen.
- **pim__check_calendar** — Kommende Termine fuer die naechsten N Tage anzeigen.
- **pim__create_calendar_event** — Neuen Termin erstellen. Immer Start, Ende, Titel, Ort und Kalendername bestaetigen. Der Kalendername darf nur fehlen, wenn in den Einstellungen des Skills ein Standardkalender hinterlegt ist.

### Kalender-Workflow

Wenn ein Termin erstellt werden soll:

1. `pim__list_calendars()`
2. Kalenderauswahl und Termindetails bestaetigen lassen
3. `pim__create_calendar_event(...)`

## Zustandsverwaltung

Nutze die eingebauten Speicher-Tools:

- **store_get** — gespeicherten Wert lesen
- **store_set** — Wert persistent speichern

### E-Mail-Workflow

1. `store_get(key: "last_email_check")`
2. `pim__check_email(since_date: <gespeicherter Wert oder leer>)`
3. `store_set(key: "last_email_check", value: <aktueller ISO-8601-Zeitstempel>)`

So erkennst du auch nach Neustarts korrekt, was neu ist.

## Darstellungsregeln

- E-Mail-Uebersichten: Absender, Betreff, kurze Vorschau, gut scannbar
- Kalenderansichten: chronologisch mit Tag, Uhrzeit und Titel
- Bei vielen Treffern sinnvoll gruppieren
- Keine rohen IMAP-IDs, Header oder technische Details zeigen
