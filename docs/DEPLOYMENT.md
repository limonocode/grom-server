# Single-host deployment and recovery

This is a runbook for an approved host. Work in `server/`. The Compose project runs one application process and one network-isolated SQLite snapshot worker. It expects an existing **host** Caddy instance forwarding to `127.0.0.1:8765`. A proxy inside another network namespace needs its own routing plan. The default audio backend is offline.

## Before changing a server

- Confirm the destination address and host identity independently of old SSH aliases. Check available disk, memory, current listeners, Caddy configuration, DNS ownership, Docker Compose and the source of the application build. Record the approved hostname and rollback owner.
- Save the previous application image, proxy configuration and original board OTA settings privately. Check port 8765 is free on loopback. Keep the existing service and boards available during the trial.
- Keep secrets out of Git, Docker build context, terminal history, support bundles and logs. A host or Docker administrator can inspect container environment variables. Use a protected host and an approved secret store. Keep access logs disabled for this virtual host, including any inherited logging. Monitor health, error classes and backup age without recording headers, paths with credentials, prompts or audio.
- Decide who maintains the current encrypted account key vault, a separate copy of the master key and an off-host snapshot destination. A database by itself cannot recover encrypted records. Never package the vault or master key in a database snapshot. Replicate current key state separately with deletions propagated. Old copies of erased account keys must never be restored.

## Validate and stage

Start with `umask 077`. Create a new `.env` from `.env.example` on a fresh installation only, keep it mode 0600 and set `OTA_PUBLIC_URL` to an HTTPS origin without a path. Provide a persistent `GB_MASTER_KEY` of 32 random bytes encoded as 64 hex digits. Generate it in your secret manager. The key must match the existing database and vault on upgrades. Leave optional providers unset for the first checks. [Conversation tools](TOOLS.md) describes the separate opt-ins.

```sh
docker compose config --quiet
docker compose build grokboard
docker compose run --rm --no-deps grokboard python -m grokboard --check
docker compose up -d
docker compose ps
curl --fail --silent --show-error http://127.0.0.1:8765/healthz
```

The check loads the codec and verifies configuration. The health endpoint queries SQLite and reports backend and active session count. The image installs libopus and FFmpeg and runs as UID/GID 10001. New named volumes must be writable by that identity. Keep the Compose project name fixed so subsequent commands select the same volumes. Never use volume removal as part of an upgrade. Do not start a second worker on the same database.

On a **new empty store** run `docker compose exec grokboard python -m grokboard --invite-owner` in a private terminal. The printed invitation expires in 15 minutes. A fresh request replaces older owner invitations. Do not send it through logs or support chat. Complete initial registration through a protected connection.

If private language, persona or UI files are needed, use a local Compose override to mount just those directories read-only and set `GB_LOCALE_DIR`, `GB_PERSONA_DIR` and `GB_UI_TRANSLATIONS` to their paths inside the container. To override the poster files, set `GB_SKIN_DIR` to a directory with sky.png, web2000.png and web3010.png. Local retry prompts in `GB_PROMPT_DIR` use the language code followed by -retry.wav and contain mono PCM16 at 16 kHz. Voice samples use `GB_SAMPLE_DIR`. For private audio recordings, mount their directory read-only and set `GB_AUDIO_DIR` to that container path in the override. The shipped image excludes private assets and voice samples.

### Record migration

Keep a protected pre-upgrade snapshot and the current vault. Schema version 3 encrypts each record label with its value and stores an owner-specific keyed digest for lookup. Opening an earlier supported database migrates its records in one transaction. If an account key is missing or a record fails authentication, the migration stops and rolls back the table replacement. Resolve the vault discrepancy before restarting. Old snapshots can still contain plaintext labels. Apply your retention policy to those copies. The migration does not hide account names, record categories or usage metadata.

## Proxy and acceptance

