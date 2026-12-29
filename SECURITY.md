# Security and privacy

Use the multi-user gateway behind HTTPS for a hosted install. Keep the personal dashboard on loopback.
Public source access does not grant a beta account or a provider key.

- Keep secrets in a server-side environment file outside the checkout. Never put them in the web bundle, extension, Git history or screenshots.
- The gateway reserves the normal Anthropic, OpenAI and Gemini keys for the owner. Hosted beta users default to deterministic processing. Enabling sponsored calls requires separate beta credentials. See [deployment instructions](deploy/README.md#ai-provider).
- Use a separate provider project with restricted permissions and spending controls. Monitor actual invoices. Application budgets use estimates and cannot stop charges made outside the application.
- If a credential might have leaked, revoke it at the provider immediately, review usage, rotate it and restart affected services. Deleting a file or making a repository private does not invalidate a key.
- The hosted privacy notice at /privacy describes session cookies, browser storage, data processing and account controls. The cookie removal action signs out this browser. Use Account to revoke other sessions.

Report security concerns privately through the hosted beta’s Feedback feature or GitHub private vulnerability reporting when available. Omit credentials, application records and personal data from reports.
