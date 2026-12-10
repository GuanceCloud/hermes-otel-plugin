# Hermes telemetry privacy

Add these settings to `hermes_otel_plugin` in your active Hermes profile's
`config.yaml`. Keep the existing endpoint and authentication settings. Restart
Hermes to load a changed policy.

```yaml
hermes_otel_plugin:
  captureContent: preview
  privacy:
    defaults:
      categories:
        attachments: false
      rules:
        - id: email-address
          enabled: true
        - id: test-phone
          pattern: '\b202-555-01[0-9]{2}\b'
          action: replace
          replacement: '[PHONE]'
    agents:
      hermes:
        categories:
          userInput: false
        rules:
          - id: test-phone
            replacement: '[CONTACT]'
          - id: omit-debug-detail
            fieldPath: gen_ai.tool.call.result.details.debug
            action: drop
```

## Capture modes and categories

`full` is the default and retains the existing Hermes per-field limits and
content formats. `preview` applies a 1,024-character cap where the existing
per-field limit is higher. `none` suppresses captured content. An invalid
mode or policy suppresses content while trace relationships, timings, usage,
HTTP status, retry counts, and runtime metadata remain available. Unreadable
or invalid YAML also suppresses content.

| Category | Captured content |
| --- | --- |
| `userInput` | User prompt text in turn previews and model inputs |
| `assistantOutput` | Assistant messages and turn or subagent output previews |
| `toolArguments` | Tool inputs, commands, targets, definitions, and their copies in model messages |
| `toolResults` | Tool outputs, result-derived Skill content, provider error details, and copies in later inputs, previews, and logs |
| `systemInstructions` | Request instructions, system and developer messages, and stop sequences |
| `attachments` | Typed attachment blocks and references, including those inside tool payloads |

A disabled category takes precedence over every rule. Typed attachments
also require the containing content category to be enabled. Hermes supplies
the content captured by its hooks. The plugin filters known attachment references
from those hooks without reading attachment files. A text-only result stays
subject to text and tool-result rules.

## Rule selectors and precedence

Set shared categories and rules in `privacy.defaults`. Values in
`privacy.agents.hermes` override them. Categories omitted from both sections
default to `true`.

A new rule needs an `id`, an `action`, and a `fieldPath`, a `pattern`, or
both. Use RE2 syntax for patterns. Field paths have dot-separated segments.
A `*` matches one key or array index. With both selectors, both must match.
These selectors cover common fields.

- `gen_ai.tool.call.arguments.cmd` for a command, including its copied arguments in model messages
- `gen_ai.tool.call.result.details.debug` for a result field, including its copy in later model inputs
- `gen_ai.input.messages.*.parts.*.content` for input message content
- `gen_ai.output.messages.*.parts.*.content` for output message content
- `error_message` for provider error details as emitted on traces and logs

Argument and result rules apply while nested data is still structured. JSON
objects and arrays inside serialized tool fields can use the same nested
selectors. Previews and other derived fields use the filtered values. Rules can
also select existing derived fields such as `tool_command`, `tool_args_preview`,
and `tool_context_preview`. When a rule addresses a specific message or part
outside the first position, the separate turn preview is omitted because its
hook has no provider-message index.

Rules in the Hermes override take precedence, followed by shared rules. Each
list keeps its order. A rule with an inherited ID patches the inherited fields.
New custom rules start enabled. Omitting `enabled` in an override keeps the
inherited state. A whole-field rule applies before regex rules on that value.
For objects and arrays a whole-field `keep` still allows rules on children.
Regex rules match original text. The first matching rule claims overlapping
ranges. Edits to distinct ranges can coexist. Any matching regex `drop` omits
the whole value.

| Action | Effect |
| --- | --- |
| `keep` | Preserves the selected field or original match within existing size limits |
| `mask` | Writes `[REDACTED]` |
| `replace` | Writes the literal `replacement` |
| `drop` | Omits the selected value |

## Built-in rule IDs

Hermes retains its previous collection behavior when no privacy settings are
present. Add a credential rule by ID to apply it to captured content.
`credential-key` masks values under structured credential keys. The
`credential-private-key-block`, `credential-private-key-remainder`,
`credential-header`, `credential-assignment`, `credential-bearer`, and
`credential-token` rules mask the corresponding credential forms in text.

`phone-number`, `email-address`, `ipv4-address`, and `credential-jwt` are
opt-in. Set `enabled: true` to use them. Use `enabled: false` to disable an
inherited rule. These patterns operate on content. Resource and session identity
metadata retain their existing format. Hermes does not export
`gtrace.risk.findings`.

## Storage and upgrade

The plugin applies the policy before passing content to the OpenTelemetry
SDK's in-memory batches. OTLP retries reuse the filtered payload during the
current process. The plugin has no persistent telemetry queue or replay. It
reads Hermes' session index and state database for existing metadata and
diagnostics. Hermes manages its own session files, debug output, and native
telemetry independently.

The installer preserves `captureContent` and `privacy` during upgrades.
`--no-config` leaves the YAML file untouched.
