# GitHub Issues

Use the GitHub CLI for Aacashh/Caller-Agent. GitHub Issues is authoritative for tickets and status. The original local ticket files are migration backups. Keep the specification and acceptance matrix in Git.

## Preflight

1. Check the signed-in account with `gh api user --jq .login`. Confirm access with `gh repo view --json nameWithOwner,visibility` and verify that the target is the private Aacashh/Caller-Agent repository. Check the origin with `git remote get-url origin`. Stop on a mismatch.
2. On HTTP 401, ask the operator to run `gh auth login --hostname github.com --web` privately, then repeat the checks. Never request a token or sign-in code in chat. If Git uses stale credentials after CLI sign-in, an authorized push can use `git -c credential.helper= -c "credential.helper=!gh auth git-credential" push` for that invocation.
3. Fetch the full ticket with `gh issue view <number> --json number,title,state,body,comments,labels,assignees,blockedBy`. Read comments and check every blocker and assignment before starting. If blocked, report the open issue numbers.

## Operations

- Find candidates with `gh issue list --state open --label ready-for-agent`. A label describes readiness of the brief. Check open dependencies separately.
- When authorized to publish a spec or ticket, search for duplicates first. Use `gh issue create --title "<title>" --body-file <body-file> --label <label>`. Link the relevant versioned documentation. For a parent issue add `--parent <number>`.
- Create blockers first. Use `--blocked-by <n>,<n>` on creation or `gh issue edit <child> --add-blocked-by <number>` afterward. Use actual issue numbers. Verify native links. If native dependencies are unavailable, list blocker references in the body.
- Use `gh issue edit <number> --add-label <new> --remove-label <old>` to change triage roles. Preserve unrelated labels.
- When authorized to update GitHub, use `gh issue comment <number> --body-file <evidence>` to record results. Post a completion explanation before `gh issue close <number>`. Leave incomplete work open. Keep parent issues independent.

## Pull requests as a triage surface

**PRs as a request surface: no.**

## Wayfinding

For wayfinder efforts use a map issue with the wayfinder:map label, notes, decisions and open questions. Link child issues by type and dependency. Select the first unassigned open child with no open blockers. Claim by assignment when authorized. Record the answer before closure and link the result from the map.
