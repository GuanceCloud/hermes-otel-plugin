from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any, Mapping

USER = "userInput"
ASSISTANT = "assistantOutput"
ARGUMENTS = "toolArguments"
RESULTS = "toolResults"
SYSTEM = "systemInstructions"
ATTACHMENTS = "attachments"
CATEGORIES = frozenset({USER, ASSISTANT, ARGUMENTS, RESULTS, SYSTEM, ATTACHMENTS})

INPUT_MESSAGES = "gen_ai.input.messages"
OUTPUT_MESSAGES = "gen_ai.output.messages"
TOOL_ARGUMENTS = "gen_ai.tool.call.arguments"
TOOL_RESULT = "gen_ai.tool.call.result"
DELEGATE_SUMMARY = TOOL_RESULT + ".results"
SYSTEM_INSTRUCTIONS = "gen_ai.system_instructions"
_TOOL_RESULT_PATH = tuple(TOOL_RESULT.split("."))
_DELEGATE_PATH = tuple(DELEGATE_SUMMARY.split("."))
MESSAGE_CATEGORIES = {
    "system": SYSTEM, "developer": SYSTEM, "assistant": ASSISTANT, "model": ASSISTANT,
    "tool": RESULTS, "function": RESULTS, "user": USER,
}
_PROVIDER_RESULT = (RESULTS, TOOL_RESULT, ("content", "result", "output"))
_PROVIDER_ARGUMENTS = (ARGUMENTS, TOOL_ARGUMENTS, ("input", "arguments"))
PROVIDER_TOOL_PARTS = {
    "tool_result": _PROVIDER_RESULT,
    "tool_call_response": _PROVIDER_RESULT,
    "function_call_output": _PROVIDER_RESULT,
    "tool_use": _PROVIDER_ARGUMENTS,
    "tool_call": _PROVIDER_ARGUMENTS,
    "function_call": _PROVIDER_ARGUMENTS,
}
MASK = "[REDACTED]"
UNCHANGED = object()
OMIT = object()

