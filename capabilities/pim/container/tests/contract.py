"""The rules Selu checks a `proactivity` block against, as its code states
them (providers/contract.rs, declared.rs, serve.rs, paths.rs, concepts.rs
in the Selu repository, read on 17 Dec 2026).

A declaration that breaks one of them is not refused by Selu: the entry
is dropped and the skill keeps working with less.  That is why they are
checked here, where a mistake is still cheap.
"""

import re

RISK_CLASSES = ("read", "write", "external", "destructive")
CONTRACT_VERSIONS = (1,)
TOP_KEYS = {"contract", "label", "context", "signals", "watchers", "listeners", "serves", "tools"}
KIND_KEYS = {"kind", "label", "seen_in", "description", "importance", "urgency", "sensitivity",
             "may_interrupt", "coalesce_s", "item", "detail"}
ITEM_KEYS = {"id", "title", "occurred_at", "people", "topic", "refs", "times", "hints"}
WATCHER_KEYS = {"id", "label", "tool", "args", "items", "emits", "cursor",
                "min_interval_s", "max_interval_s"}
LISTENER_KEYS = {"id", "label", "tool", "args", "items", "emits", "cursor", "instead_of"}
FEED_KEYS = {"id", "label", "concept", "sync", "items", "map", "tool", "args",
             "min_interval_s", "max_interval_s"}
CORE_KIND_PREFIXES = ("event.", "task.", "thing.", "person.", "media.", "place.", "focus.",
                      "device.", "time.", "loop.", "share.")
CONCEPTS = {
    "event": {
        "fields": {"starts_at", "ends_at", "all_day", "location", "status", "uid"},
        "verbs": {"find", "create", "update", "delete"},
    },
}
MIN_INTERVAL_FLOOR_S = 60
MAX_ITEMS_PER_CHUNK = 200

_ID = re.compile(r"^[a-z0-9_-]{1,48}$")
_PATH = re.compile(r"^\$(\.[\w-]+|\[\*\]|\[\d+\])*$")
_SLOT = re.compile(r"\{\{(.*?)\}\}")


def is_path(raw) -> bool:
    return isinstance(raw, str) and bool(_PATH.match(raw.strip()))


def slots(raw: str) -> list[str]:
    """The placeholders of a template; raises when it is malformed."""
    found = [slot.strip() for slot in _SLOT.findall(raw)]
    rest = _SLOT.sub("", raw)
    if "{{" in rest or "}}" in rest or any(not is_path("$." + slot) for slot in found):
        raise ValueError(f"malformed template: {raw!r}")
    return found


def is_value_spec(raw) -> bool:
    """A path, or a template that reads at least one field."""
    if not isinstance(raw, str):
        return False
    if raw.strip().startswith("$"):
        return is_path(raw)
    try:
        return bool(slots(raw))
    except ValueError:
        return False


def read(path: str, value):
    """Every value a path reaches, nulls left out."""
    current = [value]
    for key, each, index in re.findall(r"\.([\w-]+)|(\[\*\])|\[(\d+)\]", path.strip()[1:]):
        found = []
        for item in current:
            if key and isinstance(item, dict) and key in item:
                found.append(item[key])
            elif each and isinstance(item, list):
                found.extend(item)
            elif index and isinstance(item, list) and int(index) < len(item):
                found.append(item[int(index)])
        current = found
    return [item for item in current if item is not None]


def render(template: str, scope) -> str:
    def fill(match):
        found = read("$." + match.group(1).strip(), scope)
        if not found or isinstance(found[0], (dict, list)):
            return ""
        value = found[0]
        return str(value).lower() if isinstance(value, bool) else str(value).strip()
    return _SLOT.sub(fill, template).strip()


def render_args(args, scope):
    """Fill declared arguments; a string that is filled with nothing is left out."""
    if isinstance(args, str):
        return render(args, scope)
    if isinstance(args, dict):
        out = {}
        for key, declared in args.items():
            filled = render_args(declared, scope)
            if isinstance(declared, str) and "{{" in declared and filled == "":
                continue
            out[key] = filled
        return out
    return args


