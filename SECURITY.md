# Security Policy

## Deployment Model

**CVSTHRA Gateway** is a **local-first, single-user** gateway designed to run strictly on loopback (`127.0.0.1:4000` or `::1:4000`).

- Do **not** expose port `4000` to the public internet.
- If you need remote access to your own machine, use a private mesh VPN (e.g., Tailscale) or an SSH tunnel (`ssh -L 4000:127.0.0.1:4000 ...`).
- Never commit `.env`, `OPENROUTER_API_KEY`, `GATEWAY_API_KEY`, `TELEGRAM_BOT_TOKEN`, or SQLite telemetry (`*.db`).

## Reporting a Vulnerability

Please do **not** open a public GitHub issue for security vulnerabilities.

Instead, report security issues privately using **GitHub Security Advisories** (**Security → Advisories → Report a vulnerability**) on [`CVSCharan/cvsthra-gateway`](https://github.com/CVSCharan/cvsthra-gateway/security/advisories).

Include:
- Affected file(s) or endpoint(s)
- Reproduction steps or proof of concept
- Potential impact
