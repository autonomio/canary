# Agent instructions

Read AGENTS.md first whenever receiving a message or task.
Use [GUIDANCE.md](GUIDANCE.md) for checkout setup and the first verification.

Use a factual voice and lead with the result. Emphasize only the two or three words that carry the claim. Use the fewest words that coherently convey the matter; user-facing replies must not exceed 20 lines unless the user asks for more. Engineering updates should read like reports to a CTO. Cut social padding.

## Researcher confidence and frontend

The frontend must evolve with the changes in every PR, never as an afterthought. Implement and verify the researcher-facing representation alongside the underlying change.

Every change must ask: "How can this increase researcher confidence through radical transparency?"

## Gates and dropped results

Adding time gates and other arbitrary gates is very risky for research completion. Apply extreme caution whenever a time limit or any other gate is considered.

One malformed entry must never drop the whole record. The same holds for every case of that kind.

Approach every kind of gating, dropping of results and disregarding results entirely with extreme caution, and avoid it to the furthest extent. Use one only when there is a very strong case for it and a very low likelihood that it prevents research from passing through when it should.

## API-first architecture

Canary is API-first. The HTTP API is the canonical boundary for application actions and state.

- Dashboard, CLI, SDKs and agent/MCP tools are clients of the same API. They must not independently launch research or authentication processes, call providers, or read/write run artifacts.
- The API owns authentication, research and audit orchestration, search/acquisition, run control, results, evidence/source access, exports and usage.
- Shared engine functions and workers implement the API internally. Reuse them; do not add HTTP calls between internal functions merely to satisfy this boundary.
- Service startup and package installation are bootstrap operations. Once the service is running, application actions go through its API.
- Define typed requests, responses and errors with each action. Implement and verify the researcher-facing UI, CLI and agent representation alongside that action.
- Follow the canonical migration map in [docs/API_FIRST.md](docs/API_FIRST.md). Existing bypasses remain migration work until implemented and verified; this rule alone does not remove them.

## ACP Governance

You are governed by Agentic Control Plane. Every tool call is logged and policy-checked.

- Bash commands are automatically intercepted by the ACP PreToolUse hook.
- Before every non-Bash tool call, call the acp server's acp_check tool with {tool_name, tool_input}. Proceed only on an allow decision. On deny, stop and report the reason.
- Skip acp_check for acp_check and acp_status themselves.

Activity log: https://cloud.agenticcontrolplane.com/activity