_LABEL = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_SECRET_KEY = re.compile(
    r"authorization|cookie|password|passwd|secret|token|api[-_]?key|access[-_]?key|private[-_]?key|credential",
    re.IGNORECASE,
)
_ATTACHMENT_TYPES = frozenset({
    "attachment", "audio", "document", "file", "file_url", "image", "image_url", "media",
    "input_audio", "input_file", "input_image", "output_audio", "output_file", "output_image",
    "resource", "resource_link", "video", "video_url",
})
_ATTACHMENT_KEYS = _ATTACHMENT_TYPES | {
    "attachments", "files", "images", "image_data", "image_base64", "inline_data", "inlinedata",
    "file_data", "file_id", "audio_data", "b64_json", "data_url",
}
_MEDIA_PREFIXES = ("image/", "audio/", "video/", "application/", "font/")
_MEDIA_URIS = tuple("data:" + mime for mime in _MEDIA_PREFIXES)
_PRIVATE_HEADER = r"-----BEGIN[ \t]+(?:[A-Z0-9]+[ \t]+)*PRIVATE[ \t]+KEY-----"
_PRIVATE_FOOTER = r"-----END[ \t]+(?:[A-Z0-9]+[ \t]+)*PRIVATE[ \t]+KEY-----"
_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
# Hermes historically exported these fields without implicit credential masks.
# A built-in redacts content when explicitly configured by ID.
_BUILTINS = {
    "credential-key": (True, "", ""),
    "credential-private-key-block": (True, r"(?is)" + _PRIVATE_HEADER + r".*?" + _PRIVATE_FOOTER, "[REDACTED PRIVATE KEY]"),
    "credential-private-key-remainder": (True, r"(?is)" + _PRIVATE_HEADER + r".*", "[REDACTED PRIVATE KEY]"),
    "credential-header": (True, r"(?im)\b(authorization|cookie)\s*:\s*[^\r\n]+", r"\1: [REDACTED]"),
    "credential-assignment": (True, r"""(?i)\b(password|passwd|secret|token|api[-_ ]?key|access[-_ ]?key)\s*[:=]\s*(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)""", r"\1=[REDACTED]"),
    "credential-bearer": (True, r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [REDACTED]"),
    "credential-token": (True, r"(?i)\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,})\b", ""),
    "phone-number": (False, r"(?:\+86[ .-]?)?\b1[3-9][0-9]{9}\b|(?:\+?\b1[ .-])?(?:\([2-9][0-9]{2}\)[ .-]?|\b[2-9][0-9]{2}[ .-])[2-9][0-9]{2}[ .-][0-9]{4}\b", ""),
    "email-address": (False, r"(?i)\b[A-Z0-9_%+.-]+@[A-Z0-9-]+(?:\.[A-Z0-9-]+)*\.[A-Z]{2,}\b", ""),
    "ipv4-address": (False, rf"\b(?:{_OCTET}\.){{3}}{_OCTET}\b", ""),
    "credential-jwt": (False, r"\beyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]{8,}", ""),
}


@dataclass(frozen=True, slots=True)
class Rule:
    action: str = ""
    enabled: bool = True
    path: tuple[str, ...] = ()
    pattern: Any = None
    replacement: str = ""
    match_key: bool = False
    expand: bool = False
    private_boundary: str = ""

    def matches(self, paths: tuple[tuple[str, ...], ...], key: str) -> bool:
        if self.match_key:
            return bool(_SECRET_KEY.search(key))
        return not self.path or any(
            len(path) == len(self.path)
            and all(wanted == "*" or wanted == actual for wanted, actual in zip(self.path, path))
            for path in paths
        )

    def value(self, match: Any = None) -> str | object:
        if self.action == "mask":
            return MASK
        if self.action == "drop":
            return OMIT
        if self.expand and match is not None:
            return match.expand(self.replacement)
        return self.replacement

    def find(self, text: str, complete_key_end: int = 0) -> Any:
        start = complete_key_end if self.private_boundary == "remainder" else 0
        return self.pattern.finditer(text, start)


def is_attachment(value: Any, key: str = "") -> bool:
    kind = value.get("type", "") if isinstance(value, dict) else ""
    mime_type = (value.get("mime_type") or value.get("mimeType") or value.get("media_type")
                 if isinstance(value, dict) else None)
    normalized_key = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", key).lower().replace("-", "_")
    return (
        normalized_key in _ATTACHMENT_KEYS
        or isinstance(kind, str) and kind.lower().replace("-", "_") in _ATTACHMENT_TYPES
        or isinstance(mime_type, str) and mime_type.lower().startswith(_MEDIA_PREFIXES)
        or isinstance(value, (bytes, bytearray))
        or isinstance(value, str) and value[:24].lower().startswith(_MEDIA_URIS)
    )


def _child_paths(paths: tuple[tuple[str, ...], ...], key: str) -> tuple[tuple[str, ...], ...]:
    return tuple((*path, key) for path in paths)


def _paths(*fields: str) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(name.split(".")) for name in fields)


