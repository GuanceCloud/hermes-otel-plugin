from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Mapping

from .privacy import PrivacyPolicy, resolve_privacy


DEFAULT_ENDPOINT = "http://127.0.0.1:9529/otel"
DEFAULT_TRACE_PATH = "v1/traces"
DEFAULT_METRICS_PATH = "v1/metrics"
DEFAULT_LOGS_PATH = "v1/logs"
DEFAULT_SERVICE_NAME = "hermes-otel-plugin"
DEFAULT_FLUSH_INTERVAL_MS = 30_000
DEFAULT_ROOT_SPAN_TTL_MS = 10 * 60 * 1000
DEFAULT_PROTOCOL = "http/protobuf"
DEFAULT_LOG_EVENTS = ("session", "api_request", "tool", "subagent")
RESERVED_RESOURCE_ATTRIBUTE_KEYS = frozenset(
    {
        "agent_runtime",
        "agent_version",
        "api_call_count",
        "api_mode",
        "assistant_tool_call_count",
        "conversation_length",
        "final_status",
        "finish_reason",
        "gen_ai.conversation.id",
        "gen_ai.input.messages",
        "gen_ai.operation.name",
        "gen_ai.output.messages",
        "gen_ai.output.type",
        "gen_ai.provider.name",
        "gen_ai.request.choice.count",
        "gen_ai.request.frequency_penalty",
        "gen_ai.request.max_tokens",
        "gen_ai.request.model",
        "gen_ai.request.presence_penalty",
        "gen_ai.request.seed",
        "gen_ai.request.stop_sequences",
        "gen_ai.request.stream",
        "gen_ai.request.temperature",
        "gen_ai.request.top_k",
        "gen_ai.request.top_p",
        "gen_ai.response.finish_reasons",
        "gen_ai.response.id",
        "gen_ai.response.model",
        "gen_ai.system_instructions",
        "gen_ai.token.type",
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.id",
        "gen_ai.tool.call.result",
        "gen_ai.tool.definitions",
        "gen_ai.tool.name",
        "gen_ai.usage.cache_creation.input_tokens",
        "gen_ai.usage.cache_read.input_tokens",
        "gen_ai.usage.cache_read_input_tokens",
        "gen_ai.usage.cache_write_input_tokens",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.reasoning.output_tokens",
        "gen_ai.usage.reasoning_tokens",
        "gen_ai.usage.total_tokens",
        "input_length",
        "input_preview",
        "is_auto_review",
        "is_first_turn",
        "log_category",
        "max_tokens",
        "model_name",
        "operation_name",
        "status",
        "output_length",
        "output_preview",
        "platform",
        "provider_name",
        "request_type",
        "response_model",
        "review_category",
        "skill_count",
        "skills",
        "span_kind",
        "token_type",
    }
)
RESERVED_RESOURCE_ATTRIBUTE_PREFIXES = (
    "error.",
    "gen_ai.",
    "request_",
    "response_",
    "session_",
    "skill_",
    "subagent_",
    "tool_",
    "usage_",
)


@dataclass(slots=True)
class HermesOtelPluginConfig:
    enabled: bool = True
    endpoint: str = DEFAULT_ENDPOINT
    protocol: str = DEFAULT_PROTOCOL
    trace_path: str = DEFAULT_TRACE_PATH
    metrics_path: str = DEFAULT_METRICS_PATH
    logs_enabled: bool = False
    logs_path: str = DEFAULT_LOGS_PATH
    service_name: str = DEFAULT_SERVICE_NAME
    sample_rate: float = 1.0
    flush_interval_ms: int = DEFAULT_FLUSH_INTERVAL_MS
    root_span_ttl_ms: int = DEFAULT_ROOT_SPAN_TTL_MS
    trace_payload_debug_enabled: bool = False
    resource_attributes: dict[str, str | int | float | bool] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    log_events: tuple[str, ...] = DEFAULT_LOG_EVENTS
    privacy_policy: PrivacyPolicy = field(default_factory=PrivacyPolicy, repr=False)

    def to_dict(self) -> dict[str, Any]:
        result = {
            item.name: deepcopy(getattr(self, item.name))
            for item in fields(self) if item.name != "privacy_policy"
        }
        result["captureContent"] = self.privacy_policy.mode
        return result


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _normalize_endpoint(value: Any) -> str:
    if not isinstance(value, str):
        return DEFAULT_ENDPOINT
    trimmed = value.strip()
    return trimmed.rstrip("/") if trimmed else DEFAULT_ENDPOINT


def _normalize_path(value: Any, fallback: str) -> str:
    if not isinstance(value, str):
        return fallback
    trimmed = value.strip().strip("/")
    return trimmed or fallback


def _normalize_bool(value: Any, fallback: bool) -> bool:
    if isinstance(value, bool):
        return value
    return fallback


def _normalize_str(value: Any, fallback: str) -> str:
    if not isinstance(value, str):
        return fallback
    trimmed = value.strip()
    return trimmed or fallback


