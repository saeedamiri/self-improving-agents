# Security Policy

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues.

Instead, use **GitHub Private Vulnerability Reporting** under the repository's
**Security → Advisories → Report a vulnerability** tab:
https://github.com/saeedamiri/self-improving-agents/security/advisories/new

Please include:
- A description of the vulnerability and its potential impact.
- Minimal steps to reproduce (or a failing test case).
- Affected files, endpoints, or configuration settings.

We aim to acknowledge reports within 5 business days and coordinate a fix
before public disclosure.

## Supported Versions

Security fixes are applied to the latest `main` branch.

## Security Model & Self-Hosting Guidance

SIA executes LLM-generated code and tool calls inside configured sandboxes.
Before exposing an instance beyond `localhost`, review
[docs/SECURITY_AND_DEPLOYMENT_NOTE.md](docs/SECURITY_AND_DEPLOYMENT_NOTE.md)
and apply the following baseline controls:

1. **Set `SIA_ACCESS_TOKEN`**: When unset, the HTTP API and WebSocket stream
   are open for local development. Setting `SIA_ACCESS_TOKEN` requires
   `Authorization: Bearer <token>` on every HTTP request and `?token=<token>`
   on WebSocket upgrades (`/healthz` remains public).
2. **Narrow `ingest.allowed_roots`**: `config/settings.yaml` ships with `[".."]`
   for local convenience. Set this to explicit, minimal project directories in
   any shared or server deployment.
3. **Prefer Docker sandboxes over `local` mode**: `sandbox.mode: docker`
   isolates execution in containers. Local fallback uses an allowlisted
   environment and a worktree copy, not OS-level container isolation.
4. **Set `SIA_ACTION_SIGNING_KEY`**: Approval tokens for external mutations are
   HMAC-SHA256 signed. Always set a strong random key in non-local deployments
   rather than relying on the local development fallback.
5. **Keep `SIA_ENABLE_STAGED_MUTATION` unset unless needed**: Real external
   mutations require both this deployment flag and a signed, artifact-bound
   approval token.
6. **Single-tenant architecture**: SIA currently has no multi-tenant isolation
   or per-user RBAC. Run one instance per trust boundary.