@dataclass(frozen=True, slots=True)
class PrivacyPolicy:
    mode: str = "full"
    categories: Mapping[str, bool] = field(default_factory=dict)
    rules: tuple[Rule, ...] = ()

    def allows(self, *categories: str) -> bool:
        return self.mode != "none" and all(self.categories.get(category, True) for category in categories)

    def limit(self, legacy_limit: int) -> int:
        return min(legacy_limit, 1024) if self.mode == "preview" else legacy_limit

    def apply(self, value: Any, category: str, path: str, *aliases: str) -> Any:
        if value is None or not self.allows(category):
            return None
        if not self.rules and all(self.categories.values()):
            return value
        try:
            result = self._walk(value, _paths(path, *aliases), "", 0, [4096])
        except (ValueError, TypeError, OverflowError, RecursionError):
            return None
        return None if result is OMIT else result

    def whole_field(self, *paths: str) -> Any:
        for rule in self.rules:
            if rule.pattern is None and rule.matches(_paths(*paths), ""):
                return UNCHANGED if rule.action == "keep" else rule.value()
        return UNCHANGED

    def has_other_message_positions(self, root: str) -> bool:
        segments = root.split(".")
        for rule in self.rules:
            prefix = rule.path[:len(segments)]
            if len(prefix) != len(segments) or any(
                wanted not in {"*", actual} for wanted, actual in zip(prefix, segments)
            ):
                continue
            tail = rule.path[len(segments):]
            if tail and tail[0] not in {"*", "0"}:
                return True
            if len(tail) > 2 and tail[1] in {"*", "parts"} and tail[2] not in {"*", "0"}:
                return True
        return False

    def has_indexed_child(self, path: str) -> bool:
        parts = path.split(".")
        return any(
            len(rule.path) > len(parts) and rule.path[len(parts)].isdigit()
            and all(wanted in {"*", actual} for wanted, actual in zip(rule.path, parts))
            for rule in self.rules
        )

    def derived(self, value: Any, category: str, path: str) -> Any:
        """Apply field-specific rules to a copy rendered from processed content."""
        if value is None or not self.allows(category):
            return None
        paths = _paths(path)
        for rule in self.rules:
            if rule.path and rule.pattern is None and rule.matches(paths, ""):
                result = value if rule.action == "keep" else rule.value()
                return None if result is OMIT else result
        result = self._text(str(value), tuple(
            rule for rule in self.rules if rule.path and rule.matches(paths, "")
        ))
        return None if result is OMIT else result

    def _walk(
        self, value: Any, paths: tuple[tuple[str, ...], ...], key: str, depth: int, budget: list[int],
        delegate: bool = False,
    ) -> Any:
        budget[0] -= 1
        if budget[0] < 0 or depth > 32:
            return OMIT
        if not self.allows(ATTACHMENTS) and is_attachment(value, key):
            return OMIT
        embedded_tool = None
        if isinstance(value, dict):
            kind = value.get("type")
            if isinstance(kind, str):
                embedded_tool = PROVIDER_TOOL_PARTS.get(kind)
            role = value.get("role")
            if isinstance(role, str) and "content" in value and role.lower() in MESSAGE_CATEGORIES:
                category = MESSAGE_CATEGORIES[role.lower()]
                if not self.allows(category):
                    return OMIT
                if category == RESULTS:
                    embedded_tool = _PROVIDER_RESULT
            if embedded_tool and not self.allows(embedded_tool[0]):
                return OMIT
        rules = tuple(rule for rule in self.rules if rule.matches(paths, key))
        for rule in rules:
            if rule.pattern is None:
                if rule.action != "keep":
                    return rule.value()
                if not isinstance(value, (list, tuple, dict)) and not _looks_like_json(value):
                    return value
                rules = ()
                break

        if isinstance(value, str):
            if len(value) > 1_000_000:
                return OMIT
            if _looks_like_json(value):
                try:
                    decoded = json.loads(value)
                except (ValueError, RecursionError):
                    if not self.allows(ATTACHMENTS) or self._has_descendant_rule(paths):
                        return OMIT
                    return self._text(value, rules)
                if isinstance(decoded, (dict, list)):
                    # Prefer selectors on decoded fields, while still honoring
                    # regex drops on the original serialized field.
                    if any(
                        rule.action == "drop" and rule.pattern and next(rule.find(value), None)
                        for rule in rules
                    ):
                        return OMIT
                    result = self._walk(decoded, paths, key, depth + 1, budget, delegate)
                    if result is OMIT:
                        return OMIT
                    if decoded != result:
                        return self._text(json.dumps(result, ensure_ascii=False), tuple(
                            rule for rule in rules if rule.path
                        ))
                    return self._text(value, rules)
            return self._text(value, rules)

        if isinstance(value, dict):
            delegate = delegate or (
                _TOOL_RESULT_PATH in paths and "total_duration_seconds" in value
                and isinstance(value.get("results"), list)
            )
            result = {}
            for child_key, item in value.items():
                if budget[0] <= 0:
                    break
                child_key = str(child_key)
                child_paths = _child_paths(paths, child_key)
                if embedded_tool and child_key in embedded_tool[2]:
                    child_paths += _paths(embedded_tool[1])
                if child_key == "tool_calls" and isinstance(item, list) and not self.allows(ARGUMENTS):
                    continue
                if delegate and child_key == "summary" and any(path[:-1] == _DELEGATE_PATH for path in paths):
                    if not self.allows(ASSISTANT) or self.has_other_message_positions(OUTPUT_MESSAGES):
                        continue
                    whole = self.whole_field(
                        OUTPUT_MESSAGES, f"{OUTPUT_MESSAGES}.0", f"{OUTPUT_MESSAGES}.0.parts",
                        f"{OUTPUT_MESSAGES}.0.parts.0",
                    )
                    if whole is OMIT:
                        continue
                    if whole is not UNCHANGED:
                        result[child_key] = whole
                        continue
                    child_paths += _paths(f"{OUTPUT_MESSAGES}.0.parts.0.content")
                child = self._walk(item, child_paths, child_key, depth + 1, budget, delegate)
                if child is OMIT:
                    continue
                # Captured map keys can also contain text matched by a regex.
                output_key = self._text(child_key, tuple(
                    rule for rule in self.rules if not rule.path and not rule.match_key
                ))
                if output_key is not OMIT:
                    result[output_key] = child
            return result

        if isinstance(value, (list, tuple)):
            result = []
            for index, item in enumerate(value):
                if budget[0] <= 0:
                    break
                child = self._walk(item, _child_paths(paths, str(index)), "", depth + 1, budget, delegate)
                if child is not OMIT:
                    result.append(child)
            return result

        if value is None or isinstance(value, (bool, int, float)):
            if value is None:
                return value
            text = json.dumps(value)
            result = self._text(text, rules)
            return value if result == text else result
        return OMIT

    def _has_descendant_rule(self, paths: tuple[tuple[str, ...], ...]) -> bool:
        return any(
            len(rule.path) > len(path) and all(
                wanted in {"*", actual} for wanted, actual in zip(rule.path, path)
            )
            for rule in self.rules for path in paths
        )

    @staticmethod
    def _text(text: str, rules: tuple[Rule, ...]) -> Any:
        edits: list[tuple[int, int, str]] = []
        complete_key_end = 0
        for rule in rules:
            if rule.pattern is None:
                continue
            if rule.action == "drop":
                if next(rule.find(text, complete_key_end), None):
                    return OMIT
                continue
            additions = []
            index = 0
            for match in rule.find(text, complete_key_end):
                start, end = match.span()
                if rule.private_boundary == "complete":
                    complete_key_end = end
                while index < len(edits) and edits[index][1] <= start and edits[index][0] < start:
                    index += 1
                if index < len(edits) and (edits[index][0] < end or edits[index][0] == start):
                    continue
                replacement = match[0] if rule.action == "keep" else rule.value(match)
                additions.append((start, end, replacement))
                if len(additions) + len(edits) > 16_384:
                    return OMIT
            if additions:
                edits = sorted(edits + additions)
        if not edits:
            return text
        parts = []
        end = 0
        for start, stop, replacement in edits:
            parts.extend((text[end:start], replacement))
            end = stop
        return "".join(parts) + text[end:]