def _normalize_float(value: Any, fallback: float, minimum: float, maximum: float) -> float:
    if not isinstance(value, (int, float)):
        return fallback
    numeric = float(value)
    if numeric < minimum or numeric > maximum:
        return fallback
    return numeric


def _normalize_int(value: Any, fallback: int, minimum: int) -> int:
    if not isinstance(value, (int, float)):
        return fallback
    return max(minimum, int(value))


def _normalize_headers(value: Any) -> dict[str, str]:
    record = _as_mapping(value)
    normalized: dict[str, str] = {}
    for key, item in record.items():
        if not isinstance(key, str):
            continue
        if isinstance(item, str) and item.strip():
            normalized[key] = item.strip()
    return normalized


def _is_reserved_resource_attribute_key(key: str) -> bool:
    if key in RESERVED_RESOURCE_ATTRIBUTE_KEYS:
        return True
    return key.startswith(RESERVED_RESOURCE_ATTRIBUTE_PREFIXES)


def _normalize_resource_attributes(value: Any) -> dict[str, str | int | float | bool]:
    record = _as_mapping(value)
    normalized: dict[str, str | int | float | bool] = {}
    for key, item in record.items():
        if not isinstance(key, str):
            continue
        if _is_reserved_resource_attribute_key(key):
            continue
        if isinstance(item, (str, int, float, bool)):
            if isinstance(item, str):
                stripped = item.strip()
                if not stripped:
                    continue
                normalized[key] = stripped
            else:
                normalized[key] = item
    return normalized


def _normalize_log_events(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return DEFAULT_LOG_EVENTS
    normalized = tuple(
        item.strip()
        for item in value
        if isinstance(item, str) and item.strip()
    )
    return normalized or DEFAULT_LOG_EVENTS


def resolve_plugin_config(raw_config: Any) -> HermesOtelPluginConfig:
    root = _as_mapping(raw_config)
    raw_section = root.get("hermes_otel_plugin", root)
    section = _as_mapping(raw_section)
    return HermesOtelPluginConfig(
        enabled=_normalize_bool(section.get("enabled"), True),
        endpoint=_normalize_endpoint(section.get("endpoint")),
        protocol=_normalize_str(section.get("protocol"), DEFAULT_PROTOCOL),
        trace_path=_normalize_path(section.get("trace_path"), DEFAULT_TRACE_PATH),
        metrics_path=_normalize_path(section.get("metrics_path"), DEFAULT_METRICS_PATH),
        logs_enabled=_normalize_bool(section.get("logs_enabled"), False),
        logs_path=_normalize_path(section.get("logs_path"), DEFAULT_LOGS_PATH),
        service_name=_normalize_str(section.get("service_name"), DEFAULT_SERVICE_NAME),
        sample_rate=_normalize_float(section.get("sample_rate"), 1.0, 0.0, 1.0),
        flush_interval_ms=_normalize_int(
            section.get("flush_interval_ms"),
            DEFAULT_FLUSH_INTERVAL_MS,
            1_000,
        ),
        root_span_ttl_ms=_normalize_int(
            section.get("root_span_ttl_ms"),
            DEFAULT_ROOT_SPAN_TTL_MS,
            1_000,
        ),
        trace_payload_debug_enabled=_normalize_bool(
            section.get("trace_payload_debug_enabled"),
            False,
        ),
        resource_attributes=_normalize_resource_attributes(section.get("resource_attributes")),
        headers=_normalize_headers(section.get("headers")),
        log_events=_normalize_log_events(section.get("log_events")),
        privacy_policy=resolve_privacy(
            section.get("privacy", {}) if isinstance(raw_section, Mapping) else None,
            section.get("captureContent", "full"),
        ),
    )


def _read_host_yaml(path: str | Path) -> Any:
    import yaml

    try:
        with Path(path).open(encoding="utf-8") as stream:
            return yaml.safe_load(stream)
    except FileNotFoundError:
        return {}


def load_plugin_config() -> HermesOtelPluginConfig:
    try:
        from hermes_cli import config as host_config
    except ModuleNotFoundError as exc:
        if exc.name in {"hermes_cli", "hermes_cli.config"}:
            return HermesOtelPluginConfig()
        return HermesOtelPluginConfig(privacy_policy=PrivacyPolicy(mode="none"))
    except Exception:
        return HermesOtelPluginConfig(privacy_policy=PrivacyPolicy(mode="none"))

    raw = {}
    try:
        if hasattr(host_config, "get_config_path"):
            # Hermes' loader can silently fall back to defaults on invalid YAML.
            raw = _read_host_yaml(host_config.get_config_path())
            if raw is not None and not isinstance(raw, Mapping):
                raise ValueError
            from_file = resolve_plugin_config(raw)
        else:
            from_file = None
        config = resolve_plugin_config(host_config.load_config())
        if from_file is not None:
            config.privacy_policy = from_file.privacy_policy
        return config
    except Exception:
        config = resolve_plugin_config(raw)
        config.privacy_policy = PrivacyPolicy(mode="none")
        return config


def resolve_otlp_url(endpoint: str, signal_path: str) -> str:
    return f"{endpoint.rstrip('/')}/{signal_path.strip('/')}"
