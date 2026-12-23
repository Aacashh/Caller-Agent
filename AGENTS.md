# Caller-Agent

## Agent skills

### Issue tracker

Use GitHub Issues in Aacashh/Caller-Agent. See [the tracker workflow](docs/agents/issue-tracker.md).

### Triage labels

Use the five default roles in [triage labels](docs/agents/triage-labels.md).

### Domain docs

Use one glossary and one ADR directory. See [domain docs](docs/agents/domain.md).

## Working on a ticket

1. Follow the tracker preflight. Read the assigned issue, comments and dependencies. Start only once blockers are closed and the ticket is available.
2. Read the relevant [specification](SPEC.md) and [acceptance contracts](ACCEPTANCE.md). Keep the sprint slice within the issue's scope.
3. For dialogue, routing, tool or evaluation prompts, use Matt Pocock's `$writing-for-agents` skill before editing. Give each branch a trigger and an observable completion condition. Version the prompt and test each changed branch against synthetic inputs.
4. Load provider credentials only on the backend. The original workspace supplies `MISTRAL_KEY` through an ignored local `.env`. Other clones need their own credentials. Mistral credentials cannot authenticate Sarvam. Keep provider selection explicit and report missing access.
5. Keep credentials and sensitive caller data out of Git, browser bundles, logs, traces, issues and handoffs. Use synthetic borrowers. Inspect staged paths before committing.
6. Reproduce the outcome through the public call interface. Hand off exact commands, results, changed interfaces, blockers and redacted evidence. Distinguish live checks from fixtures. Mark unavailable live checks blocked.
