# Security policy

## Reporting a problem

Report a suspected vulnerability privately through GitHub Security
Advisories for this repository. Please do not open a public issue with
exploit details, credentials, or personal data.

Include the affected package, the version or commit, the smallest steps that
reproduce the problem, and what an attacker gains. I read reports as time
allows and I do not run a paid bounty program.

## Supported versions

Only the current `main` branch is supported. Fixes land there first.

## Scope

In scope: the MCP server, the MCP security gateway, the LLM gateway, and the
shared gateway code under `packages/`.

Out of scope: the mock downstream server and mock providers, which exist to
be attacked in tests, and any deployment I do not operate.

## Dependency policy

Direct dependencies are pinned exactly and the full set is locked in
`uv.lock`. Dependabot proposes grouped updates monthly, with a 14 day
cooldown after each release. `make audit` checks every installed package
license against the allow list in `tools/check_licenses.py` and fails on a
package with no readable license. Continuous integration runs the same gate
on every pull request.
