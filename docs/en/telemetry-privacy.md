# Hermes telemetry privacy

Merge this example into `hermes_otel_plugin` in the active Hermes profile's
`config.yaml`. Keep your endpoint, headers and other settings. Restart Hermes
after changes. **Rule-level `category` and the checker require this unreleased
build.** Released v0.1.12 supports category switches and unscoped rules but
disables content for policies containing the new selector.

## Replace only the matching digits

Save as `privacy-test.yaml` to try the rule.

```yaml
hermes_otel_plugin:
  captureContent: preview
  privacy:
    agents:
      hermes:
        rules:
          - id: test-number
            category: userInput
            pattern: '\b[0-9]{12}\b'
            action: replace
            replacement: '[BANK_CARD]'
```

In prompts, `number 123456789012` becomes `number [BANK_CARD]`. Replies, tool
arguments, tool results and 16-digit numbers stay unchanged.

## Check locally

From the plugin directory, use Python with the plugin dependencies installed.
Run again with the path to the active profile's file after merging.

```sh
python -I -B src/privacy.py ./privacy-test.yaml
```

The checker reads only the specified YAML, validates all overrides offline
and exits nonzero on error. Rule indexes start at zero. Agent indexes follow
sorted keys. Missing `privacy` fails the check but uses defaults at runtime.
Invalid YAML, unreadable files or an invalid policy disable runtime content.
Verify matches with synthetic data.

## Categories and source paths

All six switches default to true. Set `categories: {toolResults: false}`
alongside `rules` to suppress results, including history and previews.
Names are case-sensitive.

| Category | Examples when supplied by Hermes |
| --- | --- |
| `userInput` | `gen_ai.input.messages.*.parts.*.content`, `input_preview` |
| `assistantOutput` | `gen_ai.output.messages.*.parts.*.content`, earlier replies in input messages, `output_preview` |
| `toolArguments` | `gen_ai.tool.call.arguments.cmd`, `tool_command`, `gen_ai.tool.definitions` |
| `toolResults` | `gen_ai.tool.call.result.details.debug`, `tool_result_preview`, provider `error_message` |
| `systemInstructions` | `gen_ai.system_instructions.*.content`, system and developer messages, `gen_ai.request.stop_sequences` |
| `attachments` | `gen_ai.input.messages.*.parts.*.image_url`, typed media inside tool payloads |

Use tool argument and result roots to cover history copies. Derived fields
use filtered sources. Editing only a preview leaves the source intact.
Flattened text has no child paths. An ambiguous indexed rule can suppress
the separate turn preview. Attachments also require the containing category.
The plugin never opens attachment files.

## Rules and capture limits

Set shared rules and switches in `privacy.defaults`. Rules in
`privacy.agents.hermes` run first, in list order. Reusing an ID overrides
only supplied fields, including `enabled` and `category`. New rules default
to enabled and need a unique `id`, an `action` and at least one selector.
All supplied selectors must match.

- `category` selects a source. Omit it to match across categories.
- `fieldPath` uses dot-separated keys, zero-based indexes or single-segment
  `*` wildcards. Use ASCII letters, digits, underscores and hyphens in labels.
- `pattern` uses RE2. Omit it to act on the whole selected value.

`mask` writes `[REDACTED]`, `replace` writes literal `replacement`, `drop`
removes the value and `keep` preserves it. The first whole-value rule wins
before patterns. Container `keep` still permits child rules. Patterns match
original text. Earlier matches win overlaps unless any pattern drops the value.

Enable credential masking explicitly by ID, e.g. `credential-key`,
`credential-header`, `credential-assignment`, `credential-bearer`,
`credential-token`, `credential-private-key-block` and
`credential-private-key-remainder`. Set `enabled: true` for `email-address`,
`phone-number`, `ipv4-address` or `credential-jwt`.

`full` (default) filters before existing field limits. `preview` additionally
caps long message and tool previews at 1,024 characters. `none` suppresses
content. Session metadata, timing and token metrics can remain. Hermes emits
no `gtrace.risk.findings`. OTLP retries reuse filtered in-memory batches under
the startup policy. There is no persistent plugin queue. Configure Hermes
session storage and other exporters separately.
