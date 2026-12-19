# Security policy

Please report vulnerabilities privately through GitHub's "Report a vulnerability" (Security tab of https://github.com/oskerine/api-sla-gate) or by email to alasdair.thichonov@outlook.com. Do not open a public issue.

api-sla-gate sends HTTP requests only to the endpoints in your config, and calls the GitHub API only when the pull request comment is enabled. It sends no telemetry. Values read from environment variables are redacted from reports, but avoid putting secrets where responses echo them back transformed or encoded, because redaction matches the exact value.