def problems(manifest: dict) -> list[str]:
    """Everything Selu would drop or note in this manifest's declaration."""
    found: list[str] = []
    block = manifest.get("proactivity")
    tools = {tool["name"]: tool for tool in manifest.get("tools", [])}

    def label(value, at):
        ok = isinstance(value, dict) and all(
            isinstance(value.get(language), str) and value[language].strip()
            for language in ("en", "de")
        )
        if not ok:
            found.append(f"label_missing_language at {at}")

    def read_tool(name, at):
        if name not in tools:
            found.append(f"tool_not_found at {at}")
        elif tools[name].get("risk") != "read":
            found.append(f"tool_not_read_only at {at}")

    def args(value, at):
        if isinstance(value, str):
            try:
                slots(value)
            except ValueError:
                found.append(f"bad_path at {at}")
        elif isinstance(value, dict):
            for key, entry in value.items():
                args(entry, f"{at}.{key}")
        elif isinstance(value, list):
            for entry in value:
                args(entry, at)

    def path(value, at):
        if not is_path(value):
            found.append(f"bad_path at {at}")

    def keys(entry, known, at):
        for key in entry:
            if key not in known:
                found.append(f"unknown_key at {at}.{key}")

    def people(entries, at):
        for index, person in enumerate(entries or []):
            path(person.get("path"), f"{at}[{index}].path")
            if not person.get("type"):
                found.append(f"bad_path at {at}[{index}].type")
            if "name" in person:
                path(person["name"], f"{at}[{index}].name")

    if not isinstance(block, dict):
        return ["not_an_object"]
    if block.get("contract") not in CONTRACT_VERSIONS:
        return ["contract_unsupported"]
    if not _ID.match(manifest.get("id", "")):
        return ["bad_id"]
    label(block.get("label"), "label")
    keys(block, TOP_KEYS, "proactivity")

    kinds: dict[str, dict] = {}
    for index, kind in enumerate(block.get("signals", [])):
        at = f"signals[{index}]"
        name = kind.get("kind", "")
        if not all(_ID.match(part) for part in name.split(".")) or len(name) > 64:
            found.append(f"bad_id at {at}.kind")
        if (name + ".").startswith(CORE_KIND_PREFIXES) or name.startswith(CORE_KIND_PREFIXES):
            found.append(f"kind_reserved at {at}.kind")
        if name in kinds:
            found.append(f"duplicate_id at {at}.kind")
        label(kind.get("label"), f"{at}.label")
        if "seen_in" in kind:
            label(kind["seen_in"], f"{at}.seen_in")
        for key, allowed in [("importance", ("low", "normal", "high")),
                             ("urgency", ("now", "today", "whenever")),
                             ("sensitivity", ("normal", "private"))]:
            if key in kind and kind[key] not in allowed:
                found.append(f"bad_value at {at}.{key}")
        item = kind.get("item")
        if not isinstance(item, dict):
            found.append(f"item_missing at {at}.item")
            item = {}
        for required in ("id", "title"):
            if not is_value_spec(item.get(required)):
                found.append(f"map_field_missing or bad_path at {at}.item.{required}")
        if "occurred_at" in item:
            path(item["occurred_at"], f"{at}.item.occurred_at")
        people(item.get("people"), f"{at}.item.people")
        for group in ("topic", "refs"):
            for number, entry in enumerate(item.get(group, [])):
                path(entry, f"{at}.item.{group}[{number}]")
        for number, entry in enumerate(item.get("times", [])):
            path(entry.get("path"), f"{at}.item.times[{number}]")
        for hint, entry in (item.get("hints") or {}).items():
            path(entry, f"{at}.item.hints.{hint}")
        keys(item, ITEM_KEYS, f"{at}.item")
        if kind.get("detail") is not None:
            read_tool(kind["detail"].get("tool"), f"{at}.detail.tool")
            args(kind["detail"].get("args"), f"{at}.detail.args")
        keys(kind, KIND_KEYS, at)
        kinds[name] = kind

    watched: set[str] = set()

    def watched_id(entry, at):
        if not _ID.match(str(entry.get("id", ""))):
            found.append(f"bad_id at {at}.id")
        if entry.get("id") in watched:
            found.append(f"duplicate_id at {at}.id")
        watched.add(entry.get("id"))

    def intervals(entry, at):
        low, high = entry.get("min_interval_s"), entry.get("max_interval_s")
        if not isinstance(low, int) or not isinstance(high, int) or low < MIN_INTERVAL_FLOOR_S or high < low:
            found.append(f"bad_value at {at}.min_interval_s/max_interval_s")

    for index, feed in enumerate(block.get("context", [])):
        at = f"context[{index}]"
        watched_id(feed, at)
        concept = CONCEPTS.get(feed.get("concept"))
        if concept is None:
            found.append(f"unknown_concept at {at}.concept")
            continue
        if "label" in feed:
            label(feed["label"], f"{at}.label")
        if not feed.get("tool"):
            found.append(f"tool_missing at {at}.tool")
        else:
            read_tool(feed["tool"], f"{at}.tool")
        args(feed.get("args"), f"{at}.args")
        if "items" in feed:
            path(feed["items"], f"{at}.items")
        mapped = feed.get("map")
        if not isinstance(mapped, dict):
            found.append(f"map_missing at {at}.map")
            mapped = {}
        for field, value in mapped.items():
            if field == "people":
                people(value, f"{at}.map.people")
            elif field not in {"id", "title"} | concept["fields"]:
                found.append(f"unknown_key at {at}.map.{field}")
            elif not is_value_spec(value):
                found.append(f"bad_path at {at}.map.{field}")
        for required in ("id", "title"):
            if required not in mapped:
                found.append(f"map_field_missing at {at}.map.{required}")
        intervals(feed, at)
        keys(feed, FEED_KEYS, at)

    watchers: dict[str, dict] = {}

    def polled(entry, known, at):
        watched_id(entry, at)
        label(entry.get("label"), f"{at}.label")
        read_tool(entry.get("tool"), f"{at}.tool")
        args(entry.get("args"), f"{at}.args")
        if "items" in entry:
            path(entry["items"], f"{at}.items")
        if entry.get("emits") not in kinds:
            found.append(f"unknown_kind at {at}.emits")
        for name, value in (entry.get("cursor") or {}).items():
            path(value, f"{at}.cursor.{name}")
        keys(entry, known, at)

    for index, watcher in enumerate(block.get("watchers", [])):
        at = f"watchers[{index}]"
        polled(watcher, WATCHER_KEYS, at)
        intervals(watcher, at)
        watchers[watcher.get("id")] = watcher

    for index, listener in enumerate(block.get("listeners", [])):
        at = f"listeners[{index}]"
        polled(listener, LISTENER_KEYS, at)
        if "instead_of" in listener:
            stands_in_for = watchers.get(listener["instead_of"])
            if stands_in_for is None or stands_in_for.get("emits") != listener.get("emits"):
                found.append(f"unknown_watcher at {at}.instead_of")

    served: set[str] = set()
    for index, serve in enumerate(block.get("serves", [])):
        at = f"serves[{index}]"
        concept, _, verb = str(serve.get("verb", "")).partition(".")
        if verb not in CONCEPTS.get(concept, {}).get("verbs", ()):
            found.append(f"unknown_verb at {at}.verb")
        if serve.get("verb") in served:
            found.append(f"duplicate_id at {at}.verb")
        served.add(serve.get("verb"))
        if not serve.get("tool"):
            found.append(f"tool_missing at {at}.tool")
        elif serve["tool"] not in tools:
            found.append(f"tool_not_found at {at}.tool")
        args(serve.get("args"), f"{at}.args")

    return found