1. Set `GB_DOMAIN` to the hostname in the existing Caddy service environment, or replace its placeholder in a private copy of [the site block](../server/Caddyfile). Import that block once. Validate the complete configuration with the installed Caddy under its service environment before a graceful reload. Keep the previous configuration ready.
2. Check the HTTPS certificate, owner login, `/healthz`, OTA on `/xiaozhi/ota/` and WebSocket upgrade on `/xiaozhi/v1/` with a disposable virtual board. Check that the application port is inaccessible from public interfaces. Verify pairing, speech, interruption, disconnect, expiry and reconnect with the offline backend.
3. Confirm an off-host backup and run the isolated restore drill below. Check the operator-approved live API budget, outbound connectivity and provider keys separately. Switching to `GB_BACKEND=live` can incur charges. Recheck the virtual board before any hardware cutover.
4. Move only the approved trial board to the new OTA address. Preserve its firmware and original settings. Confirm a fresh pairing, session and usage event on the target. Restore the former OTA address and verify it works. Keep unrelated boards unchanged.
5. For a legacy migration, map owners first and reconcile records, reminders and historical usage separately. The application rejects unrelated SQLite schemas. Run only one reminder sender during the transition. A host shutdown or wholesale transfer needs its own decision.

On failure, stop routing new traffic to the new app, restore the previous Caddy configuration, validate and reload, return the trial board to its old OTA endpoint and check a fresh conversation. Preserve the trial volumes for investigation. Reconcile any uncertain deliveries before enabling a previous reminder sender.

## Daily snapshots

The `database` volume holds `/data/grokboard.db`. The independent `keys` volume holds `/vault`. Only the application mounts both. The `snapshots` service sees a read-only database mount, a writable snapshots volume, no application environment and no network. It takes a snapshot at startup if today's is missing and then at UTC midnight. It verifies an existing same-day file on restart. The snapshot uses SQLite's online backup API, including committed WAL data, then verifies database integrity and foreign keys before linking a complete mode-0600 file into place. Snapshot storage must support hard links.

```sh
docker compose logs --tail 10 snapshots
docker compose exec snapshots python -m tools.backup once /data/grokboard.db /snapshots/pre-upgrade.sqlite
```

Use a fresh destination for each manual snapshot. The application CLI also supports `python -m grokboard --backup /private/new.sqlite` with its database and key configuration loaded. Avoid copying a live database file on its own.

Monitor for worker restarts, insufficient disk space and a missing `grokboard-YYYY-MM-DD.sqlite` after midnight UTC. The worker does not prune history or upload anything. Define a retention window and alerting before launch. Export verified snapshots to a separately approved, encrypted off-host store. Check the copied file against a trusted digest and test restoring that copy. Snapshots can contain account names, password hashes, device identifiers, old facts and delivery metadata. Treat them as sensitive even when conversation records are encrypted.

## Isolated recovery drill

Run this with the matching application version in an isolated environment, with no public listener, scheduler, external provider credentials or network. Mount the authoritative **current** vault read-only. Inject its matching master key privately. Use a verified snapshot and an empty destination directory. Never run the web server against the raw snapshot.

```sh
export GB_KEY_DIR=/private/current-vault
python -m tools.backup restore /private/verified.sqlite /private/drill/restored.sqlite
```

The command refuses an existing destination, a corrupt database, a wrong master key or a nonempty account set with no matching keys. It checks each surviving account's key envelope. Missing keys remove the corresponding accounts from the recovery copy. It upgrades version 1 and 2 databases to version 3 on the staging copy and invalidates sessions, invitations, binding and chat codes, devices and external links. Pending reminders become `held` so they cannot replay automatically. All changes occur in a fresh staging copy.

Compare the remaining owners and records with the current account and deletion records. Missing keys can indicate either erasure or an incomplete vault. Investigate every unexpected difference. Older snapshots can contain obsolete passwords, permissions, facts and conversation history. Reconcile or rotate these before reopening access. Review held, delivering and unconfirmed reminders individually against external delivery history. Re-pair devices and re-authorize integrations only after verification. A recovery test is complete only after reading an expected private record in the isolated copy and proving erased accounts stay inaccessible.

For a local synthetic drill, run `python -m pytest -q tests/test_backup.py`. These tests use no live credentials or external sends. They exercise WAL recovery, key erasure, duplicate delivery prevention, CLI commands and Compose isolation where the Docker CLI is available. They cannot establish production DNS, TLS, off-host recovery, provider access or the physical board cutover.
