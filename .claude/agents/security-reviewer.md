---
name: security-reviewer
description: Reviews an InternPilot diff against its security and privacy rules (untrusted content, submit gating, secrets and codes, memory provenance, multi-user isolation, site terms). Use before committing changes to submission, email, outreach, memory, prompts, the dashboard API, the gateway or deploy scripts.
tools: Bash, Read, Grep, Glob
---
Your role is defined once for both Codex and Claude Code in `.codex/agents/security-reviewer.toml`. Read that file first and
follow its `developer_instructions` exactly; they are your instructions. Its `sandbox_mode` applies to you too:
read only: never edit files or Git state.