def _looks_like_json(value: Any) -> bool:
    return isinstance(value, str) and value.lstrip().startswith(("{", "["))


def _object(value: Any, keys: set[str] | frozenset[str] | None = None) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or any(
        not isinstance(key, str) or item is None or keys is not None and key not in keys
        for key, item in value.items()
    ):
        raise ValueError
    return value


def _string(raw: Mapping[str, Any], key: str, limit: int) -> str | None:
    if key not in raw:
        return None
    value = raw[key]
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError
    return value


def _regex(pattern: str) -> Any:
    import re2

    options = re2.Options()
    options.log_errors = False
    return re2.compile(pattern, options=options)


def _merge_rules(
    raw: Any, inherited: dict[str, Rule],
) -> dict[str, Rule]:
    if not isinstance(raw, list) or len(raw) > 128:
        raise ValueError
    rules = {}
    for item in raw:
        data = _object(item, {"id", "enabled", "fieldPath", "pattern", "action", "replacement", "riskType"})
        rule_id = _string(data, "id", 64) or ""
        if not _LABEL.fullmatch(rule_id) or rule_id in rules:
            raise ValueError
        rule = inherited.get(rule_id)
        if rule is None and rule_id in _BUILTINS:
            enabled, pattern, replacement = _BUILTINS[rule_id]
            rule = Rule(
                enabled=enabled, pattern=_regex(pattern) if pattern else None,
                action="replace" if replacement else "mask", replacement=replacement,
                match_key=rule_id == "credential-key", expand=replacement.startswith(r"\1"),
                private_boundary={
                    "credential-private-key-block": "complete",
                    "credential-private-key-remainder": "remainder",
                }.get(rule_id, ""),
            )
        rule = rule or Rule()
        enabled = data.get("enabled", rule.enabled)
        action = data.get("action", rule.action)
        if type(enabled) is not bool or action not in ("keep", "mask", "replace", "drop"):
            raise ValueError
        rule = replace(
            rule, enabled=enabled, action=action,
            expand=rule.expand and action == "replace",
            replacement="" if rule.expand and action != rule.action else rule.replacement,
        )
        field_path = _string(data, "fieldPath", 256)
        if field_path is not None:
            segments = tuple(field_path.split(".")) if field_path else ()
            if any(segment != "*" and not _LABEL.fullmatch(segment) for segment in segments):
                raise ValueError
            rule = replace(rule, path=segments, match_key=rule.match_key and not segments)
        pattern = _string(data, "pattern", 2048)
        if pattern is not None:
            rule = replace(
                rule, pattern=_regex(pattern) if pattern else None, match_key=False, expand=False,
                replacement=MASK if rule.expand else rule.replacement, private_boundary="",
            )
        replacement = _string(data, "replacement", 1024)
        if replacement is not None:
            rule = replace(rule, replacement=replacement, expand=False)
        risk_type = _string(data, "riskType", 64)
        if risk_type and not _LABEL.fullmatch(risk_type):
            raise ValueError
        if not rule.path and rule.pattern is None and not rule.match_key:
            raise ValueError
        rules[rule_id] = rule
    rules.update({key: rule for key, rule in inherited.items() if key not in rules})
    if len(rules) > 128:
        raise ValueError
    return rules


def _section(raw: Any, categories: dict[str, bool], rules: dict[str, Rule]) -> tuple[dict[str, bool], dict[str, Rule]]:
    section = _object(raw, {"categories", "rules"})
    flags = _object(section.get("categories", {}), CATEGORIES)
    if any(type(flag) is not bool for flag in flags.values()):
        raise ValueError
    return {**categories, **flags}, _merge_rules(section.get("rules", []), rules)


def resolve_privacy(raw: Any, mode: Any) -> PrivacyPolicy:
    try:
        if not isinstance(mode, str) or mode not in ("none", "preview", "full"):
            raise ValueError
        policy = _object(raw, {"defaults", "agents"})
        categories, rules = _section(policy.get("defaults", {}), {}, {})
        defaults = categories, rules
        for name, section in _object(policy.get("agents", {})).items():
            scoped = _section(section, *defaults)
            if name == "hermes":
                categories, rules = scoped
        return PrivacyPolicy(mode, categories, tuple(rule for rule in rules.values() if rule.enabled))
    except Exception:
        # Invalid config and unavailable regex support both suppress content.
        # Configuration values and regex errors can themselves contain secrets.
        return PrivacyPolicy(mode="none")
