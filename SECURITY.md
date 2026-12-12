# Security and privacy

This project is a pre-release voice server. Use synthetic data for evaluation. An authenticated board identifies an account. Anyone within microphone range can speak to that board. Disable personal memory on shared boards.

## Protect a deployment

- Leave the offline demo on loopback. Provision a separate persistent instance behind HTTPS and WSS. Start it with an empty store and register the owner using a private, short-lived invitation.
- Supply credentials through private deployment settings. Keep the master key, active account key vault and database snapshots separate. Test restoration in isolation before relying on backups.
- Restrict access to server logs and volumes. Avoid logging WebSocket headers, invitation codes, tokens, private URLs, conversation text or audio. A provider may receive speech and context when live mode is enabled. Optional integrations can send additional data. Read the [tool guide](docs/TOOLS.md) before enabling any.
- Removing a fact leaves the conversation history intact. Delete the history separately and review existing exports and snapshots. Read the [recovery procedure](docs/DEPLOYMENT.md) before restoring a database.
- Keep keys, private addresses, personal recordings and board identifiers outside Git. Rotate exposed credentials immediately.

## Report an issue

Use the repository's private vulnerability reporting channel if available. Otherwise contact a maintainer privately before disclosing details. Include the affected version, a minimal reproduction with dummy data and the observed impact. Omit real credentials, addresses and personal recordings.
